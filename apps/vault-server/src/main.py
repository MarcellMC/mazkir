"""Vault server FastAPI application."""
import asyncio
from datetime import datetime
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from src.config import settings
from src import sandbox_guard
from src.logging_setup import (
    configure_audit_log, configure_fast_lane_log, configure_location_trips_log, configure_logging,
)
from src.tracing_setup import configure_tracing, instrument_fastapi
from src.services.vault_service import VaultService
from src.services.claude_service import ClaudeService
from src.services.calendar_service import CalendarService
from src.services.cards.habitbook import HabitBook
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.cards.taskbook import TaskBook, warn_legacy_task_files
from src.services.tags import TagList
from src.services.tag_questions import TagQuestionStore
from src.services.fast_lane import places as places_mod
from src.services.memory_service import MemoryService
from src.services.agent_service import AgentService
from src.services.skill_registry import SkillRegistry
from src.services.router_service import RouterService
from src.services.telegram_notifier import TelegramNotifier
from src.services.coding_tasks_service import CodingTasksService

configure_logging(settings.log_level, settings.logs_dir)
configure_audit_log(settings.logs_dir)
configure_fast_lane_log(settings.logs_dir)
configure_location_trips_log(settings.logs_dir)
configure_tracing(
    endpoint=settings.otel_exporter_otlp_endpoint,
    service_name=settings.otel_service_name,
)
logger = logging.getLogger(__name__)

# Service instances (initialized in lifespan)
vault: VaultService | None = None
claude: ClaudeService | None = None
calendar: CalendarService | None = None
memory: MemoryService | None = None
cards: CardIndex | None = None
card_store: CardStore | None = None
tags: TagList | None = None
tag_questions: TagQuestionStore | None = None
agent: AgentService | None = None
timeline: "TimelineService | None" = None
generation: "GenerationService | None" = None
imagery: "ImageryService | None" = None
events: "EventsService | None" = None
notes: "NotesService | None" = None
coding_tasks: "CodingTasksService | None" = None
_coding_tasks_poller_task: "asyncio.Task | None" = None
_location_clock_task: "asyncio.Task | None" = None


async def _coding_tasks_poll_loop(coding_tasks: "CodingTasksService", interval_seconds: float = 30.0) -> None:
    """Background loop: periodically check running coding-handoff containers
    and notify on completion. Runs until cancelled by lifespan shutdown.

    check_running_tasks is synchronous and shells out to `docker inspect` /
    `docker logs` once per running task, so it goes to a worker thread —
    called inline it would stall every request sharing this event loop for
    however long the Docker daemon takes to answer.
    """
    while True:
        try:
            await asyncio.to_thread(coding_tasks.check_running_tasks)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("coding_tasks poll loop iteration failed")
        await asyncio.sleep(interval_seconds)


async def _location_clock_loop(runtime, notifier: "TelegramNotifier", interval_seconds: float = 60.0,
                               map_updater=None) -> None:
    """The trip clock (trips spec §3): once a minute, notice what no point will carry.

    A share that stopped sends no more points, so the clock is what closes
    its open stay; any notice it returns is pushed here, to the share's chat
    (none today: "Location sharing stopped" was dropped on 2026-11-15). It also starts the monthly map update (map spec §4.3), which checks once a
    day and runs in its own thread.
    """
    import datetime as _dt
    from zoneinfo import ZoneInfo

    while True:
        try:
            now = _dt.datetime.now(ZoneInfo(settings.vault_timezone))
            if map_updater is not None:
                map_updater.maybe_start(now)
            notices = await asyncio.to_thread(runtime.tick, now)
            chat_id = runtime.chat_id
            for notice in notices:
                if chat_id:
                    await asyncio.to_thread(notifier.send_message, chat_id, notice["text"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            from src.services.location.model import safe_error
            logger.error("location clock iteration failed: %s", safe_error(exc))
        await asyncio.sleep(interval_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global vault, claude, calendar, memory, cards, card_store, tags, tag_questions, agent, timeline, generation, imagery, events, notes
    global coding_tasks, _coding_tasks_poller_task, _location_clock_task

    sandbox_guard.enforce(settings)

    vault = VaultService(settings.vault_path, settings.vault_timezone)
    logger.info(f"Vault service initialized: {settings.vault_path}")

    if settings.anthropic_api_key:
        claude = ClaudeService(api_key=settings.anthropic_api_key)
        logger.info("Claude service initialized")

    # Initialize MemoryService
    memory = MemoryService(
        vault=vault,
        vault_path=settings.vault_path,
        timezone=settings.vault_timezone,
        logs_dir=settings.logs_dir,
    )
    memory.window_size = settings.conversation_window_size
    memory.initialize()
    logger.info("Memory service initialized")

    # Memory cards: the index reads 20-cards/ (absent folder is fine), the store writes it.
    cards = CardIndex(settings.vault_path)
    # The owner's tag list (00-system/tags.yaml): absent or malformed means no list.
    tags = TagList(settings.vault_path)
    # A category becomes a tag only through the list (tags spec §5).
    vault.attach_tag_list(tags)
    # Questions about tags not on the list, kept so a tap on one can find it (data/tag_questions.json).
    tag_questions = TagQuestionStore(settings.events_data_path.parent / "tag_questions.json",
                                     settings.vault_timezone)
    card_store = CardStore(vault, cards)
    logger.info("Card index initialized: %d card(s)", len(cards.all(include_retired=True)))
    # Tasks are activity cards tagged `task` (spec §9); the vault's task methods go through the book.
    vault.attach_task_book(TaskBook(vault, cards, card_store, settings.vault_timezone))
    # Habits are activity cards tagged `habit` (step 2); 20-habits/ files list until migrated.
    vault.attach_habit_book(HabitBook(vault, cards, card_store))
    # Place names and aliases live on place cards (step 3); places.json keeps the coordinates.
    places_mod.attach_cards(cards, card_store, lambda: datetime.now(vault.tz).date())
    warn_legacy_task_files(settings.vault_path)

    if settings.enable_calendar_sync:
        calendar_include = [c.strip() for c in settings.google_calendar_include.split(",") if c.strip()] or None
        calendar = CalendarService(
            credentials_path=settings.google_credentials_path,
            token_path=settings.google_token_path,
            timezone=settings.vault_timezone,
            default_habit_time=settings.default_habit_time,
            default_event_duration=settings.default_event_duration,
            calendar_id=settings.google_calendar_id,
            calendar_include=calendar_include,
        )
        if await calendar.initialize():
            await calendar.ensure_mazkir_calendar()
            logger.info("Calendar service initialized")
        else:
            logger.warning("Calendar service failed to initialize")
            calendar = None

    # Initialize EventsService
    from src.services.events_service import EventsService
    events = EventsService(events_path=settings.events_data_path)
    logger.info(f"Events service initialized: {settings.events_data_path}")

    # Initialize NotesService
    from src.services.notes_service import NotesService
    notes = NotesService(vault)
    logger.info("Notes service initialized")

    # Initialize CodingTasksService
    notifier = TelegramNotifier(bot_token=settings.telegram_bot_token)
    coding_tasks = CodingTasksService(
        data_path=settings.coding_tasks_data_path,
        repo_path=settings.mazkir_repo_path,
        worktrees_path=settings.coding_agent_worktrees_path,
        docker_image=settings.coding_agent_docker_image,
        notifier=notifier,
        audit_log_path=settings.logs_dir / "tool-calls.jsonl",
        github_token_path=settings.coding_agent_github_token_path,
        vault_repo_path=settings.mazkir_vault_repo_path,
        claude_json_path=settings.coding_agent_claude_json_path,
        session_script=settings.coding_agent_session_script,
    )
    logger.info("Coding tasks service initialized: %s", settings.coding_tasks_data_path)

    # Initialize SkillRegistry
    skill_registry = SkillRegistry(skills_dir=settings.skills_dir)
    skill_registry.load()
    logger.info("Skill registry loaded: %d skill(s) from %s", len(skill_registry.list()), settings.skills_dir)

    # Initialize RouterService (requires claude)
    router_service = None
    if claude:
        router_service = RouterService(claude=claude, fallback_skill="mazkir")
        logger.info("Router service initialized")

    # Initialize AgentService (requires claude)
    if claude:
        agent = AgentService(
            claude=claude,
            vault=vault,
            memory=memory,
            calendar=calendar,
            media_path=settings.media_path,
            events=events,
            skill_registry=skill_registry,
            router=router_service,
            coding_tasks=coding_tasks,
            cards=cards,
            card_store=card_store,
            places_path=settings.events_data_path.parent / "places.json",
            tag_list=tags,
            tag_question_store=tag_questions,
        )
        memory._claude = claude
        logger.info("Agent service initialized")

        # Validate skill references against the agent's tool registry
        warnings = skill_registry.validate(
            known_tools=set(agent.tools.keys()),
            known_skills={s.name for s in skill_registry.list()},
        )
        for w in warnings:
            logger.warning("Skill validation: %s", w)
        if not warnings:
            logger.info("Skill validation: all references OK")

    if claude and settings.fast_lane_mode in ("shadow", "on"):
        if settings.fast_lane_mode == "on":
            logger.warning("FAST_LANE_MODE=on arrives with piece A2; running in shadow")
        from src.services.fast_lane.parse import warm_up
        app.state.fast_lane_warmup = asyncio.create_task(asyncio.to_thread(
            warm_up, claude, settings.fast_parse_model, settings.fast_parse_timeout_s * 4))

    from src.services.timeline_service import TimelineService
    if settings.timeline_data_path.exists():
        timeline = TimelineService(
            data_path=settings.timeline_data_path,
            timezone=settings.vault_timezone,
        )
        logger.info(f"Timeline service initialized: {settings.timeline_data_path}")

    from src.services.generation_service import GenerationService
    from src.services.imagery_service import ImageryService
    if settings.replicate_api_token:
        generation = GenerationService(api_token=settings.replicate_api_token)
        logger.info("Generation service initialized")
    imagery = ImageryService()
    logger.info("Imagery service initialized")

    _coding_tasks_poller_task = asyncio.create_task(
        _coding_tasks_poll_loop(coding_tasks, interval_seconds=settings.coding_agent_poll_interval_seconds)
    )
    logger.info("Coding tasks poller started")

    # Location awareness (docs/specs/2026-11-10-location-trips-design.md).
    location_runtime = None
    if settings.location_awareness == "on":
        if agent is None:
            logger.warning("LOCATION_AWARENESS=on but the agent is not configured: trips are off")
        else:
            from src.logging_setup import emit_location_trips
            from src.services.location.runtime import build_runtime, set_runtime
            location_runtime = build_runtime(settings, agent=agent, events=events, vault=vault,
                                             claude=claude, log=emit_location_trips, cards=cards)
            set_runtime(location_runtime)
            map_updater = None
            if settings.location_map == "on":
                from src.services.location.map_update import MapUpdater
                map_updater = MapUpdater(settings.location_map_path, settings.location_map_url,
                                         settings.location_map_max_age_days)
            _location_clock_task = asyncio.create_task(
                _location_clock_loop(location_runtime, notifier, map_updater=map_updater))
            logger.info("Location awareness on: trip tracker and clock started")

    yield

    if _location_clock_task is not None:
        _location_clock_task.cancel()
        try:
            await _location_clock_task
        except asyncio.CancelledError:
            pass
    if location_runtime is not None:
        from src.services.location.runtime import set_runtime
        set_runtime(None)
        location_runtime.stop()

    if _coding_tasks_poller_task is not None:
        _coding_tasks_poller_task.cancel()
        try:
            await _coding_tasks_poller_task
        except asyncio.CancelledError:
            pass

    places_mod.detach_cards()


app = FastAPI(title="Mazkir Vault Server", version="0.1.0", lifespan=lifespan)
instrument_fastapi(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins.split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_vault() -> VaultService:
    assert vault is not None, "Vault service not initialized"
    return vault


def get_claude() -> ClaudeService | None:
    return claude


def get_calendar() -> CalendarService | None:
    return calendar


def get_memory() -> MemoryService | None:
    return memory


def get_cards() -> CardIndex | None:
    return cards


def get_card_store() -> CardStore | None:
    return card_store


def get_tags() -> TagList | None:
    return tags


def get_tag_questions() -> TagQuestionStore | None:
    return tag_questions


def get_agent() -> AgentService | None:
    return agent


def get_timeline():
    return timeline


def get_generation():
    return generation


def get_imagery():
    return imagery


def get_events():
    return events


def get_notes():
    return notes


# Register routers
from src.api.routes.tasks import router as tasks_router
from src.api.routes.habits import router as habits_router
from src.api.routes.goals import router as goals_router
from src.api.routes.daily import router as daily_router
from src.api.routes.tokens import router as tokens_router
from src.api.routes.calendar import router as calendar_router
from src.api.routes.message import router as message_router
from src.api.routes.fast_lane import router as fast_lane_router
from src.api.routes.timeline import router as timeline_router
from src.api.routes.generate import router as generate_router
from src.api.routes.imagery import router as imagery_router
from src.api.routes.events import router as events_router
from src.api.routes.media import router as media_router
from src.api.routes.notes import router as notes_router
from src.api.routes.tags import router as tags_router
from src.api.routes.locations import router as locations_router

app.include_router(tasks_router)
app.include_router(habits_router)
app.include_router(goals_router)
app.include_router(daily_router)
app.include_router(tokens_router)
app.include_router(calendar_router)
app.include_router(message_router)
app.include_router(fast_lane_router)
app.include_router(timeline_router)
app.include_router(generate_router)
app.include_router(imagery_router)
app.include_router(events_router)
app.include_router(media_router)
app.include_router(notes_router)
app.include_router(tags_router)
app.include_router(locations_router)


@app.get("/health")
async def health():
    return {"status": "ok", "vault": vault is not None}
