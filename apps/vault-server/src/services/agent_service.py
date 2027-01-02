"""Agent loop with tool-use, confidence gate, and confirmation flow."""

import base64
import dataclasses
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from opentelemetry import trace as _otel_trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, Status, StatusCode, set_span_in_context
from openinference.instrumentation import using_attributes
from openinference.semconv.trace import SpanAttributes

from src.logging_setup import emit_agent_turn
from src.tracing_setup import fs_span
from src.services.tracing_helpers import with_span_status
from src.services.claude_service import ClaudeService
from src.services.hooks import register_hook, run_pre_hooks, run_post_hooks
from src.services.hooks.validate_schema import validate_schema as _validate_schema_hook
from src.services.hooks.audit_log import audit_log as _audit_log_hook
from src.services.hooks.sync_to_calendar import sync_to_calendar as _sync_to_calendar_hook
from src.services.hooks.habit_hook import habit_hook as _habit_hook
from src.services.hooks.trip_version import trip_version_hook as _trip_version_hook
from src.services.hooks.your_block import your_block_hook as _your_block_hook
from src.services.memory_service import MemoryService
from src.services.preview import register_preview_fn, render_preview
from src.services.skill_executor import LoopOutcome, SkillExecutor
from src.services.tool_handlers.cards import preview_delete_card as _preview_delete_card
from src.services.tool_handlers.coding_handoff import (
    SESSION_CHOICES as _SESSION_CHOICES,
    preview_coding_session as _preview_coding_session,
    propose_coding_session as _propose_coding_session,
)
from src.services.conversation_text import conversation_log_text
from src.services.location import turn_receipts
from src.services import tag_questions
from src.services.tool_response import ErrorCode, err, ok
from src.services.cards.store import CardWriteError
from src.services.cards.taskbook import NotATask, TaskBook, due_of, priority_of
from src.services.vault_service import VaultService

logger = logging.getLogger(__name__)

_tracer = _otel_trace.get_tracer("mazkir.agent")

# create_event/update_event can tick a habit themselves (the habit hook, fast
# lane `on` only); the agent must not tick it a second time (final review C1).
_HABIT_TICK_NOTE = (
    "If the result carries `habit`, writing this block already ticked that habit: "
    "do not call complete_habit for it."
)

# The create tools whose item gets the owner's message hashtags the model left off every
# item, when the model calls them (ruling R12). On an update the model places them itself.
OWNER_HASHTAG_TOOLS = frozenset({
    "create_event", "save_knowledge", "create_card", "create_task", "create_habit", "create_goal",
})

# What a tool call looks like from the user's side while a fallthrough turn
# works (spec §8.1): plain words, replacing a silent "typing…".
_TOOL_STAGES = {
    "list_events": "Checking your day…", "get_daily": "Checking your day…",
    "read_daily_section": "Reading your notes…", "search_knowledge": "Searching your notes…",
    "read_knowledge": "Reading a note…", "get_related": "Following links…",
    "list_tasks": "Checking your tasks…", "list_habits": "Checking your habits…",
    "list_goals": "Checking your goals…", "get_tokens": "Counting tokens…",
    "create_event": "Writing…", "update_event": "Writing…", "delete_event": "Writing…",
    "read_card": "Reading a card…", "create_card": "Writing…", "update_card": "Writing…",
    "find_by_tag": "Searching tags…",
}

# Canonical task-priority scale (matches memory/AGENTS.md and the Telegram UI):
# 5 = highest urgency, 1 = lowest. Keep tool schemas and reply text aligned.
_PRIORITY_LABELS = {1: "lowest", 2: "low", 3: "medium", 4: "high", 5: "highest"}


def _fmt_priority(value: Any) -> str:
    """Render a priority value with its label, e.g. '4 (high)'."""
    try:
        return f"{value} ({_PRIORITY_LABELS[int(value)]})"
    except (KeyError, TypeError, ValueError):
        return str(value)


def _with_cancel(data: dict, event_id: str | None) -> dict:
    """A delete or drop result naming the item's Google event, read before it went, for the
    sync_to_calendar hook to cancel (restorably)."""
    if event_id:
        data["cancel_event_id"] = event_id
    return data


def _register_destructive_previews() -> None:
    """Register human-readable preview functions for all destructive tools.

    Called from AgentService.__init__ (idempotent — re-registration is a no-op
    because register_preview_fn simply overwrites the same key).
    """

    def _preview_delete_task(params: dict, ctx: Any) -> str:
        return f"Would delete task: **{params.get('task_name', '?')}**"

    def _preview_archive_task(params: dict, ctx: Any) -> str:
        return f"Would drop task: **{params.get('task_name', '?')}** (it stays readable, not done)"

    def _preview_delete_habit(params: dict, ctx: Any) -> str:
        return f"Would delete habit: **{params.get('habit_name', '?')}**"

    def _preview_archive_goal(params: dict, ctx: Any) -> str:
        return f"Would archive goal: **{params.get('goal_name', '?')}**"

    def _preview_complete_task(params: dict, ctx: Any) -> str:
        return f"Would mark task **{params.get('task_name', '?')}** as done"

    def _preview_delete_event(params: dict, ctx: Any) -> str:
        """Name the event, not just its ID.

        `evt_7a8857a4` tells the user nothing about what they are approving,
        and an event ID is exactly the kind of thing an agent can mix up
        between two similar rows. Look the event up so the confirmation
        names it; fall back to the ID — or, for a `block_reference` delete
        with no ID, to the reference itself — when the store can't be
        reached, rather than the bare `?` that names nothing at all.

        Read-only, unlike `_resolve_reference`: a preview must not write
        before the user has approved anything, so a `block_reference` here
        is matched only against what is already persisted, never
        materialised. Good enough to name the block in the common case; the
        real resolution (with materialisation) runs again at execution time
        regardless of what this renders.
        """
        events = (ctx or {}).get("events")
        event_id = params.get("event_id")
        reference = params.get("block_reference")

        if not event_id and reference and events:
            try:
                import datetime as _dt
                from src.services.block_resolver import resolve_block

                today = _dt.date.today().isoformat()
                dates = [d for d in dict.fromkeys([params.get("date"), today]) if d]
                candidates = []
                for date in dates:
                    for e in events.get_events(date):
                        e = dict(e)
                        e["date"] = date
                        candidates.append(e)
                resolved = resolve_block(reference, candidates)
                if resolved["ok"]:
                    event_id = resolved["data"]["id"]
            except Exception:
                pass

        try:
            date = events.resolve_event_date(event_id, params.get("date"))
            event = next(e for e in events.get_events(date) if e["id"] == event_id)
        except Exception:
            if event_id:
                return f"Would delete event `{event_id}`"
            if reference:
                return f'Would delete the block matching "{reference}"'
            return "Would delete event `?`"

        when = (event.get("start_time") or "").replace("T", " ")[:16]
        line = f"Would delete event: **{event.get('name', event_id)}**"
        if when:
            line += f" ({when})"
        if (event.get("source_ids") or {}).get("calendar_id"):
            line += " — including its Google Calendar entry"
        return line

    register_preview_fn("delete_event", _preview_delete_event)
    register_preview_fn("delete_card", _preview_delete_card)
    register_preview_fn("delete_task", _preview_delete_task)
    register_preview_fn("archive_task", _preview_archive_task)
    register_preview_fn("delete_habit", _preview_delete_habit)
    register_preview_fn("archive_goal", _preview_archive_goal)
    register_preview_fn("complete_task", _preview_complete_task)
    register_preview_fn("propose_coding_session", _preview_coding_session)

CONFIDENCE_THRESHOLD = 0.85

_AFFIRMATIVE = ("yes", "y", "ok", "sure", "do it")
_CHOICE_VALUES = {c["value"] for c in _SESSION_CHOICES}


def _choices_for(calls: list[dict]) -> list[dict] | None:
    """Choices a pending batch offers, or None for a plain yes/no gate."""
    if any(c["name"] == "propose_coding_session" for c in calls):
        return _SESSION_CHOICES
    return None

_RISK_DEFAULT_THRESHOLDS: dict[str, float | None] = {
    "safe": None,
    "write": 0.85,
    "destructive": 0.95,
}


def _confidence_threshold_for(risk: str) -> float | None:
    """Return the default confidence threshold for a given risk class."""
    return _RISK_DEFAULT_THRESHOLDS.get(risk)


def _sanitize_params(params: dict) -> dict:
    """Strip internal fields and truncate long strings for safe logging."""
    out: dict[str, Any] = {}
    for k, v in params.items():
        if k.startswith("_"):
            continue
        if isinstance(v, str) and len(v) > 200:
            out[k] = v[:200] + "…"
        else:
            out[k] = v
    return out


def _summarize_result(result: dict) -> dict:
    """Compact form of a tool result for the audit record."""
    summary: dict[str, Any] = {}
    for k, v in result.items():
        if k == "_items":
            continue
        if isinstance(v, str) and len(v) > 200:
            summary[k] = v[:200] + "…"
        elif isinstance(v, list):
            summary[k] = f"<list len={len(v)}>"
        else:
            summary[k] = v
    return summary


@dataclass
class AgentResponse:
    """Response from the agent loop."""
    response: str
    awaiting_confirmation: bool = False
    pending_action_id: str | None = None
    iterations: int = 0
    # Options this confirmation offers, as [{"value", "label"}]. None means
    # a plain free-text yes/no gate -- the client falls back to that.
    confirmation_choices: list[dict] | None = None
    # Trip messages an edit redrew this turn; the bot sends each under the reply.
    trip_receipts: list[dict] = field(default_factory=list)
    # Tags not on the owner's list that this turn wrote or wanted (tags spec §5): one
    # question line each under the reply (`tag_questions.py`).
    tag_questions: list[dict] = field(default_factory=list)


@dataclass
class PendingAction:
    """Stored state when loop is paused for confirmation."""
    chat_id: int
    messages: list[dict]
    assistant_response: Any
    executed_results: list[dict]
    pending_calls: list[dict]
    parent_span_context: SpanContext | None = None
    # The owner's message the calls answer: a confirmed call's tags are the owner's
    # only if they were in it (tags spec §10 call 1), not in the "yes".
    message: str | None = None


class AgentService:
    """Runs the Claude tool-use agent loop with confidence gating."""

    def __init__(
        self,
        claude: ClaudeService,
        vault: VaultService,
        memory: MemoryService,
        calendar: Any = None,
        media_path: Path | None = None,
        events: Any = None,
        coding_tasks: Any = None,
        *,
        skill_registry: Any = None,
        router: Any = None,
        cards: Any = None,
        card_store: Any = None,
        places_path: Path | None = None,
        tag_list: Any = None,
        tag_question_store: Any = None,
    ):
        self.claude = claude
        self.vault = vault
        self.memory = memory
        self.calendar = calendar
        self.media_path = media_path or Path.home() / "dev" / "mazkir" / "data" / "media"
        self.events = events
        self.coding_tasks = coding_tasks
        self._current_chat_id: int | None = None
        # The owner's tag list (tags spec §5). None: tags pass through as given.
        self.tag_list = tag_list
        self.tag_question_store = tag_question_store
        self.skill_registry = skill_registry
        self.router = router
        # Memory cards: the four card tools exist only when an index is given.
        self.cards = cards
        self.card_store = card_store
        # places.json: a place card the agent creates gets its place there (memory cards step 3).
        self.places_path = places_path
        self.max_iterations = 10
        self.pending_confirmations: dict[str, PendingAction] = {}
        # Transient: set during a streaming handle_message turn, cleared in finally.
        self._stream_callback: "Callable[[str], None] | None" = None
        # Transient likewise: one plain-words stage per tool call (spec §8.1).
        self._stage_callback: "Callable[[str], None] | None" = None
        self.tools = self._register_tools()
        # Register built-in hooks (idempotent — safe to call multiple times)
        register_hook("validate_schema", _validate_schema_hook)
        register_hook("audit_log", _audit_log_hook)
        register_hook("sync_to_calendar", _sync_to_calendar_hook)
        register_hook("habit_hook", _habit_hook)
        register_hook("trip_version", _trip_version_hook)
        register_hook("your_block", _your_block_hook)
        # Register preview functions for destructive tools (idempotent)
        _register_destructive_previews()
        # Instantiate the skill loop orchestrator when skills are enabled.
        # Use a lambda so monkeypatching agent._run_loop in tests still works.
        if self.skill_registry is not None and self.router is not None:
            self._skill_executor: SkillExecutor | None = SkillExecutor(
                skill_registry=self.skill_registry,
                router=self.router,
                tools=self.tools,
                run_loop=lambda *a, **kw: self._run_loop(*a, **kw),
                build_base_system_prompt=self._build_system_prompt,
                build_static_prefix=self._build_static_prefix,
                cards=self.cards,
                add_cards=self._add_router_cards,
            )
        else:
            self._skill_executor = None

    def _add_router_cards(self, context: Any, names: Any) -> Any:
        """Add the cards the router named to those code loaded, once each. Never raises."""
        try:
            import datetime as _dt
            from src.services.cards.context import render_cards
            have = set(context.card_paths)
            fresh = []
            for name in names:
                card = self.cards.get(name)
                if card is not None and card.path not in have:
                    have.add(card.path)
                    fresh.append(card)
            if not fresh:
                return context
            today = _dt.datetime.now(self.vault.tz).date()
            section = render_cards(self.cards, self.events, self.vault, fresh, today)
            return dataclasses.replace(
                context,
                cards="\n\n".join(p for p in (context.cards, section) if p),
                card_paths=tuple(context.card_paths) + tuple(c.path for c in fresh),
            )
        except Exception:
            logger.warning("could not add the router's cards", exc_info=True)
            return context

    # ── Tool Registry ────────────────────────────────────────────

    def _register_tools(self) -> dict[str, dict]:
        """Register all available tools with schemas and handlers."""
        tools = {
            "list_tasks": {
                "schema": {
                    "name": "list_tasks",
                    "description": (
                        "List active tasks: today's note todos (daily_pending, daily_done_today), "
                        "tasks by priority, overdue, and the board's coming_up (a deadline within "
                        "its heads-up, or a follow-up due) and needs_decision (past due, a missed "
                        "repeat, or no deadline and untouched for a month)."
                    ),
                    "input_schema": {"type": "object", "properties": {}, "required": []},
                },
                "handler": self._tool_list_tasks,
                "risk": "safe",
                "pre_hooks": [],
            },
            "list_habits": {
                "schema": {
                    "name": "list_habits",
                    "description": "List all active habits with streaks and stats.",
                    "input_schema": {"type": "object", "properties": {}, "required": []},
                },
                "handler": self._tool_list_habits,
                "risk": "safe",
                "pre_hooks": [],
            },
            "list_goals": {
                "schema": {
                    "name": "list_goals",
                    "description": "List all active goals with progress.",
                    "input_schema": {"type": "object", "properties": {}, "required": []},
                },
                "handler": self._tool_list_goals,
                "risk": "safe",
                "pre_hooks": [],
            },
            "get_daily": {
                "schema": {
                    "name": "get_daily",
                    "description": "Get today's daily note with habits, tokens, and calendar.",
                    "input_schema": {"type": "object", "properties": {}, "required": []},
                },
                "handler": self._tool_get_daily,
                "risk": "safe",
                "pre_hooks": [],
            },
            "read_daily_section": {
                "schema": {
                    "name": "read_daily_section",
                    "description": "Read the content of a daily note section (e.g., Notes, Tasks, Daily Habits).",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "section": {"type": "string", "description": "Section name (e.g., 'Notes', 'Tasks', 'Daily Habits')"},
                            "date": {"type": "string", "description": "Date YYYY-MM-DD (default: today)"},
                        },
                        "required": ["section"],
                    },
                },
                "handler": self._tool_read_daily_section,
                "risk": "safe",
                "pre_hooks": [],
            },
            "edit_daily_section": {
                "schema": {
                    "name": "edit_daily_section",
                    "description": (
                        "Replace the content of a daily note section. Use read_daily_section first to see "
                        "current content. Map links show as q=(hidden): keep each one unchanged."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "section": {"type": "string", "description": "Section name (e.g., 'Notes', 'Tasks')"},
                            "content": {"type": "string", "description": "New section content (replaces existing)"},
                            "date": {"type": "string", "description": "Date YYYY-MM-DD (default: today)"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["section", "content"],
                    },
                },
                "handler": self._tool_edit_daily_section,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "daily_add_task": {
                "schema": {
                    "name": "daily_add_task",
                    "description": (
                        "Add a checkbox task to today's daily note `## Tasks` section. "
                        "Optional `scheduled_at` (HH:MM) and `duration_minutes` produce "
                        "the inline `HH:MM — text (NNm)` annotation."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "scheduled_at": {"type": ["string", "null"], "description": "HH:MM"},
                            "duration_minutes": {"type": ["integer", "null"]},
                            "date": {"type": ["string", "null"], "description": "YYYY-MM-DD; default today"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["text"],
                        "additionalProperties": False,
                    },
                },
                "handler": self._tool_daily_add_task,
                "risk": "write",
            },
            "daily_set_task_state": {
                "schema": {
                    "name": "daily_set_task_state",
                    "description": (
                        "Change a daily-tier task's state. Match by `text` substring "
                        "(case-insensitive). state is one of: checked, unchecked, moved."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "state": {"type": "string", "enum": ["checked", "unchecked", "moved"]},
                            "date": {"type": ["string", "null"], "description": "YYYY-MM-DD; default today"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["text", "state"],
                        "additionalProperties": False,
                    },
                },
                "handler": self._tool_daily_set_task_state,
                "risk": "write",
            },
            "daily_check_todo": {
                "schema": {
                    "name": "daily_check_todo",
                    "description": (
                        "Tick a checkbox anywhere in a daily note, matched by its text "
                        "(any section, not only ## Tasks). checked=false unticks it."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string", "description": "Words from the todo"},
                            "date": {"type": "string", "description": "YYYY-MM-DD; defaults to today"},
                            "checked": {"type": "boolean", "description": "false to untick"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["text"],
                    },
                },
                "handler": self._tool_daily_check_todo,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "set_trip_purpose": {
                "schema": {
                    "name": "set_trip_purpose",
                    "description": (
                        "Record what a location trip, or one stop on it, was. Use it when the "
                        "user answers Mazkir's question about a trip — the question ends with "
                        "[trip <id> · stop <id>] or [trip <id>] — or replies to a trip message "
                        "showing 'trip <id>' to correct what it was (\"that was a run\", \"no, I "
                        "took the bus\"). It renames that trip's blocks; never create_event for "
                        "an answer. Times are corrected with update_event on the blocks "
                        "list_events shows for that trip. Give `place` only when the answer names "
                        "a place (\"the café on Main Street\"): Mazkir learns where it is. If the "
                        "result has `conflict`, ask whether this is a different place of that name. "
                        "Also use it, without asking anything, when the user says what they are doing "
                        "while a trip is in progress (\"dog walking\", \"off to the pharmacy\"): "
                        "list_events shows that trip's block with `trip: {id, part}` and no end."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "trip_id": {"type": "string", "pattern": "^[0-9a-f]{8}$"},
                            "stop_id": {"type": "string", "description": "s1, s2… — omit for the whole trip"},
                            "purpose": {"type": "string", "description": (
                                "The block's title, as the user would log it — a short name, not their "
                                "sentence: 'Went to Corner bar' is 'Corner bar'; 'Drinks with Sam' stays")},
                            "place": {"type": "string", "description": "The place's name, when the answer names one"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["trip_id", "purpose"],
                    },
                },
                "handler": self._tool_set_trip_purpose,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "get_trip": {
                "schema": {
                    "name": "get_trip",
                    "description": (
                        "Read a location trip: its stops and legs with times, names, kinds and "
                        "distances, which blocks they became, and whether it is still open. Call it "
                        "before answering anything about a trip, and never ask the user for a time "
                        "the trip has. With neither argument, the latest trip. Places are short "
                        "handles (m1, place:x) for find_visit / edit_trip. It also returns `now`, "
                        "where the user is right now from their live location: at home unless a "
                        "trip is in progress, else the stop they are at or where they were last "
                        "seen moving. Call it when asked where they are; never say you cannot see "
                        "their location."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "trip_id": {"type": "string", "pattern": "^[0-9a-f]{8}$"},
                            "date": {"type": "string", "description": "YYYY-MM-DD: every trip of that day"},
                        },
                        "required": [],
                    },
                },
                "handler": self._tool_get_trip,
                "risk": "safe",
                "pre_hooks": ["validate_schema"],
            },
            "find_by_tag": {
                "schema": {
                    "name": "find_by_tag",
                    "description": (
                        "Find everything that carries one of the owner's tags: knowledge and other "
                        "vault notes (MOC boards too), cards, ledger blocks (their own tags and the "
                        "linked card's) and checkbox lines in daily notes. A parent tag includes its "
                        "children (explore finds explore/watch). By default only what is still open: "
                        "no done todos, done or retired cards and tasks, or blocks that ended before "
                        "today; pass open_only=false to include them. Each group lists at most 20 "
                        "items, and `more` counts the rest per group. Use it for 'my watch list' or "
                        "'what is tagged dev': a 'watch list' / 'reading list' is the "
                        "explore/watch / explore/read tag (and listen, play likewise). "
                        "`see_also` names listed tags ending in the one asked for; an unlisted "
                        "name searches those instead (`searched`). Any other tag not on the "
                        "owner's list answers with the closest listed tags."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "tag": {"type": "string", "description": "The tag, with or without #; a variant works"},
                            "open_only": {"type": "boolean", "description": "Drop done and past items (default true)"},
                            "kinds": {
                                "type": "array",
                                "items": {"type": "string", "enum": ["notes", "cards", "blocks", "todos"]},
                                "description": "Only these groups (default all four)",
                            },
                        },
                        "required": ["tag"],
                    },
                },
                "handler": self._tool_find_by_tag,
                "risk": "safe",
                "safe_for_parallel": True,
                "pre_hooks": ["validate_schema"],
            },
            "find_place": {
                "schema": {
                    "name": "find_place",
                    "description": (
                        "Search the local map and the user's own places by name, within 3 km of `near` "
                        "(a handle, a place:<id>, a photo or location anchor; default home). Returns at "
                        "most 8 places with a handle each, kind and distance."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "near": {"type": "string", "description": "A handle or anchor from an earlier result"},
                        },
                        "required": ["query"],
                    },
                },
                "handler": self._tool_find_place,
                "risk": "safe",
                "pre_hooks": ["validate_schema"],
            },
            "find_visit": {
                "schema": {
                    "name": "find_visit",
                    "description": (
                        "When the user was at a place: the stretches of location points near `ref` (a "
                        "find_place handle or a place:<id>) of at least 3 minutes. Use it to get times "
                        "for add_stop or set_stop_times instead of asking."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "ref": {"type": "string"},
                            "trip_id": {"type": "string", "pattern": "^[0-9a-f]{8}$"},
                            "date": {"type": "string", "description": "YYYY-MM-DD"},
                        },
                        "required": ["ref"],
                    },
                },
                "handler": self._tool_find_visit,
                "risk": "safe",
                "pre_hooks": ["validate_schema"],
            },
            "edit_trip": {
                "schema": {
                    "name": "edit_trip",
                    "description": (
                        "Fix a location trip. With `shown_to_user: true` the redrawn trip message is shown "
                        "under your reply: do not repeat it, say in a sentence what changed (otherwise "
                        "`note` says why not; still say what changed). "
                        "Ops: name_trip(name, destination?) · name_stop(stop_id, name, ref? | place?) · "
                        "add_stop(start, end, ref?, name?) a stop the tracker missed, inside the trip's "
                        "time · split_stop(stop_id, at) · merge_stops(stop_ids) adjacent stops · "
                        "set_stop_times(stop_id, start?, end?) a time the user stated · "
                        "remove_stop(stop_id) · split_trip(at: a stop id, its start or end, or a time; "
                        "stop_side?, purpose_to?: first|second) · join_trips(other_trip_id) two adjacent "
                        "closed trips · restore_block(part) a dismissed block back as a proposal · "
                        "end_trip_at(stop_id) the trip ended on reaching that stop. "
                        "Times are ISO with offset, or HH:MM on the trip's own day. An approved block is updated in "
                        "place. A result `cancelled` lists approved blocks the edit removed: tell the "
                        "user. Read get_trip first."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "trip_id": {"type": "string", "pattern": "^[0-9a-f]{8}$"},
                            "op": {"type": "string", "enum": [
                                "name_trip", "name_stop", "add_stop", "split_stop", "merge_stops",
                                "set_stop_times", "remove_stop", "split_trip", "join_trips", "restore_block",
                                "end_trip_at"]},
                            "name": {"type": "string"},
                            "destination": {"type": "string", "description": "name_trip: where the trip went"},
                            "stop_id": {"type": "string"},
                            "stop_ids": {"type": "array", "items": {"type": "string"}},
                            "ref": {"type": "string", "description": "A find_place handle"},
                            "place": {"type": "string", "description": "name_stop: a place name to learn here"},
                            "start": {"type": "string"},
                            "end": {"type": "string"},
                            "at": {"type": "string"},
                            "stop_side": {"type": "string", "enum": ["first", "second"]},
                            "purpose_to": {"type": "string", "enum": ["first", "second"]},
                            "other_trip_id": {"type": "string", "pattern": "^[0-9a-f]{8}$"},
                            "part": {"type": "string", "description": "restore_block: stop:s2, leg:s1-s2, trip (a trip with legs: every dismissed part)"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["trip_id", "op"],
                    },
                },
                "handler": self._tool_edit_trip,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "edit_place": {
                "schema": {
                    "name": "edit_place",
                    "description": (
                        "Fix one of the user's own places (`place:<id>` from find_place or get_trip): "
                        "forget it, rename it, add_alias (value: another name), or move_to (value: "
                        "`<trip_id>:<stop_id>`, re-learn its position from that stop). Use move_to when "
                        "naming a stop reports a `conflict` and it is the same place after all."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "ref": {"type": "string"},
                            "op": {"type": "string", "enum": ["forget", "move_to", "rename", "add_alias"]},
                            "value": {"type": "string"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["ref", "op"],
                    },
                },
                "handler": self._tool_edit_place,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "daily_rollover": {
                "schema": {
                    "name": "daily_rollover",
                    "description": (
                        "Roll over unchecked top-level tasks from one day to another. "
                        "Marks originals as moved (strikethrough) and copies them to the "
                        "target day with a `moved from [[<first_original>#Tasks]]` "
                        "annotation. Defaults: from_date = yesterday, to_date = today. "
                        "Idempotent — skips items already rolled over. "
                        "If `promote_candidates` is not empty, offer to make each of "
                        "them a task (promote_daily_task); a todo that keeps rolling over is a task."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "from_date": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
                            "to_date":   {"type": ["string", "null"], "description": "YYYY-MM-DD"},
                            "text": {"type": ["string", "null"],
                                     "description": "Move only the unfinished todo whose text contains this"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "additionalProperties": False,
                    },
                },
                "handler": self._tool_daily_rollover,
                "risk": "write",
            },
            "promote_daily_task": {
                "schema": {
                    "name": "promote_daily_task",
                    "description": (
                        "Convert a daily-tier checkbox todo into a task card in "
                        "20-cards/activities/. Walks the `moved from [[...]]` chain to find "
                        "the day the todo was first seen and uses it as the card's "
                        "`created`. Replaces the daily line with a link [[<Card name>]] "
                        "to the card, keeping its annotation. Returns the card's name and path."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string", "description": "Daily task text (substring match)"},
                            "priority": {"type": ["integer", "null"], "minimum": 1, "maximum": 5, "description": "Priority 1-5. 5=highest/most urgent, 1=lowest."},
                            "due_date": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
                            "date": {"type": ["string", "null"], "description": "Daily note date; default today"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["text"],
                        "additionalProperties": False,
                    },
                },
                "handler": self._tool_promote_daily_task,
                "risk": "write",
            },
            "get_tokens": {
                "schema": {
                    "name": "get_tokens",
                    "description": "Get current motivation token balance and stats.",
                    "input_schema": {"type": "object", "properties": {}, "required": []},
                },
                "handler": self._tool_get_tokens,
                "risk": "safe",
                "pre_hooks": [],
            },
            "search_knowledge": {
                "schema": {
                    "name": "search_knowledge",
                    "description": "Search knowledge notes by topic or keyword.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "Search query"},
                            "limit": {"type": "integer", "description": "Max results (default 5)"},
                        },
                        "required": ["query"],
                    },
                },
                "handler": self._tool_search_knowledge,
                "risk": "safe",
                "pre_hooks": [],
            },
            "read_knowledge": {
                "schema": {
                    "name": "read_knowledge",
                    "description": (
                        "Read the full body of a knowledge note. Use after search_knowledge "
                        "(which only returns titles/paths) to actually read a note's contents."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "path": {
                                "type": "string",
                                "description": "Vault-relative path as returned by search_knowledge.",
                            },
                            "name": {
                                "type": "string",
                                "description": "Note name/title, used when path is unknown.",
                            },
                        },
                        "required": [],
                    },
                },
                "handler": self._tool_read_knowledge,
                "risk": "safe",
                "pre_hooks": [],
            },
            "get_related": {
                "schema": {
                    "name": "get_related",
                    "description": "Get vault items related to a topic via graph traversal.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "topic": {"type": "string", "description": "Topic or item name to explore"},
                            "depth": {"type": "integer", "description": "Hops to traverse (default 2)"},
                        },
                        "required": ["topic"],
                    },
                },
                "handler": self._tool_get_related,
                "risk": "safe",
                "pre_hooks": [],
            },
            "create_task": {
                "schema": {
                    "name": "create_task",
                    "description": (
                        "Create a new task (a card tagged task). "
                        "`due` is a deadline, never the day you plan to do it: for that, "
                        "create_event with `card` set to this task."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Task name"},
                            "description": {"type": "string", "description": "Details accompanying the task (steps, context, links). Saved into the task's body — use this instead of a separate knowledge note."},
                            "priority": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Priority 1-5. 5=highest/most urgent, 1=lowest. Default 3."},
                            "due": {"type": "string", "description": "Deadline YYYY-MM-DD (optional). Required with `repeat`: the first occurrence."},
                            "due_date": {"type": "string", "description": "Alias of `due`."},
                            "repeat": {"type": "string", "description": "How it recurs: daily, weekly, 'weekly, <weekday>', monthly, 'monthly, last working day' or yearly (counted from `due`). A repeating task is never finished: completing it moves `due` to the next occurrence."},
                            "heads_up": {"type": "string", "description": "How long before `due` it starts showing as coming up, e.g. '3d', '2w' (default from priority)."},
                            "belongs_to": {"type": "string", "description": "Name of the card (a project or larger activity) this task is part of."},
                            "category": {"type": "string", "description": "Category tag, from the owner's tag list (## Tags, when there is one). Optional."},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["name"],
                    },
                },
                "handler": self._tool_create_task,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "create_habit": {
                "schema": {
                    "name": "create_habit",
                    "description": "Create a new habit to track.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Habit name"},
                            "frequency": {"type": "string", "description": "daily, weekly, 2x/week, 3x/week"},
                            "category": {"type": "string", "description": "Category tag, from the owner's tag list (## Tags, when there is one). Optional."},
                            "scheduled_at": {"type": ["string", "null"], "description": "Recurring daily slot HH:MM"},
                            "duration_minutes": {"type": ["integer", "null"]},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["name"],
                    },
                },
                "handler": self._tool_create_habit,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "propose_coding_session": {
                "schema": {
                    "name": "propose_coding_session",
                    "description": (
                        "Propose spinning up an isolated, containerized coding session to "
                        "investigate or fix a bug/small task, using a real Claude Code CLI "
                        "session with permissions bypassed. Always requires explicit user "
                        "confirmation before anything is provisioned."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "task_description": {"type": "string", "description": "Distilled description of the bug/task"},
                            "conversation_excerpt": {"type": "string", "description": "Relevant quoted excerpt from the conversation"},
                            "likely_area": {"type": "string", "description": "Best-guess file/service path"},
                            "test_command": {"type": "string", "description": "Test command the session should run before finishing"},
                            "session_mode": {
                                "type": "string",
                                "enum": [c["value"] for c in _SESSION_CHOICES],
                                "description": "Chosen by the user at the confirmation gate — do not set this yourself",
                            },
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["task_description"],
                    },
                },
                "handler": self._tool_propose_coding_session,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
                "preview": True,
            },
            "create_goal": {
                "schema": {
                    "name": "create_goal",
                    "description": "Create a new goal.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Goal name"},
                            "priority": {"type": "string", "description": "low, medium, high"},
                            "target_date": {"type": "string", "description": "Target date YYYY-MM-DD (optional)"},
                            "start_date": {"type": ["string", "null"], "description": "Goal start date YYYY-MM-DD"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["name"],
                    },
                },
                "handler": self._tool_create_goal,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "update_task": {
                "schema": {
                    "name": "update_task",
                    "description": (
                        "Update fields on an existing task. Specify the task by fuzzy "
                        "`name` match. Provide only the fields you want to change; null "
                        "removes `due`, `repeat`, `heads_up` or `belongs_to`. Each change is "
                        "logged in the task's ## History. `append_note` adds free text to the "
                        "task body. `due` is a deadline, never the day you plan to do it: for "
                        "that, create_event with `card` set to this task. To finish a task use "
                        "complete_task; to drop it, archive_task."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Task name (fuzzy match)"},
                            "priority": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Priority 1-5. 5=highest/most urgent, 1=lowest. 'min/lowest priority' means 1; 'top/highest priority' means 5."},
                            "status": {"type": "string", "enum": ["active", "paused"], "description": "paused sets a task aside; active resumes it, or reopens a done or dropped task (a repeating one also needs a `due`)."},
                            "category": {"type": "string"},
                            "due": {"type": ["string", "null"], "description": "Deadline YYYY-MM-DD"},
                            "due_date": {"type": ["string", "null"], "description": "Alias of `due`."},
                            "repeat": {"type": ["string", "null"], "description": "daily, weekly, 'weekly, <weekday>', monthly, 'monthly, last working day' or yearly."},
                            "heads_up": {"type": ["string", "null"], "description": "e.g. '3d', '2w'"},
                            "belongs_to": {"type": ["string", "null"], "description": "Name of the card this task is part of."},
                            "append_note": {"type": "string"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                },
                "handler": self._tool_update_task,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "update_habit": {
                "schema": {
                    "name": "update_habit",
                    "description": "Update fields on an existing habit. Specify by fuzzy `name`.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "frequency": {"type": "string", "enum": ["daily", "weekly", "monthly"]},
                            "scheduled_at": {"type": ["string", "null"], "description": "HH:MM"},
                            "duration_minutes": {"type": ["integer", "null"]},
                            "tokens_per_completion": {"type": "integer"},
                            "append_note": {"type": "string"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                },
                "handler": self._tool_update_habit,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "update_goal": {
                "schema": {
                    "name": "update_goal",
                    "description": "Update fields on an existing goal. Specify by fuzzy `name`.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "status": {"type": "string", "enum": ["active", "paused", "completed", "archived", "in-progress", "not-started"]},
                            "progress": {"type": "integer", "minimum": 0, "maximum": 100},
                            "priority": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Priority 1-5. 5=highest/most urgent, 1=lowest."},
                            "start_date": {"type": ["string", "null"]},
                            "target_date": {"type": ["string", "null"]},
                            "append_note": {"type": "string"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                },
                "handler": self._tool_update_goal,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "save_knowledge": {
                "schema": {
                    "name": "save_knowledge",
                    "description": (
                        "Save a knowledge note (idea, fact, or reference). Not for facts about a "
                        "person, group or activity: those go on a memory card (create_card or "
                        "update_card)."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Note title"},
                            "content": {"type": "string", "description": "Note content"},
                            "tags": {"type": "array", "items": {"type": "string"}, "description": "Tags from the owner's tag list (## Tags, when there is one)"},
                            "links": {"type": "array", "items": {"type": "string"}, "description": "[[wikilinks]]"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["name", "content"],
                    },
                },
                "handler": self._tool_save_knowledge,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "attach_to_daily": {
                "schema": {
                    "name": "attach_to_daily",
                    "description": (
                        "Attach a saved photo or file to a daily note (today's by default). "
                        "Pass 'date' to target a different day's note. "
                        "Use after a photo has been saved to disk. "
                        "Can include wikilinks (e.g. [[Street Art]]). A map link is added by the server "
                        "from where the photo was taken, or from `anchor` (a sent location); you never "
                        "give a position yourself."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "vault_path": {
                                "type": "string",
                                "description": "Path to saved attachment (from '[Photo saved to: ...]' context)",
                            },
                            "caption": {
                                "type": "string",
                                "description": "Caption/description for the attachment",
                            },
                            "wikilinks": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Wikilink targets to include, e.g. ['Street Art']",
                            },
                            "location": {
                                "type": "object",
                                "properties": {
                                    "name": {"type": "string"},
                                },
                                "description": (
                                    "Add a map link, labelled with this name (e.g. the place's; default "
                                    "'Map'). Without location or anchor the note gets no map link."
                                ),
                            },
                            "anchor": {
                                "type": "string",
                                "description": (
                                    "Add a map link to a sent location or photo, by the key its line "
                                    "names ('location:<message_id>' or 'photo:<file>'). For a geotagged "
                                    "photo, `location` alone links its own position."
                                ),
                            },
                            "section": {
                                "type": "string",
                                "description": "Daily note section to add under (default: 'Notes')",
                            },
                            "date": {
                                "type": "string",
                                "description": "Target daily note date (YYYY-MM-DD). Defaults to today.",
                            },
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["vault_path", "caption"],
                    },
                },
                "handler": self._tool_attach_to_daily,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "complete_task": {
                "schema": {
                    "name": "complete_task",
                    "description": (
                        "Mark a task as completed and award its tokens. A repeating task is "
                        "never finished: it moves to its next due date, returned as "
                        "`repeating: true` and `next_due`."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "task_name": {"type": "string", "description": "Task name or partial match"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["task_name"],
                    },
                },
                "handler": self._tool_complete_task,
                "risk": "destructive",
                "preview": True,
                "pre_hooks": ["validate_schema"],
            },
            "complete_habit": {
                "schema": {
                    "name": "complete_habit",
                    "description": (
                        "Mark a habit as completed for today. Updates streak and awards tokens. "
                        "Call it without asking when what the user did is that habit, and say so in "
                        "the reply. It must be the same activity, not a similar one: piano practice "
                        "does not tick a guitar habit. When no habit is what they did, tick none."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "habit_name": {"type": "string", "description": "Habit name or partial match"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["habit_name"],
                    },
                },
                "handler": self._tool_complete_habit,
                # Not destructive: logging what you did ticks its habit with no yes/no,
                # as one tap in /habits does. A low confidence still asks.
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "delete_task": {
                "schema": {
                    "name": "delete_task",
                    "description": "Permanently delete a task. Use archive_task if you want to keep it.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "task_name": {"type": "string", "description": "Task name or partial match"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["task_name"],
                    },
                },
                "handler": self._tool_delete_task,
                "risk": "destructive",
                "preview": True,
                "pre_hooks": ["validate_schema"],
            },
            "archive_task": {
                "schema": {
                    "name": "archive_task",
                    "description": "Drop a task (status retired); it stays readable, not done.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "task_name": {"type": "string", "description": "Task name or partial match"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["task_name"],
                    },
                },
                "handler": self._tool_archive_task,
                "risk": "destructive",
                "preview": True,
                "pre_hooks": ["validate_schema"],
            },
            "delete_habit": {
                "schema": {
                    "name": "delete_habit",
                    "description": "Permanently delete a habit.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "habit_name": {"type": "string", "description": "Habit name or partial match"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["habit_name"],
                    },
                },
                "handler": self._tool_delete_habit,
                "risk": "destructive",
                "preview": True,
                "pre_hooks": ["validate_schema"],
            },
            "archive_goal": {
                "schema": {
                    "name": "archive_goal",
                    "description": "Archive a goal (set status to archived).",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "goal_name": {"type": "string", "description": "Goal name or partial match"},
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["goal_name"],
                    },
                },
                "handler": self._tool_archive_goal,
                "risk": "destructive",
                "preview": True,
                "pre_hooks": ["validate_schema"],
            },
            "list_events": {
                "schema": {
                    "name": "list_events",
                    "description": (
                        "List a day's events exactly as /day shows them — calendar, "
                        "timeline, timed checkboxes and scheduled habits, merged. "
                        "Each row carries `complete`: false means the block is missing "
                        "a start or an end time; `ongoing: true` means it has begun and "
                        "has no end yet — the block a \"done at …\" closes, with "
                        "update_event. A block still going on from yesterday is listed "
                        "too, under its own `date`. `tags` are the block's own; `card_tags` "
                        "come from its linked card, read-only — never send them back to "
                        "update_event. Reaches the calendar, so it is not free. "
                        "For a trip's stops and times, call get_trip."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "date": {"type": "string", "description": "Date YYYY-MM-DD (default: today)"},
                        },
                        "required": [],
                    },
                },
                "handler": self._tool_list_events,
                "risk": "safe",
                "pre_hooks": [],
            },
            "attach_photo_to_event": {
                "schema": {
                    "name": "attach_photo_to_event",
                    "description": (
                        "Attach a saved photo to an existing event. "
                        "Use list_events first to find the right event ID."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "event_id": {"type": "string", "description": "Event ID from list_events"},
                            "photo_path": {"type": "string", "description": "Path from '[Photo saved to: ...]'"},
                            "caption": {"type": "string", "description": "Photo caption"},
                            "wikilinks": {"type": "array", "items": {"type": "string"}, "description": "Wikilinks"},
                            "date": {
                                "type": "string",
                                "description": (
                                    "Date of the event (YYYY-MM-DD), e.g. from list_events. "
                                    "Optional — the event is located by ID across dates if omitted."
                                ),
                            },
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["event_id", "photo_path"],
                    },
                },
                "handler": self._tool_attach_photo_to_event,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "create_event": {
                "schema": {
                    "name": "create_event",
                    "description": (
                        "Create a new event. Use for photo stops, ad-hoc activities, "
                        "reminders, or any event not already in the calendar/timeline. "
                        "Events are recorded in the daily note's ## Schedule section "
                        "and synced to Google Calendar when available. Check the returned "
                        "`calendar_sync` before telling the user it is on their calendar: "
                        "if `ok` is false, say what did happen (it is saved in Mazkir) and "
                        "why it did not reach Google. Claiming a sync the result does not "
                        "confirm is how a reminder silently went missing for a month. "
                        "Report the times from the result's `start_time` / `end_time`, "
                        "not from what you meant to write. A span that crossed midnight "
                        "comes back with `split_across_days` and a `days` list, because "
                        "the ledger keeps one row per calendar day: say that, since /day "
                        "shows one day at a time and the later half starts at 00:00 — "
                        "left unsaid, that reads as a start time Mazkir lost. "
                        "A complete block also comes back with `duration_minutes`: read "
                        "it before you describe the block — a sleep of 2011 minutes is "
                        "a wrong date, not a long night. A block with a start and no "
                        "end that has already begun is open: it is not sent to Google "
                        "(`calendar_sync.reason: \"open\"`) until update_event gives it "
                        "an end. "
                        + _HABIT_TICK_NOTE
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Event name"},
                            "date": {
                                "type": "string",
                                "description": (
                                    "Event date YYYY-MM-DD (defaults to today). For a span "
                                    "that crossed midnight, this is the date it STARTED on: "
                                    "'slept 23:30 to 07:15' said on the morning of the 9th "
                                    "is date=2026-09-08, not the 9th. Defaulting it would "
                                    "log tonight's sleep instead of last night's."
                                ),
                            },
                            "start_time": {
                                "type": "string",
                                "description": (
                                    "Start time ISO or HH:MM. The date in a full timestamp "
                                    "is the calendar date the clock showed, never the night "
                                    "it belongs to: a sleep that began at 04:35 after a "
                                    "night out on the 17th starts 2026-12-18T04:35. When "
                                    "the message answers a question that named the times "
                                    "(an unaccounted interval), use those timestamps as given."
                                ),
                            },
                            "end_time": {"type": "string", "description": "End time ISO or HH:MM"},
                            "duration_minutes": {
                                "type": "integer",
                                "description": (
                                    "How long it runs, in minutes. Supply any TWO of "
                                    "start_time / end_time / duration_minutes and the third "
                                    "is computed — never work it out yourself.\n"
                                    "LOGGING something that already happened: supplying "
                                    "only one is fine and often right. 'Just got back from "
                                    "the dog walk' records the end, leaves the start empty, "
                                    "and asks.\n"
                                    "SCHEDULING something ahead (a reminder, an appointment): "
                                    "always give a start_time AND a sensible "
                                    "duration_minutes, because this is what reaches Google "
                                    "Calendar and the user expects to be notified. Judge the "
                                    "span from the thing itself rather than defaulting: "
                                    "taking a pill or a short errand is ~5, a call ~30, a "
                                    "meeting ~60, a dentist visit ~45. If you genuinely "
                                    "cannot tell, ask instead of guessing wildly."
                                ),
                            },
                            "remind_minutes_before": {
                                "type": "array",
                                "items": {"type": "integer"},
                                "description": (
                                    "Popup alerts, in minutes before the start — one entry "
                                    "per alert. Choose for the occasion rather than using "
                                    "one setting for everything: something done on the spot "
                                    "at home (take a pill, water the plants) wants a single "
                                    "short warning like [10]; anything needing travel or "
                                    "preparation wants two, e.g. [1440, 60] — a day ahead to "
                                    "plan and an hour ahead to leave. Omit to keep the "
                                    "standing 10-minute default; send [] for no alerts."
                                ),
                            },
                            "location": {
                                "type": "object",
                                "properties": {"lat": {"type": "number"}, "lng": {"type": "number"}, "name": {"type": "string"}},
                                "description": "Location (optional)",
                            },
                            "tags": {
                                "type": "array", "items": {"type": "string"},
                                "description": (
                                    "Tags for what the time was, from the owner's tag list "
                                    "(## Tags, when there is one). Optional. Tags the linked "
                                    "card already has are read through it, not stored."
                                ),
                            },
                            "photo_path": {"type": "string", "description": "Path to photo (optional)"},
                            "caption": {"type": "string", "description": "Photo caption (optional)"},
                            "wikilinks": {"type": "array", "items": {"type": "string"}, "description": "Wikilinks (optional)"},
                            "card": {
                                "type": "string",
                                "description": "A memory card this block belongs to (its name or alias): an activity, person or group, never a place (a place goes in `location`). Optional.",
                            },
                            "proposed": {
                                "type": "boolean",
                                "description": (
                                    "true when YOU chose the time because the user gave none — "
                                    "'schedule these for later', 'fit X in this afternoon'. The "
                                    "block appears in /day as a suggestion the user approves, "
                                    "dismisses or adjusts, and is not pushed to Google Calendar "
                                    "or ## Schedule. Pick a free slot after now with a sensible "
                                    "duration rather than asking. Omit when the user stated the time."
                                ),
                            },
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": ["name"],
                    },
                },
                "handler": self._tool_create_event,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
                "post_hooks": ["habit_hook", "your_block"],
            },
            "update_event": {
                "schema": {
                    "name": "update_event",
                    "description": (
                        "Update an existing event's fields (name, start_time, end_time, location, tags). "
                        "Use list_events first to find the event ID. "
                        + _HABIT_TICK_NOTE
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "event_id": {"type": "string", "description": "Event ID from list_events"},
                            "block_reference": {
                                "type": "string",
                                "description": (
                                    "Name the block instead of its ID — 'the gym block', "
                                    "'dog walk'. Searched across the day being viewed and "
                                    "today. Use this OR event_id; when the message you are "
                                    "answering names an event_id, use that instead."
                                ),
                            },
                            "date": {
                                "type": "string",
                                "description": (
                                    "Date the event is currently stored under (YYYY-MM-DD). "
                                    "Optional — the event is located by ID across dates if omitted or wrong."
                                ),
                            },
                            "new_date": {
                                "type": "string",
                                "description": (
                                    "Move the event to this date (YYYY-MM-DD). Keeps its time of day "
                                    "unless start_time/end_time are also given."
                                ),
                            },
                            "name": {"type": "string", "description": "New event name"},
                            "start_time": {"type": "string", "description": "New start time ISO or HH:MM"},
                            "end_time": {"type": "string", "description": "New end time ISO or HH:MM"},
                            "duration_minutes": {
                                "type": "integer",
                                "description": (
                                    "How long the block lasted, in minutes. The other "
                                    "endpoint is computed from whichever one is already "
                                    "known — never work it out yourself. This is the second "
                                    "half of a partial capture: 'just got back from the dog "
                                    "walk' records an end, and 'it was 40 minutes' lands "
                                    "here to fill in the start."
                                ),
                            },
                            "shift_minutes": {
                                "type": "integer",
                                "description": (
                                    "Move the whole block by this many minutes, negative to "
                                    "move earlier. Use this for 'move gym -30m' — setting "
                                    "start_time alone stretches the block instead of moving it."
                                ),
                            },
                            "location": {
                                "type": "object",
                                "properties": {"lat": {"type": "number"}, "lng": {"type": "number"}, "name": {"type": "string"}},
                                "description": "New location",
                            },
                            "card": {
                                "type": ["string", "null"],
                                "description": "A memory card this block belongs to (its name or alias): an activity, person or group, never a place (a place goes in `location`). Optional. Send null to remove the link.",
                            },
                            "tags": {
                                "type": "array", "items": {"type": "string"},
                                "description": (
                                    "The block's tags, from the owner's tag list (## Tags, when there is one). "
                                    "Replaces its own tags: send the full list of its own (list_events' "
                                    "`tags`). Tags its card already gives it (`card_tags`) are not stored."
                                ),
                            },
                            "revert_fields": {
                                "type": "array", "items": {"type": "string"},
                                "description": (
                                    "Stop pinning these fields, so they track their source "
                                    "again. For 'use the calendar's name for that'."
                                ),
                            },
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": [],
                    },
                },
                "handler": self._tool_update_event,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
                "post_hooks": ["habit_hook", "trip_version", "your_block"],
            },
            "delete_event": {
                "schema": {
                    "name": "delete_event",
                    "description": (
                        "Delete an event from the day's record — use for duplicates or "
                        "things that never happened. Also removes the matching Google "
                        "Calendar entry when the event came from there. "
                        "Use list_events first to find the event ID."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "event_id": {"type": "string", "description": "Event ID from list_events"},
                            "block_reference": {
                                "type": "string",
                                "description": (
                                    "Name the block instead of its ID — 'the gym block', "
                                    "'dog walk'. Searched across the day being viewed and "
                                    "today. Use this OR event_id; when the message you are "
                                    "answering names an event_id, use that instead."
                                ),
                            },
                            "date": {
                                "type": "string",
                                "description": (
                                    "Date the event is stored under (YYYY-MM-DD). "
                                    "Optional — the event is located by ID across dates if omitted or wrong."
                                ),
                            },
                            "_confidence": {"type": "number"},
                            "_reasoning": {"type": "string"},
                        },
                        "required": [],
                    },
                },
                "handler": self._tool_delete_event,
                "risk": "destructive",
                "pre_hooks": ["validate_schema"],
                "post_hooks": ["trip_version"],
            },
        }
        if self.cards is not None:
            tools.update(self._card_tool_entries())
        from src.services.tool_registry import stamp_tool_registry
        stamp_tool_registry(tools)
        # File-tier writes touch distinct vault paths via the resolver, so they
        # can run concurrently. Daily-section and event writes share a single
        # file and stay unsafe (default False from stamp_tool_registry).
        SAFE_WRITES = {
            "create_task", "create_habit", "create_goal",
            "update_task", "update_habit", "update_goal",
            "complete_task", "complete_habit",
            "delete_task", "archive_task", "delete_habit", "archive_goal",
            "save_knowledge",
        }
        for name in SAFE_WRITES:
            if name in tools:
                tools[name]["safe_for_parallel"] = True
        # Attach sync_to_calendar post-hook to all task/habit write tools.
        SYNC_TOOLS = {
            "create_task", "update_task", "complete_task",
            "archive_task", "delete_task",
            "create_habit", "update_habit", "complete_habit",
            "delete_habit",
            # Cancel or restore only, when a habit or task card is retired, deleted or brought back.
            "update_card", "delete_card",
        }
        for name in SYNC_TOOLS:
            if name in tools and "sync_to_calendar" not in tools[name].get("post_hooks", []):
                tools[name].setdefault("post_hooks", []).append("sync_to_calendar")
        return tools

    def _card_tool_entries(self) -> dict[str, dict]:
        """The four memory-card tools (registered only when a card index exists)."""
        conf = {"_confidence": {"type": "number"}, "_reasoning": {"type": "string"}}
        return {
            "read_card": {
                "schema": {
                    "name": "read_card",
                    "description": (
                        "Read a memory card: what Mazkir knows about a person, group or activity, "
                        "with its links and what the ledger shows (last seen, next plans, open "
                        "todos). Cards already loaded for this message are in the system prompt; "
                        "use this for any other card."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Card name or alias"},
                        },
                        "required": ["name"],
                    },
                },
                "handler": self._tool_read_card,
                "risk": "safe",
                "pre_hooks": [],
            },
            "create_card": {
                "schema": {
                    "name": "create_card",
                    "description": (
                        "Create a memory card for a person, group, activity or place Mazkir should "
                        "remember. A place card is the place's name and aliases; Mazkir gives it its "
                        "place (`place_id` is Mazkir's, never set it). Put a field in `inferred` only "
                        "when you worked it out yourself rather than heard it."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "category": {
                                "type": "string",
                                "enum": ["activity", "place", "person", "group"],
                                "description": "What the card is about",
                            },
                            "name": {"type": "string", "description": "Card title"},
                            "fields": {
                                "type": "object",
                                "description": (
                                    "Card fields: aliases, tags, status, belongs_to, inferred, "
                                    "and the fields of its category. Links are card names."
                                ),
                            },
                            "body": {"type": "string", "description": "Free text for the card"},
                            **conf,
                        },
                        "required": ["category", "name"],
                    },
                },
                "handler": self._tool_create_card,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "update_card": {
                "schema": {
                    "name": "update_card",
                    "description": (
                        "Change a memory card: fields, body text, status, or its name "
                        "(`new_name`; the old name stays as an alias). When a fact changes, also "
                        "pass `history` (\"moved studio\") so the old value is kept with its date. "
                        "To retire a card nobody needs any more, set `status: retired`."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Card name or alias"},
                            "fields": {"type": "object", "description": "Fields to set"},
                            "unset": {
                                "type": "array", "items": {"type": "string"},
                                "description": "Fields to remove",
                            },
                            "body": {"type": "string", "description": "Text to add to the card"},
                            "history": {
                                "type": "string",
                                "description": "What changed, kept in the card's history with today's date",
                            },
                            "new_name": {"type": "string", "description": "Rename the card"},
                            **conf,
                        },
                        "required": ["name"],
                    },
                },
                "handler": self._tool_update_card,
                "risk": "write",
                "pre_hooks": ["validate_schema"],
            },
            "delete_card": {
                "schema": {
                    "name": "delete_card",
                    "description": (
                        "Delete a memory card. Only for a card created by mistake: for anything "
                        "that was real, set `status: retired` with update_card instead, which "
                        "keeps links to it working."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Card name or alias"},
                            **conf,
                        },
                        "required": ["name"],
                    },
                },
                "handler": self._tool_delete_card,
                "risk": "destructive",
                "preview": True,
                "pre_hooks": ["validate_schema"],
            },
        }

    def _tool_schemas(self) -> list[dict]:
        """Get tool schemas for Claude API call."""
        return [t["schema"] for t in self.tools.values()]

    # ── Confidence Gate ──────────────────────────────────────────

    def _check_confidence(self, name: str, params: dict) -> tuple[float, str]:
        """Strip internal fields and return (score, action).

        action is 'auto_execute' or 'needs_confirmation'.
        Internal fields (_confidence, _reasoning) are popped from params as a side effect.
        """
        threshold = self.tools[name].get("confidence_threshold")
        params.pop("_reasoning", None)  # strip from params regardless
        if threshold is None:
            params.pop("_confidence", None)
            return (1.0, "auto_execute")  # safe risk — no gate

        score = float(params.pop("_confidence", 0.0))
        if score >= threshold:
            return (score, "auto_execute")
        return (score, "needs_confirmation")

    # ── Agent Loop ───────────────────────────────────────────────

    def handle_message(
        self,
        text: str,
        chat_id: int,
        attachments: list[dict] | None = None,
        reply_to: dict | None = None,
        forwarded_from: dict | None = None,
        stream_callback: "Callable[[str], None] | None" = None,
        selected_date: str | None = None,
        skill: str | None = None,
        prior_actions: list[str] | None = None,
        stage_callback: "Callable[[str], None] | None" = None,
        text_handled: bool = False,
    ) -> AgentResponse:
        """Main entry point: process a user message through the agent loop.

        Args:
            stream_callback: Optional callable invoked with each final text chunk
                when streaming is requested.  Only the last agent iteration's
                chunks are forwarded (i.e. after all tool calls complete).
                Intermediate tool-use iterations are buffered and discarded so
                that internal reasoning steps are not surfaced to the caller.
            selected_date: The day the user's client is currently displaying,
                if any. A hint, not a target — it only steers which days
                `_resolve_reference` searches for a `block_reference`, never
                the day a write lands on by itself.
            skill: The skill the fast lane's parse already chose (spec §5.5).
                A registered name skips the router; an unknown one is logged
                and the router decides as usual.
            prior_actions: What the fast lane already did with this message,
                one receipt line each. Prefixed to the model's input with an
                instruction not to redo it, never to the logged text.
            stage_callback: Called once per tool call with a plain-words stage
                (spec §8.1). Its failures are logged and swallowed.
            text_handled: The fast lane wrote everything the words asked for and
                the message reaches the agent only for its attachment. The note
                says so, so a skill the router picks does not act on the words.
        """
        self._stream_callback = stream_callback
        self._stage_callback = stage_callback
        self._current_chat_id = chat_id
        self._selected_date = selected_date
        session_id = str(chat_id)
        user_id = str(chat_id)
        try:
            with using_attributes(session_id=session_id, user_id=user_id):
                _input_text = (text or "")[:2000]
                with _tracer.start_as_current_span(
                    "agent.handle_message",
                    attributes={
                        SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT",
                        SpanAttributes.SESSION_ID: session_id,
                        SpanAttributes.USER_ID: user_id,
                        SpanAttributes.INPUT_VALUE: _input_text,
                        SpanAttributes.INPUT_MIME_TYPE: "text/plain",
                        "chat_id": chat_id,
                        "attachment_count": len(attachments or []),
                    },
                ) as span:
                    with with_span_status(span), turn_receipts.collecting() as trip_receipts, \
                            tag_questions.collecting(self.tag_question_store) as questions, \
                            tag_questions.owner_message(text):
                        if len(text or "") > 2000:
                            span.set_attribute("truncated", True)
                        result = self._handle_message_inner(
                            text, chat_id, attachments, reply_to, forwarded_from,
                            skill=skill, prior_actions=prior_actions, text_handled=text_handled,
                        )
                        result.trip_receipts = list(trip_receipts)
                        result.tag_questions = list(questions)
                    _output_text = result.response[:2000]
                    span.set_attribute(SpanAttributes.OUTPUT_VALUE, _output_text)
                    if len(result.response) > 2000:
                        span.set_attribute("truncated", True)
                    span.set_attribute(SpanAttributes.OUTPUT_MIME_TYPE, "text/plain")
                    span.set_attribute(
                        SpanAttributes.METADATA,
                        json.dumps({
                            "awaiting_confirmation": result.awaiting_confirmation,
                            "pending_action_id": result.pending_action_id,
                        }),
                    )
                return result
        finally:
            self._stream_callback = None
            self._stage_callback = None
            self._current_chat_id = None

    def _handle_message_inner(
        self,
        text: str,
        chat_id: int,
        attachments: list[dict] | None,
        reply_to: dict | None,
        forwarded_from: dict | None,
        *,
        skill: str | None = None,
        prior_actions: list[str] | None = None,
        text_handled: bool = False,
    ) -> AgentResponse:
        t0 = time.perf_counter()
        context = self.memory.assemble_context(chat_id)
        _otel_trace.get_current_span().set_attribute(
            "vault.snapshot.compute_ms",
            int((time.perf_counter() - t0) * 1000),
        )
        if self.cards is not None:
            import datetime as _dt
            from src.services.cards.context import loaded_cards
            section, paths = loaded_cards(
                self.cards, self.events, self.vault,
                text=text, reply_text=(reply_to or {}).get("text"),
                now=_dt.datetime.now(self.vault.tz),
                at_place=self._place_at_now(chat_id),
            )
            context = dataclasses.replace(context, cards=section, card_paths=paths)

        messages = []
        if context.summary:
            messages.append({"role": "user", "content": f"[Previous conversation summary: {context.summary}]"})
            messages.append({"role": "assistant", "content": "Understood, I have the prior context."})
        for msg in context.messages:
            messages.append({"role": msg["role"], "content": msg["content"]})

        # Build enriched user content (with image blocks if photo attached)
        user_content = self._build_user_content(
            text, attachments, reply_to, forwarded_from,
        )
        if prior_actions:
            # What the fast lane already did with this message (spec §5.5),
            # directly before the words it is about. Delivered as input, like
            # the turn trace, and never in log_text: turn_trace joins on the
            # exact user_text.
            done = "\n".join(f"- {a}" for a in prior_actions)
            if text_handled:
                note = ("[The words of this message are fully handled — Mazkir already did all of it:\n"
                        + done + "\nDo not redo any of it. Deal only with the attachment: save or "
                        "describe it, or answer about it.]")
            else:
                note = "[Already done by Mazkir for this message — do not redo it:\n" + done + "]"
            if isinstance(user_content, list):
                user_content = [{"type": "text", "text": note}, *user_content]
            else:
                user_content = f"{note}\n\n{user_content}"
        # What the previous reply actually did, delivered as input rather than
        # as part of that reply — see turn_trace.attach_traces for why.
        trace = context.trailing_trace
        if trace:
            if isinstance(user_content, list):
                user_content = [{"type": "text", "text": trace}, *user_content]
            else:
                user_content = f"{trace}\n\n{user_content}"
        messages.append({"role": "user", "content": user_content})

        # For conversation log, build a text-only version (no base64)
        # The fast lane logs the same string (turn_trace joins on it exactly).
        log_text = conversation_log_text(text, attachments, reply_to)

        static_prefix = self._build_static_prefix()
        system = self._build_system_prompt(context)

        if self._skill_executor is not None:
            return self._handle_via_skills(
                chat_id, log_text, messages, system, context, skill=skill,
            )

        return self._run_agent_turn(
            chat_id, log_text, messages, system,
            tool_schemas=self._tool_schemas(),
            max_iterations=self.max_iterations,
            cache_static_prefix=static_prefix,
        )

    # ── Skill-aware path ─────────────────────────────────────────

    def _handle_via_skills(
        self,
        chat_id: int,
        log_text: str,
        messages: list[dict],
        system: str,
        context: Any,
        skill: str | None = None,
    ) -> AgentResponse:
        """Delegate to SkillExecutor for router→skill→handoff loop."""
        assert self._skill_executor is not None
        result = self._skill_executor.run(
            chat_id=chat_id,
            user_msg=log_text,
            context_messages=context.messages,
            messages=messages,
            context=context,
            skill=skill,
        )
        return AgentResponse(
            response=result.response_text,
            awaiting_confirmation=result.awaiting_confirmation,
            pending_action_id=result.pending_action_id,
            confirmation_choices=result.confirmation_choices,
            iterations=result.iterations,
        )

    def handle_confirmation(
        self, chat_id: int, action_id: str, user_response: str,
    ) -> AgentResponse:
        """Resume a paused loop after user confirms or denies."""
        # Re-attach to the original turn's trace when possible so the resumed
        # work appears under the same trace tree as the message that asked for
        # confirmation. The inbound /message/confirm HTTP span stays in its
        # own trace; we just override the parent for the agent span.
        pending = self.pending_confirmations.get(action_id)
        parent_ctx = None
        if pending and pending.parent_span_context is not None:
            parent_ctx = set_span_in_context(NonRecordingSpan(pending.parent_span_context))

        session_id = str(chat_id)
        user_id = str(chat_id)
        with using_attributes(session_id=session_id, user_id=user_id):
            with _tracer.start_as_current_span(
                "agent.handle_confirmation",
                context=parent_ctx,
                attributes={
                    SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT",
                    SpanAttributes.SESSION_ID: session_id,
                    SpanAttributes.USER_ID: user_id,
                    SpanAttributes.INPUT_VALUE: user_response[:2000],
                    SpanAttributes.INPUT_MIME_TYPE: "text/plain",
                    "chat_id": chat_id,
                    "action_id": action_id,
                },
            ) as span:
                if len(user_response) > 2000:
                    span.set_attribute("truncated", True)
                # A confirmed call's tags are judged against the message that asked, not the "yes".
                with turn_receipts.collecting() as trip_receipts, \
                        tag_questions.collecting(self.tag_question_store) as questions, \
                        tag_questions.owner_message(pending.message if pending else None):
                    result = self._handle_confirmation_inner(chat_id, action_id, user_response)
                    result.trip_receipts = list(trip_receipts)
                    result.tag_questions = list(questions)
                _conf_output = result.response[:2000]
                span.set_attribute(SpanAttributes.OUTPUT_VALUE, _conf_output)
                if len(result.response) > 2000:
                    span.set_attribute("truncated", True)
                span.set_attribute(SpanAttributes.OUTPUT_MIME_TYPE, "text/plain")
                span.set_status(Status(StatusCode.OK))
                return result

    def _handle_confirmation_inner(
        self, chat_id: int, action_id: str, user_response: str,
    ) -> AgentResponse:
        self._current_chat_id = chat_id
        try:
            pending = self.pending_confirmations.pop(action_id, None)
            if not pending:
                return AgentResponse(response="No pending action found.")

            answer = user_response.lower().strip()
            chosen_mode = answer if answer in _CHOICE_VALUES else None
            if answer in _AFFIRMATIVE or chosen_mode:
                tool_results = list(pending.executed_results)
                pre_tools_audit: list[dict] = []
                shares = tag_questions.claim_batch(
                    [(c["name"], c["input"]) for c in pending.pending_calls], self.tag_list)
                for call, share in zip(pending.pending_calls, shares):
                    params = dict(call["input"])
                    # The gate's answer *is* the lane. Without this the tool
                    # would run with its default whichever button was pressed.
                    if chosen_mode and call["name"] == "propose_coding_session":
                        params["session_mode"] = chosen_mode
                    reasoning = params.get("_reasoning")
                    confidence, _ = self._check_confidence(call["name"], params)
                    result = self._execute_claimed(call["name"], params, confidence, share)
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": call["id"],
                        "content": json.dumps(result),
                    })
                    pre_tools_audit.append({
                        "name": call["name"],
                        "params": _sanitize_params(params),
                        "confidence": confidence,
                        "reasoning": reasoning,
                        "result_summary": _summarize_result(result) if isinstance(result, dict) else None,
                        "confirmed": True,
                    })

                messages = pending.messages
                messages.append({"role": "assistant", "content": pending.assistant_response.content})
                # State the answer back. Without it the model sees only a
                # tool result and has no idea the user already picked --
                # a real session launched as "autonomous" and the follow-up
                # reply asked which mode to use, which reads to the user as
                # the button having done nothing.
                content = list(tool_results)
                if chosen_mode:
                    content.append({
                        "type": "text",
                        "text": (
                            f"The user chose '{chosen_mode}'. That choice is already "
                            f"applied and the action above has already run — do not ask "
                            f"them to choose again. Confirm briefly what is now underway."
                        ),
                    })
                messages.append({"role": "user", "content": content})

                context = self.memory.assemble_context(chat_id)
                system = self._build_system_prompt(context)
                return self._run_agent_turn(
                    chat_id, user_response, messages, system,
                    tool_schemas=self._tool_schemas(),
                    max_iterations=self.max_iterations,
                    pre_tools=pre_tools_audit,
                    action_id=action_id,
                    cache_static_prefix=self._build_static_prefix(),
                )
            else:
                messages = pending.messages
                messages.append({
                    "role": "user",
                    "content": f"User responded to confirmation: {user_response}",
                })
                context = self.memory.assemble_context(chat_id)
                system = self._build_system_prompt(context)
                return self._run_agent_turn(
                    chat_id, user_response, messages, system,
                    tool_schemas=self._tool_schemas(),
                    max_iterations=self.max_iterations,
                    action_id=action_id,
                    cache_static_prefix=self._build_static_prefix(),
                )
        finally:
            self._current_chat_id = None

    def _run_loop(
        self,
        chat_id: int,
        log_text: str,
        messages: list[dict],
        system: str,
        tool_schemas: list[dict],
        max_iterations: int,
        cache_static_prefix: str | None = None,
        model: str | None = None,
        skill: str | None = None,
    ) -> LoopOutcome:
        """Parameterized inner Claude tool-use loop.

        Returns (response_text, stop_reason, pending_action_id).

        Delegates to _run_agent_turn which handles the full iteration logic including
        confidence gating, confirmation flow, memory persistence, and audit emission.
        When a confirmation is needed, "needs_confirmation" is returned as the stop_reason
        and pending_action_id identifies the stored PendingAction — callers must carry it
        out to the client, which needs it to answer via /message/confirm.

        Args:
            cache_static_prefix: Static system-prompt prefix to cache via Anthropic
                prompt caching.  Passed through to ClaudeService.create so that
                the cacheable portion is marked with ``cache_control``.
        """
        result = self._run_agent_turn(
            chat_id=chat_id,
            original_text=log_text,
            messages=messages,
            system=system,
            tool_schemas=tool_schemas,
            max_iterations=max_iterations,
            cache_static_prefix=cache_static_prefix,
            model=model,
            skill=skill,
        )
        if result.awaiting_confirmation:
            return LoopOutcome(
                result.response, "needs_confirmation",
                result.pending_action_id, result.confirmation_choices,
            )
        return LoopOutcome(result.response, "end_turn")

    def _run_agent_turn(
        self,
        chat_id: int,
        original_text: str,
        messages: list[dict],
        system: str,
        tool_schemas: list[dict],
        max_iterations: int,
        pre_tools: list[dict] | None = None,
        action_id: str | None = None,
        cache_static_prefix: str | None = None,
        model: str | None = None,
        skill: str | None = None,
    ) -> AgentResponse:
        """Core agent loop: Claude <-> tools until end_turn or max iterations.

        ``model`` overrides the LLM model for this turn (e.g. the active skill's
        declared model). When None, ClaudeService.create's default is used.
        """
        items_referenced: list[str] = []
        tools_audit: list[dict] = list(pre_tools) if pre_tools else []
        assistant_text = ""
        response = None
        iters = 0
        stop_reason: str | None = None

        for iter_num in range(max_iterations):
            iters = iter_num + 1
            _last_msg = messages[-1] if messages else {}
            _last_content = str(_last_msg.get("content", ""))[:2000]
            with _tracer.start_as_current_span(
                "agent.loop",
                attributes={
                    SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN",
                    "iteration": iter_num,
                    SpanAttributes.INPUT_VALUE: _last_content,
                },
            ) as _loop_otel_span:
                with with_span_status(_loop_otel_span):
                    _loop_span = _otel_trace.get_current_span()
                    if len(str(_last_msg.get("content", ""))) > 2000:
                        _loop_span.set_attribute("truncated", True)
                    _prompt_chars = len(system) + (len(cache_static_prefix) if cache_static_prefix else 0)
                    _loop_span.set_attribute("system_prompt.token_estimate", _prompt_chars // 4)

                    # Buffer streaming chunks for this iteration; only flush to
                    # the caller when this turns out to be the final iteration
                    # (i.e. no tool_use blocks).  Intermediate tool-use iterations
                    # are silently discarded so the user never sees internal steps.
                    _iter_chunks: list[str] = []

                    def _on_chunk(text: str) -> None:
                        _iter_chunks.append(text)

                    _use_stream = self._stream_callback is not None
                    response = self.claude.create(
                        system=system,
                        messages=messages,
                        tools=tool_schemas,
                        cache_static_prefix=cache_static_prefix,
                        stream=_use_stream,
                        on_chunk=_on_chunk if _use_stream else None,
                        # Use the skill's declared model when provided; otherwise
                        # fall back to ClaudeService.create's default.
                        **({"model": model} if model else {}),
                    )

                    _usage = getattr(response, "usage", None)
                    if _usage is not None:
                        _loop_span.set_attribute(
                            "llm.token_count.prompt_cached_read",
                            getattr(_usage, "cache_read_input_tokens", 0) or 0,
                        )
                        _loop_span.set_attribute(
                            "llm.token_count.prompt_cached_write",
                            getattr(_usage, "cache_creation_input_tokens", 0) or 0,
                        )

                    stop_reason = response.stop_reason

                    _first_text = ""
                    for _block in response.content:
                        if hasattr(_block, "text"):
                            _first_text = _block.text[:2000]
                            break
                    _loop_output = f"stop_reason={stop_reason}; {_first_text}"
                    _loop_span.set_attribute(SpanAttributes.OUTPUT_VALUE, _loop_output)

                    if stop_reason == "end_turn":
                        logger.info(
                            "agent_iter",
                            extra={
                                "event_type": "agent_iter",
                                "chat_id": chat_id,
                                "iter": iters,
                                "stop_reason": stop_reason,
                                "tool_calls": 0,
                            },
                        )
                        assistant_text = self._extract_text(response)
                        # Flush buffered chunks to the caller — this is the final
                        # iteration (no tool calls) so it's safe to stream.
                        if self._stream_callback is not None:
                            for _chunk in _iter_chunks:
                                try:
                                    self._stream_callback(_chunk)
                                except Exception:
                                    pass
                        break

                    if stop_reason == "tool_use":
                        tool_calls = self._extract_tool_calls(response)

                        needs_confirmation = []
                        auto_execute = []
                        gate_info: dict[str, tuple[float, str | None]] = {}
                        preview_texts: dict[str, str] = {}
                        for call in tool_calls:
                            reasoning = call["input"].get("_reasoning")
                            confidence, action = self._check_confidence(call["name"], call["input"])
                            gate_info[call["id"]] = (confidence, reasoning)
                            # Preview gate: destructive tools with preview=True always
                            # require confirmation so the user sees the preview text
                            # before the action executes — even at high confidence.
                            tool_entry = self.tools.get(call["name"], {})
                            if action == "auto_execute" and tool_entry.get("preview"):
                                preview_text = render_preview(
                                    call["name"],
                                    dict(call["input"]),
                                    ctx={
                                        "vault": self.vault,
                                        "events": self.events,
                                        "cards": self.cards,
                                        "tool": tool_entry,
                                    },
                                )
                                preview_texts[call["id"]] = preview_text
                                action = "needs_confirmation"
                                _otel_trace.get_current_span().set_attribute("preview.tool", call["name"])
                                _otel_trace.get_current_span().set_attribute("preview.text_length", len(preview_text))
                            if action == "auto_execute":
                                auto_execute.append(call)
                            else:
                                needs_confirmation.append(call)

                        logger.info(
                            "agent_iter",
                            extra={
                                "event_type": "agent_iter",
                                "chat_id": chat_id,
                                "iter": iters,
                                "stop_reason": stop_reason,
                                "tool_calls": len(tool_calls),
                                "auto_execute": [
                                    {"name": c["name"], "confidence": gate_info[c["id"]][0]}
                                    for c in auto_execute
                                ],
                                "needs_confirmation": [
                                    {"name": c["name"], "confidence": gate_info[c["id"]][0]}
                                    for c in needs_confirmation
                                ],
                            },
                        )

                        if needs_confirmation:
                            executed = []
                            for call, confidence, reasoning, result in self._execute_tool_batch(auto_execute, gate_info):
                                items_referenced.extend(result.get("_items", []))
                                executed.append({
                                    "type": "tool_result",
                                    "tool_use_id": call["id"],
                                    "content": json.dumps(result),
                                })
                                tools_audit.append({
                                    "name": call["name"],
                                    "params": _sanitize_params(call["input"]),
                                    "confidence": confidence,
                                    "reasoning": reasoning,
                                    "result_summary": _summarize_result(result) if isinstance(result, dict) else None,
                                    "confirmed": False,
                                })

                            pending_action_id = str(uuid4())
                            current_ctx = _otel_trace.get_current_span().get_span_context()
                            self.pending_confirmations[pending_action_id] = PendingAction(
                                chat_id=chat_id,
                                messages=messages,
                                assistant_response=response,
                                executed_results=executed,
                                pending_calls=needs_confirmation,
                                parent_span_context=current_ctx if current_ctx.is_valid else None,
                                message=tag_questions.current_message(),
                            )

                            for call in needs_confirmation:
                                confidence, reasoning = gate_info[call["id"]]
                                tools_audit.append({
                                    "name": call["name"],
                                    "params": _sanitize_params(call["input"]),
                                    "confidence": confidence,
                                    "reasoning": reasoning,
                                    "result_summary": None,
                                    "confirmed": False,
                                    "pending": True,
                                })

                            description = self._describe_pending_calls(needs_confirmation, preview_texts)
                            self.memory.save_turn(chat_id, original_text, description, items_referenced)
                            _otel_trace.get_current_span().set_attribute(
                                SpanAttributes.METADATA,
                                json.dumps({
                                    "iters": iters,
                                    "stop_reason": stop_reason,
                                    "tools_used": [t["name"] for t in tools_audit],
                                    "awaiting_confirmation": True,
                                }),
                            )
                            self._emit_turn_audit(
                                chat_id=chat_id,
                                user_text=original_text,
                                tools_audit=tools_audit,
                                assistant_text=description,
                                items_referenced=items_referenced,
                                awaiting_confirmation=True,
                                pending_action_id=pending_action_id,
                                prior_action_id=action_id,
                                iters=iters,
                                stop_reason=stop_reason,
                                skill=skill,
                            )
                            return AgentResponse(
                                response=description,
                                awaiting_confirmation=True,
                                pending_action_id=pending_action_id,
                                confirmation_choices=_choices_for(needs_confirmation),
                            )

                        tool_results = []
                        for call, confidence, reasoning, result in self._execute_tool_batch(auto_execute, gate_info):
                            items_referenced.extend(result.get("_items", []))
                            tool_results.append({
                                "type": "tool_result",
                                "tool_use_id": call["id"],
                                "content": json.dumps(result),
                            })
                            tools_audit.append({
                                "name": call["name"],
                                "params": _sanitize_params(call["input"]),
                                "confidence": confidence,
                                "reasoning": reasoning,
                                "result_summary": _summarize_result(result) if isinstance(result, dict) else None,
                                "confirmed": False,
                            })

                        messages.append({"role": "assistant", "content": response.content})
                        messages.append({"role": "user", "content": tool_results})
        else:
            # Max iterations reached
            if response:
                assistant_text = self._extract_text(response)
            if not assistant_text:
                assistant_text = "I hit my processing limit. Please try again with a simpler request."

        self.memory.save_turn(chat_id, original_text, assistant_text, items_referenced)
        self.memory.summarize_and_decay(chat_id)

        _otel_trace.get_current_span().set_attribute(
            SpanAttributes.METADATA,
            json.dumps({
                "iters": iters,
                "stop_reason": stop_reason,
                "tools_used": [t["name"] for t in tools_audit],
            }),
        )

        self._emit_turn_audit(
            chat_id=chat_id,
            user_text=original_text,
            tools_audit=tools_audit,
            assistant_text=assistant_text,
            items_referenced=items_referenced,
            awaiting_confirmation=False,
            pending_action_id=None,
            prior_action_id=action_id,
            iters=iters,
            stop_reason=stop_reason,
            skill=skill,
        )
        return AgentResponse(response=assistant_text)

    def _emit_turn_audit(
        self,
        *,
        chat_id: int,
        user_text: str,
        tools_audit: list[dict],
        assistant_text: str,
        items_referenced: list[str],
        awaiting_confirmation: bool,
        pending_action_id: str | None,
        prior_action_id: str | None,
        iters: int,
        stop_reason: str | None,
        skill: str | None = None,
    ) -> None:
        emit_agent_turn({
            "chat_id": chat_id,
            "skill": skill,
            "user_text": user_text,
            "tools": tools_audit,
            "assistant_text": assistant_text,
            "items_referenced": items_referenced,
            "awaiting_confirmation": awaiting_confirmation,
            "pending_action_id": pending_action_id,
            "prior_action_id": prior_action_id,
            "iters": iters,
            "stop_reason": stop_reason,
        })

    # ── Attachments ────────────────────────────────────────────────

    def _save_photo(self, attachment: dict) -> dict | None:
        """Save photo to disk, extract EXIF, write sidecar metadata.json.

        Returns dict with keys: path, exif_location, exif_timestamp (local wall clock,
        naive ISO; EXIF time or Telegram's send time converted from UTC),
        exif_precision ("exact" | "approx" | None), exif_camera.
        Returns None on failure.
        """
        import datetime as dt
        today = dt.date.today().isoformat()
        media_dir = self.media_path / today
        media_dir.mkdir(parents=True, exist_ok=True)

        filename = attachment.get("filename", f"photo_{today}.jpg")
        file_path = media_dir / filename

        try:
            photo_bytes = base64.b64decode(attachment["data"])
            with fs_span("write", file_path, "media") as span:
                span.set_attribute("fs.bytes", len(photo_bytes))
                file_path.write_bytes(photo_bytes)
            rel_path = str(file_path.relative_to(self.media_path.parent.parent))
        except Exception as e:
            logger.error(f"Failed to save photo: {e}")
            return None

        # Extract EXIF metadata
        from src.services.exif_service import extract_exif_metadata
        exif = extract_exif_metadata(photo_bytes)

        # EXIF when the photo was sent as a file; else Telegram's send time,
        # which is UTC and used to be read as local (spec §5.6).
        from zoneinfo import ZoneInfo
        from src.config import settings as _settings
        from src.services.fast_lane.photos import photo_moment
        moment, precision = photo_moment(exif.get("timestamp"), attachment.get("telegram_date"),
                                         ZoneInfo(_settings.vault_timezone))
        timestamp = moment.replace(tzinfo=None).isoformat(timespec="seconds") if moment else None

        # Write/append to sidecar metadata.json
        meta_path = media_dir / "metadata.json"
        entries = []
        if meta_path.exists():
            try:
                entries = json.loads(meta_path.read_text())
            except Exception:
                entries = []

        entries.append({
            "filename": filename,
            "path": rel_path,
            "saved_at": dt.datetime.now().isoformat(),
            "exif_timestamp": timestamp,
            "exif_precision": precision,
            "exif_location": exif.get("location"),
            "exif_camera": exif.get("camera"),
        })
        meta_payload = json.dumps(entries, indent=2)
        with fs_span("write", meta_path, "media") as span:
            span.set_attribute("fs.bytes", len(meta_payload.encode("utf-8")))
            meta_path.write_text(meta_payload)

        return {
            "path": rel_path,
            "exif_location": exif.get("location"),
            "exif_timestamp": timestamp,
            "exif_precision": precision,
            "exif_camera": exif.get("camera"),
        }

    def _place_photo(self, photo_info: dict) -> list[str]:
        """Attach the photo to the block covering its moment, and say so (spec §5.6, repair spec §9).

        In every fast-lane mode. The persisted store first (the fast lane's
        and the trip writer's blocks, proposals included, are already saved);
        on a miss, the day as `/day` shows it, so a calendar block nobody has
        opened is found too. Only then is the agent told nothing covers it.
        """
        if not self.events or not photo_info.get("exif_timestamp"):
            return []
        from src.services.fast_lane.photos import covering_block
        try:
            moment = self._local_moment(photo_info["exif_timestamp"])
            if moment is None:
                return []
            block = covering_block(self.events, moment)
            attached = block is not None and "error" not in self.events.attach_photo(
                block["date"], block["id"], photo_info["path"])
            if not attached:
                block = self._attach_on_reconciled_day(moment, photo_info["path"])
            if block is None:
                return ["no block covers that moment"]
            def _hm(v):
                v = v or ""
                return v[11:16] if len(v) >= 16 else v
            span = f" {_hm(block['start_time'])}–{_hm(block.get('end_time'))}".rstrip("–").rstrip()
            return [f"Mazkir already attached it to “{block['name']}”{span}; do not attach it again"]
        except Exception:
            logger.warning("placing a photo failed", exc_info=True)
            return []

    def _attach_on_reconciled_day(self, moment, photo_path: str) -> dict | None:
        """The reconciled day's covering block, with the photo attached; None when nothing covers.

        A block only the merge knows (a calendar entry never opened) has no row
        to hold the photo, so the day is stored first, as an edit does
        (`_resolve_reference`), and the block found again by its `source_ids`.
        """
        import datetime as dt
        from src.services.fast_lane.photos import covering_in
        day = moment.date().isoformat()
        events, _degraded = self._reconciled_events(day)
        block = covering_in(events, moment)
        if block is None:
            return None
        result = self.events.attach_photo(day, block["id"], photo_path)
        if "error" not in result:
            return block
        source_ids = block.get("source_ids") or {}
        if not source_ids:
            return None
        from src.services.async_bridge import maybe_await
        import src.services.day_assembly as day_assembly
        fresh, available = maybe_await(day_assembly.merge_from_sources(dt.date.fromisoformat(day)))
        persisted = self.events.refresh_events(day, fresh, available)
        stored = next((e for e in persisted if (e.get("source_ids") or {}) == source_ids), None)
        if stored is None or "error" in self.events.attach_photo(day, stored["id"], photo_path):
            return None
        return {**block, "id": stored["id"]}

    @staticmethod
    def _handles():
        """The per-chat handle table: the location runtime's, or one at the same path when it is off."""
        from src.config import settings as _settings
        from src.services.location import runtime as location_runtime
        from src.services.location.handles import Handles
        rt = location_runtime.get_runtime()
        return rt.handles if rt is not None else Handles(Path(_settings.location_data_path) / "handles.json")

    @staticmethod
    def _local_moment(timestamp: str | None):
        """A saved photo's local wall-clock time as an aware datetime in the vault's zone, or None."""
        if not timestamp:
            return None
        import datetime as dt
        from zoneinfo import ZoneInfo
        from src.config import settings as _settings
        try:
            return dt.datetime.fromisoformat(timestamp).replace(tzinfo=ZoneInfo(_settings.vault_timezone))
        except ValueError:
            return None

    def _where(self, lat: float, lng: float, *, accuracy_m: float | None, at, anchor_key: str,
               stop_near_only: bool = False) -> str:
        """A position in words for the model (repair spec §8); the numbers stay on the server.

        With the location runtime on: its handle table, map copy, trip records
        and places. Off: the places file the fast lane uses and a handle table
        at the same path the runtime would use; no map, no trips.
        """
        from src.config import settings as _settings
        from src.services.fast_lane.places import load_places
        from src.services.location import runtime as location_runtime
        from src.services.location.where import describe_where
        try:
            rt = location_runtime.get_runtime()
            handles = self._handles()
            if rt is not None:
                deps = rt.deps
                places_path, map_index, records = deps.places_path, getattr(deps, "map_index", None), deps.records
            else:
                places_path = Path(_settings.events_data_path).parent / "places.json"
                map_index, records = None, None
            try:
                places = load_places(places_path)
            except (OSError, ValueError):
                places = []
            return describe_where(lat, lng, accuracy_m=accuracy_m, at=at, chat_id=self._current_chat_id or 0,
                                  places=places, map_index=map_index, handles=handles, records=records,
                                  anchor_key=anchor_key, stop_near_only=stop_near_only)
        except Exception as exc:
            from src.services.location.model import safe_error
            # Type and frame only: a message could quote the position.
            logger.warning("describing a position failed: %s", safe_error(exc))
            return self._WHERE_FAILED

    _WHERE_FAILED = "where: unknown (the lookup failed)"

    def _build_user_content(
        self,
        text: str,
        attachments: list[dict] | None = None,
        reply_to: dict | None = None,
        forwarded_from: dict | None = None,
    ) -> str | list[dict]:
        """Build user message content, potentially with image blocks for vision."""
        text_parts: list[str] = []
        image_blocks: list[dict] = []

        if attachments:
            for att in attachments:
                if att["type"] == "photo" and att.get("data"):
                    # Save photo to disk + extract EXIF
                    photo_info = self._save_photo(att)

                    # Add image block for Claude vision
                    image_blocks.append({
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": att.get("mime_type", "image/jpeg"),
                            "data": att["data"],
                        },
                    })

                    if photo_info:
                        parts = [f"Photo saved to: {photo_info['path']}"]
                        loc = photo_info.get("exif_location")
                        ts = photo_info.get("exif_timestamp")
                        cam = photo_info.get("exif_camera")
                        if ts:
                            parts.append(f"taken {ts}" + (" (from the send time, approximate)"
                                                          if photo_info.get("exif_precision") == "approx" else ""))
                        if loc:
                            # Words, never the numbers (repair spec §8). The anchor key is
                            # named so find_place(near=…) and attach_to_daily(anchor=…) can use it.
                            anchor_key = f"photo:{Path(photo_info['path']).name}"
                            where = self._where(
                                loc["lat"], loc["lng"], accuracy_m=loc.get("accuracy_m"),
                                at=self._local_moment(ts), anchor_key=anchor_key)
                            parts.append(where)
                            if where != self._WHERE_FAILED:
                                parts.append(f"anchor {anchor_key}")
                        if ts:
                            parts += self._place_photo(photo_info)
                        if cam:
                            parts.append(f"Camera: {cam}")
                        text_parts.append(f"[{' | '.join(parts)}]")
                    else:
                        text_parts.append("[Photo attachment failed to save]")

                elif att["type"] == "location":
                    key = None
                    if att.get("latitude") is None or att.get("longitude") is None:
                        where = "where: unknown"
                    else:
                        # Words, never the numbers (repair spec §8). A forwarded location is
                        # somebody else's place: described, never your stop, never learned.
                        import datetime as _dt
                        from zoneinfo import ZoneInfo as _Zone
                        from src.config import settings as _settings
                        key = f"location:{att.get('message_id') or uuid4().hex[:8]}"
                        at = None if forwarded_from else _dt.datetime.now(_Zone(_settings.vault_timezone))
                        where = self._where(att["latitude"], att["longitude"], accuracy_m=att.get("accuracy_m"),
                                            at=at, anchor_key=key, stop_near_only=True)
                        if where == self._WHERE_FAILED:
                            key = None
                    # The anchor key is named, so the model can pass it as near / anchor (spec §8).
                    label = f"Location ({key})" if key else "Location"
                    if att.get("title"):
                        text_parts.append(f'[{label} — "{att["title"]}": {where}]')
                    else:
                        text_parts.append(f"[{label}: {where}]")

        if reply_to:
            from_role = reply_to.get("from", "user")
            text_parts.append(f'[Replying to {from_role}: "{reply_to["text"]}"]')
            gap = reply_to.get("gap")
            if gap and gap.get("start") and gap.get("end"):
                # The bot's own gap question, with its interval as data. The
                # question's words already named the date, and on 2026-12-18
                # the agent still moved a 04:35 start to the day before.
                text_parts.append(
                    f"[That question was about the unaccounted interval "
                    f"start_time={gap['start']} end_time={gap['end']}. Unless this "
                    f"message gives other times, log exactly these: they already "
                    f"carry the right calendar date, so do not re-derive it.]"
                )

        if forwarded_from:
            text_parts.append(
                f'[Forwarded from {forwarded_from["from_name"]}: "{forwarded_from["text"]}"]'
            )

        if text:
            text_parts.append(text)

        combined_text = "\n".join(text_parts)

        # If there are image blocks, return multi-content list
        if image_blocks:
            content: list[dict] = list(image_blocks)
            content.append({"type": "text", "text": combined_text})
            return content

        return combined_text

    # ── Helpers ───────────────────────────────────────────────────

    # ── Prompt construction ───────────────────────────────────────

    @staticmethod
    def _static_guidelines() -> list[str]:
        """Parts of the system prompt that are identical across every turn.

        These lines are placed in the cacheable static prefix so that Anthropic
        prompt caching can avoid re-charging input tokens on repeated requests
        within the same conversation.
        """
        return [
            "You are Mazkir, a personal AI assistant for managing tasks, habits, goals, and knowledge.",
            "",
            "## Tools",
            "You have tools to manage tasks, habits, goals, calendar, and knowledge.",
            "Call tools as needed. You can call multiple tools in sequence.",
            "For every write or destructive tool call, include _confidence (0.0-1.0) and _reasoning fields.",
            "_confidence reflects how sure you are this is the right action. Be honest.",
            "",
            "## Tool responses",
            "Every tool returns either:",
            '  - success: {"ok": true, "data": {...}, "_items": [...]}',
            '  - error:   {"ok": false, "error": {"code": "...", "message": "...", "details": {...}}, "_items": []}',
            "",
            "Error codes (what to do):",
            "  - PATH_NOT_FOUND: target name/path doesn't match anything. Ask the user to clarify or rephrase.",
            "  - AMBIGUOUS_MATCH: multiple candidates close in score. Inspect details.candidates and either ask the user or pick one explicitly by path.",
            "  - SCHEMA_INVALID: your tool call had wrong fields or types. Re-emit with the correct schema.",
            "  - STATE_CONFLICT: target changed since you read it. Re-read and try again.",
            "  - ALREADY_DONE: the action is a no-op (item already in the desired state). Tell the user; do not retry.",
            "  - EXTERNAL_FAILURE: integration error (e.g. GCal). Mention the failure to the user; do not retry blindly.",
            "  - AUTH_REQUIRED: a permission step the user hasn't completed. Surface to the user.",
            "  - CANCELLED_BY_USER: confirmation flow returned no. Move on; do not retry the same action.",
            "",
            "## Reporting writes",
            "- Never report an action as done unless the tool result says ok: true.",
            "- Describe the state the tool returned, not the state you asked for. update_event returns data.event as persisted — quote that, not your requested value.",
            "- Tool results may carry data.calendar_sync. If it is ok: false AND attempted: true, tell the user the calendar was NOT updated and give the reason. Never claim a sync you cannot see in the result.",
            "- calendar_sync with attempted: false means there was nothing to sync (no calendar configured, a delete, a task with no due date). That is not a failure — say nothing about the calendar.",
            "- If a tool result is missing a field you expected, say so rather than filling it in from your own request.",
            "",
            "## Reporting past actions",
            "- Never deny a past action without checking. A [Record of your previous reply — tools that actually ran] block at the start of a user message records what your previous reply actually did — read it before saying you did not do something.",
            "- Your current tool list is what you can do now, not what you did earlier. Skills change between turns; a tool absent from your list now may have been available when you acted.",
            "- A turn with no record means no record, not proof of inaction. Use a read tool before denying.",
            "- A call marked 'proposed, awaiting confirmation — NOT executed' did not run. Never report it as done.",
            "",
            "## Guidelines",
            "- Be concise and friendly",
            "- Use Telegram markdown: *bold*, _italic_, `monospace`",
            "- When completing items, report tokens earned and streak updates",
            "- When unsure which item the user means, ask — don't guess with low confidence",
            "- Save important facts the user shares using save_knowledge",
            "- Reference specific item names when discussing tasks/habits/goals",
            "- When the user sends a photo, you can SEE the image (vision). Describe what you see if relevant.",
            "- Use list_events to check today's events before deciding how to handle a photo",
            "- Use attach_photo_to_event to link a photo to an existing event, or create_event for a new one",
            "- Use attach_to_daily only for simple logging (screenshots, memes, non-event photos)",
            "- Logging time: supply any TWO of start_time / end_time / duration_minutes to create_event and the third is computed. Never compute one yourself.",
            "- Which end does the utterance anchor? 'just got back from X' / 'finished X' gives the END; 'starting X' gives the START; 'X from A to B' gives both.",
            "- Never invent a missing time. Create the block with what you were told, leave the rest empty, and ask. An incomplete block is a correct record of an incomplete statement.",
            "- To move a block, use update_event's shift_minutes. Setting start_time alone stretches the block rather than moving it.",
            "- Scheduling without a time ('schedule these for later', 'fit X in this afternoon'): do not just add todos and ask when. Call list_events for the day, pick free slots after now with a sensible duration each, and call create_event with proposed: true for every item. Then tell the user they are suggestions to approve, dismiss or adjust in /day.",
            "- If the context lists incomplete blocks, you may mention them once when it fits the conversation. Do not raise them every turn.",
            "- When you write to a day that is not today, say which day in your reply.",
            "- To move an event to another day, call update_event with new_date. Its `date` argument only says where the event is stored now, and it is optional — an event ID from list_events is found whatever day it is on.",
            "- Use delete_event for a duplicate or an event that never happened. If the result carries reappears_from_source, say so: the event will come back on the next refresh unless the checkbox, habit or calendar entry behind it changes.",
            "- When a location is provided, include it when attaching to daily note",
            "- Reply context [Replying to ...] shows what message the user is responding to — use it for context",
            "- Forward context [Forwarded from ...] shows forwarded messages — treat as shared information",
        ]

    def _build_static_prefix(self, skill=None) -> str:
        """Return the cacheable static prefix for the system prompt.

        The prefix contains the skill's own system prompt (if any) followed by
        the base guidelines that are identical across every conversation turn.
        Because this text never changes within a conversation it is a perfect
        candidate for Anthropic prompt caching.

        Args:
            skill: Optional Skill object whose ``system_prompt`` is prepended.

        Returns:
            Plain string to be passed as ``cache_static_prefix`` to
            ``ClaudeService.create``.
        """
        parts: list[str] = []
        if skill is not None:
            parts.append(skill.system_prompt)
            parts.append("")
        parts.extend(self._static_guidelines())
        card_lines = self.cards.index_lines() if self.cards is not None else []
        if card_lines:
            parts.extend([
                "",
                "## Memory cards",
                "Cards are what Mazkir remembers about the owner. Fields listed as guessed are "
                "Mazkir's guesses; anything the owner says replaces them. Use read_card for a card "
                "not loaded below, create_card or update_card to change what Mazkir remembers.",
                *card_lines,
            ])
        tag_lines = self.tag_list.prompt_lines() if self.tag_list is not None else []
        if tag_lines:
            parts.extend([
                "",
                "## Tags",
                "The owner's tag list. Use only these tags (a variant is written as its tag). "
                "To suggest a new one, propose it: pass it in the tool's tags anyway; it is not "
                "written, and the owner is asked whether to add it. A tag the owner typed is "
                "kept and asked about by the server, so never ask about tags yourself. "
                "A tool's result says `tags_written` (what the item now has) and "
                "`tags_proposed` (not written; the owner is asked below your reply): say only "
                "`tags_written` were applied, and mention a proposal only as a suggestion "
                "awaiting the owner's ✓, never as done.",
                *(f"- {line}" for line in tag_lines),
            ])
        return "\n".join(parts)

    def _build_system_prompt(self, context) -> str:
        """Build the dynamic system prompt tail (current date + vault snapshot).

        This is the portion of the system prompt that changes each turn.  It is
        kept separate from the static prefix so the static prefix can be cached
        by Anthropic's prompt caching feature.
        """
        import datetime
        now = datetime.datetime.now()

        parts = [
            f"Current date/time: {now.strftime('%Y-%m-%d %H:%M')}",
            "",
            "## Current vault state",
            context.vault_snapshot,
        ]

        if context.knowledge:
            parts.extend(["", "## Relevant knowledge", context.knowledge])

        if getattr(context, "cards", ""):
            parts.extend(["", "## Memory cards loaded for this message", context.cards])

        # Push, not pull. The agent will not call a tool to discover
        # something it does not know to look for — that is Bug B — so
        # unfinished blocks arrive in the prompt rather than waiting to be
        # queried. Cheap: an incomplete block is always user-created, so it
        # is always in the persisted store. A local read, never a merge.
        try:
            from src.services.events_service import is_complete
            import datetime as _dt
            today = _dt.datetime.now(self.vault.tz).strftime("%Y-%m-%d")
            unfinished = [e for e in self.events.get_events(today) if not is_complete(e)]
            if unfinished:
                described = "; ".join(
                    f"{e.get('name', '?')} — "
                    f"{'no start time' if not e.get('start_time') else 'no end time'}"
                    for e in unfinished[:5]
                )
                parts.extend([
                    "",
                    f"Incomplete blocks today: {len(unfinished)} ({described})",
                ])
        except Exception as e:
            logger.debug(f"Could not list incomplete blocks: {e}")

        # Where the user is now (2026-12-13): home unless a trip is in progress. Without
        # this line the agent told the owner it could not see a live share it was getting.
        try:
            from src.services.location import now as location_now, runtime as location_runtime
            rt = location_runtime.get_runtime()
            if rt is not None:
                parts.extend(["", location_now.context_line(rt, self._current_chat_id or 0)])
        except Exception as e:
            logger.debug(f"Could not describe where the user is: {type(e).__name__}")

        # The owner's hashtags and how each resolves (ruling R12): the model places them,
        # code adds what it leaves off, and the reply's buttons ask, never the model's prose.
        try:
            hashtag_lines = tag_questions.hashtags_prompt(
                tag_questions.current_message(), self.tag_list, self.tag_question_store)
            if hashtag_lines:
                parts.extend(["", *hashtag_lines])
        except Exception as e:
            logger.debug(f"Could not describe the message's hashtags: {type(e).__name__}")

        selected = getattr(self, "_selected_date", None)
        if selected and selected != now.strftime("%Y-%m-%d"):
            parts.extend(["", f"The user is currently viewing {selected}."])

        return "\n".join(parts)

    def _extract_text(self, response) -> str:
        """Extract text content from a Claude response."""
        for block in response.content:
            if hasattr(block, "text"):
                return block.text
        return ""

    def _extract_tool_calls(self, response) -> list[dict]:
        """Extract tool calls from a Claude response."""
        calls = []
        for block in response.content:
            if hasattr(block, "type") and block.type == "tool_use":
                calls.append({
                    "name": block.name,
                    "id": block.id,
                    "input": dict(block.input),
                })
        return calls

    def _execute_tool(
        self,
        name: str,
        params: dict,
        *,
        confidence: float | None = None,
        action: str | None = None,
        _trusted_fast: bool = False,
    ) -> dict:
        # The fast lane reports its own stages; `_stage_callback` belongs to
        # whichever message is in `handle_message` on this shared instance,
        # so a `run_tool` call must not speak through it.
        if self._stage_callback is not None and not _trusted_fast:
            try:
                self._stage_callback(_TOOL_STAGES.get(name, "Working…"))
            except Exception:
                logger.warning("stage callback failed", exc_info=True)
        # The model's own tool-call JSON reaches every other caller of this
        # method unfiltered (spec §1.3: no tool argument comes from model
        # output except the clause's own words). `_fast` is Mazkir's own
        # argument, not a clause's words, so only `run_tool` — which never
        # carries model output — may let it through. Every other path drops
        # it here, on a copy, so the model's own dict (and the agent loop
        # that still holds it) is untouched.
        if not _trusted_fast and "_fast" in params:
            params = {k: v for k, v in params.items() if k != "_fast"}
        entry = self.tools.get(name, {})
        risk = entry.get("risk", "unknown")
        schema = entry.get("schema", {}) or {}
        _tool_input_str = json.dumps(_sanitize_params(params))[:2000]
        attrs: dict[str, Any] = {
            SpanAttributes.OPENINFERENCE_SPAN_KIND: "TOOL",
            SpanAttributes.TOOL_NAME: name,
            SpanAttributes.INPUT_VALUE: _tool_input_str,
            SpanAttributes.INPUT_MIME_TYPE: "application/json",
            "tool.risk": risk,
        }
        if len(json.dumps(_sanitize_params(params))) > 2000:
            attrs["truncated"] = True
        if schema.get("description"):
            attrs[SpanAttributes.TOOL_DESCRIPTION] = schema["description"]
        if schema.get("input_schema"):
            attrs[SpanAttributes.TOOL_PARAMETERS] = json.dumps(schema["input_schema"])
        with _tracer.start_as_current_span("agent.tool_call", attributes=attrs) as span:
            with with_span_status(span):
                threshold = entry.get("confidence_threshold")
                span.set_attribute("tool.confidence_threshold", float(threshold) if threshold is not None else 0.0)
                span.set_attribute("tool.confidence_score", float(confidence) if confidence is not None else 1.0)
                span.set_attribute("confirmation.required", action == "needs_confirmation")
                # The owner's hashtags left off every item go onto what a model-called
                # create tool writes (ruling R12); a `run_tool` call nested in it (fast
                # lane, location writer) adds none, since those store their own. A call
                # that fails gives back the tags it placed.
                with tag_questions.tool_call(
                        not _trusted_fast and name in OWNER_HASHTAG_TOOLS) as tag_call:
                    try:
                        result = self._execute_tool_inner(name, params, risk)
                    except BaseException:
                        tag_questions.unplace(tag_call)
                        raise
                    if not (isinstance(result, dict) and result.get("ok", True)):
                        tag_questions.unplace(tag_call)
                if isinstance(result, dict):
                    summary = _summarize_result(result)
                    _tool_output_str = json.dumps(summary)[:2000]
                    span.set_attribute(SpanAttributes.OUTPUT_VALUE, _tool_output_str)
                    if len(json.dumps(summary)) > 2000:
                        span.set_attribute("truncated", True)
                    span.set_attribute(SpanAttributes.OUTPUT_MIME_TYPE, "application/json")
            # Option B: with_span_status sets OK on clean exit; override to ERROR
            # when the handler returned an application-level error (ok=False) without
            # raising — so error traces propagate even when no exception was thrown.
            if isinstance(result, dict) and not result.get("ok", True):
                _err_code = result.get("error", {}).get("code", "UNKNOWN") if isinstance(result.get("error"), dict) else "UNKNOWN"
                span.set_status(Status(StatusCode.ERROR, _err_code))
                span.set_attribute("tool.error.code", _err_code)
            return result

    def _execute_tool_inner(self, name: str, params: dict, risk: str) -> dict:
        """Execute a registered tool and return its result.

        Delegates to :func:`src.services.tool_executor.execute_tool` which owns
        the pre-hooks → handler → post-hooks → structured-log pipeline.
        """
        from src.services.tool_executor import execute_tool
        return execute_tool(
            name=name,
            params=params,
            risk=risk,
            tools=self.tools,
            ctx={"vault": self.vault, "memory": self.memory, "calendar": self.calendar, "events": self.events},
        )

    def _sort_tags(self, tags: Any, keep: Any = ()) -> tuple[list[str], list]:
        """A tool's tags through the owner's list (tags spec §5): what to write, and the
        questions to ask once the item is written (`_ask_tags`). `keep`: the item's tags now."""
        write, asks = tag_questions.sort_tags(tags, tag_list=self.tag_list,
                                              message=tag_questions.current_message(), keep=keep)
        tag_questions.place(write, self.tag_list)
        return write, asks

    def _with_owner_hashtags(self, tags: Any) -> list:
        """`tags` (a list, a string or None), placed, and then the owner's message hashtags
        no item has yet this turn, when a create tool the model called is running (ruling
        R12); `_sort_tags` sorts them."""
        if tags is None:
            tags = []
        elif isinstance(tags, str):
            tags = [tags]
        tag_questions.place(tags, self.tag_list)
        return [*tags, *tag_questions.owner_hashtags(self.tag_list)]

    def _ask_tags(self, asks: list, item_ref: dict) -> list:
        """Ask about `asks` on `item_ref`; returns those still standing (`tag_report`)."""
        return tag_questions.ask(asks, tag_list=self.tag_list, item_ref=item_ref)

    def _tag_fold(self, tag: Any) -> str:
        """A tag compared as the list would write it: its listed name, else as given."""
        clean = str(tag or "").strip().lstrip("#").strip()
        listed = self.tag_list.normalize(clean) if self._tags_listed() and clean else None
        return (listed or clean).casefold()

    def _drop_card_only_tags(self, sent: list, event: dict) -> list:
        """`sent` less the tags `event` has only through its card (final review I2), unless
        the owner typed the tag (ruling R10): then it is the block's own, card or not."""
        from src.services.events_service import card_tags
        if self.cards is None or not event.get("card"):
            return sent
        inherited = {self._tag_fold(t) for t in card_tags(event, self.cards)}
        if not inherited:
            return sent
        return [t for t in sent if self._tag_fold(t) not in inherited or self._owner_typed(t)]

    def _owner_typed(self, tag: Any) -> bool:
        """Whether the owner's message names `tag` (as a hashtag or a whole word, any case);
        with no tag list, the same comparison on the tag as given."""
        message = tag_questions.current_message()
        clean = str(tag or "").strip().lstrip("#").strip()
        if not message or not clean:
            return False
        if self.tag_list is not None:
            return self.tag_list.owner_typed(clean, message)
        from src.services.cards.index import _alias_pattern
        return bool(_alias_pattern(clean).search(message))

    def _tags_listed(self) -> bool:
        return self.tag_list is not None and self.tag_list.active()

    def run_tool(self, name: str, params: dict, *, source: str = "fast_lane",
                 message: str | None = None) -> dict:
        """Run one registered tool the way the agent loop does (fast-lane spec §7.5).

        The same pre-hooks, handler, post-hooks, audit log and span as an agent
        call, so a write the fast lane makes is indistinguishable in the audit
        trail from one the agent makes. `source` names the caller on the span.

        This is the only entry point that lets a hidden `_fast` argument
        reach the handler — see `_execute_tool`'s `_trusted_fast` guard.

        `message` is the owner's message the call answers, for a caller outside a turn
        (the fast lane runs before `handle_message`): tags in it are the owner's
        (tags spec §10 call 1). Without it the turn's own message, if any, holds.
        """
        if message is not None:
            with tag_questions.owner_message(message):
                return self._execute_tool(name, params, confidence=1.0, action=source, _trusted_fast=True)
        return self._execute_tool(name, params, confidence=1.0, action=source, _trusted_fast=True)

    def _execute_tool_batch(self, calls: list[dict], gate_info: dict) -> list[tuple[dict, float, str | None, dict]]:
        """Execute a batch of auto_execute tool calls, using parallel dispatch when safe.

        Returns a list of (call, confidence, reasoning, result) tuples in input order.

        When every call in the batch has `safe_for_parallel = True` in the tool registry,
        calls are dispatched concurrently via :func:`parallel_executor.execute_calls_maybe_parallel`.
        Otherwise falls back to serial execution. OTel spans are emitted per-call via
        `_execute_tool`, which is called from each thread.
        """
        import concurrent.futures as _cf
        import asyncio as _asyncio
        from src.services.parallel_executor import MAX_PARALLEL_WORKERS

        if not calls:
            return []

        # The tags the batch's calls carry are placed before any runs (ruling R13), so a
        # create running first, or at once, never takes a hashtag another call carries.
        shares = tag_questions.claim_batch([(c["name"], c["input"]) for c in calls], self.tag_list)
        share_of = {id(c): share for c, share in zip(calls, shares)}

        def _run_call(call: dict) -> tuple[dict, float, str | None, dict]:
            confidence, reasoning = gate_info[call["id"]]
            result = self._execute_claimed(call["name"], call["input"], confidence, share_of.get(id(call), []))
            return (call, confidence, reasoning, result)

        if len(calls) == 1:
            return [_run_call(calls[0])]

        all_parallel_safe = all(
            self.tools.get(c["name"], {}).get("safe_for_parallel", False) for c in calls
        )

        if not all_parallel_safe:
            # Serial path
            return [_run_call(call) for call in calls]

        # Parallel path — each call runs in its own thread with its own OTel span
        logger.info(
            "parallel_executor",
            extra={
                "event_type": "parallel_executor",
                "mode": "parallel",
                "call_count": len(calls),
                "calls": [c["name"] for c in calls],
            },
        )

        # Worker threads start with an empty OTel context, which would make the
        # agent.tool_call spans roots of separate traces. Capture the caller's
        # context and attach it in each worker so spans parent correctly.
        from opentelemetry import context as _otel_context
        parent_otel_ctx = _otel_context.get_current()
        # Likewise the turn's collectors (trip receipts, tag questions): `run_in_executor`
        # does not copy context, so each worker runs in a copy of the caller's.
        import contextvars as _contextvars
        parent_vars = _contextvars.copy_context()

        def _run_one(call: dict) -> tuple[dict, float, str | None, dict]:
            return parent_vars.copy().run(_run_one_here, call)

        def _run_one_here(call: dict) -> tuple[dict, float, str | None, dict]:
            token = _otel_context.attach(parent_otel_ctx)
            try:
                return _run_call(call)
            finally:
                _otel_context.detach(token)

        async def _run_all() -> list[tuple]:
            loop = _asyncio.get_running_loop()
            with _cf.ThreadPoolExecutor(max_workers=min(len(calls), MAX_PARALLEL_WORKERS)) as pool:
                tasks = [
                    loop.run_in_executor(pool, lambda c=c: _run_one(c))
                    for c in calls
                ]
                return list(await _asyncio.gather(*tasks))

        try:
            try:
                loop = _asyncio.get_running_loop()
            except RuntimeError:
                loop = None

            if loop is not None and loop.is_running():
                # FastAPI context: nested loop — run in worker thread with its own event loop
                with _cf.ThreadPoolExecutor(max_workers=1) as ex:
                    results = ex.submit(_asyncio.run, _run_all()).result()
            else:
                results = _asyncio.run(_run_all())

            # asyncio.gather preserves task order matching input, so results[i] corresponds to calls[i]
            return results
        except Exception as e:
            logger.warning(
                "parallel_executor: parallel dispatch failed (%s), falling back to serial", e,
                extra={"event_type": "parallel_executor", "mode": "serial_fallback"},
            )
            return [_run_call(call) for call in calls]

    def _execute_claimed(self, name: str, params: dict, confidence: float | None, share: list) -> dict:
        """`_execute_tool` for a call of a batch whose carried tags were placed beforehand
        (`claim_batch`): a call that fails gives its share back."""
        try:
            result = self._execute_tool(name, params, confidence=confidence, action="auto_execute")
        except BaseException:
            tag_questions.release(share)
            raise
        if not (isinstance(result, dict) and result.get("ok", True)):
            tag_questions.release(share)
        return result

    def _describe_pending_calls(
        self, calls: list[dict], preview_texts: dict[str, str] | None = None
    ) -> str:
        """Build a human-readable description of pending tool calls.

        When a call has an entry in `preview_texts` (keyed by call ID), that
        preview text is shown instead of the raw param list — giving the user
        a friendlier "Would delete task: **X**" summary before they confirm.
        """
        lines = ["I'd like to perform the following actions:\n"]
        for call in calls:
            if preview_texts and call["id"] in preview_texts:
                lines.append(f"  - {preview_texts[call['id']]}")
            else:
                name = call["name"].replace("_", " ")
                params = {k: v for k, v in call["input"].items() if not k.startswith("_")}
                param_str = ", ".join(f"{k}={v}" for k, v in params.items())
                lines.append(f"  - {name}: {param_str}")
        lines.append("\nShould I proceed? (yes/no)")
        return "\n".join(lines)

    # ── Tool Handlers ────────────────────────────────────────────

    # ── Tasks (cards when the vault has a TaskBook, else 40-tasks/ files) ──

    @property
    def _task_book(self) -> TaskBook | None:
        """The vault's TaskBook when tasks are cards; None for the legacy task files."""
        book = getattr(self.vault, "task_book", None)
        return book if isinstance(book, TaskBook) else None

    def _task_card(self, query: str):
        """`(card, None)` for the task `query` names; else `(None, error result)`.

        `TaskBook.lookup` first: an exact name, alias or file name in any status
        (so a done task can be reopened), then a unique prefix among open tasks.
        A query that exactly names a card that is not a task, or several tasks,
        stops there. Only when nothing matched, the resolver's fuzzy match over
        active tasks ("passport" finds "Renew passport").
        """
        from src.services.resolver import resolve_item

        book = self._task_book
        try:
            return book.lookup(query), None
        except CardWriteError as e:
            if isinstance(e, NotATask) or e.code != ErrorCode.PATH_NOT_FOUND:
                return None, err(e.code, e.message)
        resolved = resolve_item("task", query, self.vault)
        if not resolved["ok"]:
            return None, resolved
        card = book.at_path(resolved["data"]["path"])
        if card is None:
            return None, err(ErrorCode.PATH_NOT_FOUND, f"No task named {query!r}.")
        return card, None

    def _tool_list_tasks(self, params: dict) -> dict:
        import datetime as dt
        from src.services.daily_tasks import parse_tasks_section

        book = self._task_book
        today_date = self._card_today() if book is not None else dt.date.today()
        today = today_date.isoformat()

        # Daily-tier
        try:
            daily = self.vault.read_daily_note(today)
            daily_tasks = parse_tasks_section(daily["content"])
        except Exception:
            daily_tasks = []

        n = 1
        daily_pending = []
        for t in daily_tasks:
            if t.state == "unchecked":
                daily_pending.append({
                    "n": n,
                    "text": t.text,
                    "scheduled_at": t.scheduled_at,
                    "duration_minutes": t.duration_minutes,
                })
                n += 1
        daily_done_today = [
            {"text": t.text} for t in daily_tasks if t.state == "checked"
        ]

        # File-tier
        file_tier = self.vault.list_active_tasks()
        by_priority: dict[int, list] = {}
        overdue: list = []
        for t in file_tier:
            meta = t["metadata"]
            try:
                prio = int(meta.get("priority", 3))
            except (TypeError, ValueError):
                prio = 3
            entry = {
                "path": t["path"],
                "name": meta.get("name", ""),
                "priority": prio,
                "due_date": meta.get("due_date"),
                "status": meta.get("status"),
            }
            if book is None:
                entry["scheduled_at"] = meta.get("scheduled_at")
            elif meta.get("repeat"):
                entry["repeat"] = meta["repeat"]
            by_priority.setdefault(prio, []).append(entry)
            if (
                meta.get("due_date")
                and str(meta["due_date"]) < today
                and meta.get("status") == "active"
            ):
                overdue.append({
                    "path": t["path"],
                    "name": meta.get("name", ""),
                    "due_date": str(meta["due_date"]),
                    "priority": prio,
                })

        # Assign sequential numbers to file-tier tasks (high → medium → low, matching UI order)
        for prio in sorted(by_priority.keys(), reverse=True):
            for entry in by_priority[prio]:
                entry["n"] = n
                n += 1

        data = {
            "daily_pending": daily_pending,
            "daily_done_today": daily_done_today,
            "file_tier_by_priority": by_priority,
            "overdue": overdue,
        }
        if book is not None:
            board = book.board(today=today_date)
            data["coming_up"] = board["coming_up"]
            data["needs_decision"] = board["needs_decision"]
        return ok(data, items=[])

    def _tool_list_habits(self, params: dict) -> dict:
        import datetime as dt
        from src.services.habit_completion import completions_today, daily_target_of

        today = dt.date.today()
        habits = self.vault.list_active_habits()
        return ok(
            {
                "habits": [
                    {
                        "name": h["metadata"].get("name", ""),
                        "path": h["path"],
                        "streak": h["metadata"].get("streak", 0),
                        "frequency": h["metadata"].get("frequency", "daily"),
                        "completions_today": completions_today(h, today),
                        "daily_target": daily_target_of(h["metadata"]),
                    }
                    for h in habits
                ]
            },
            items=[h["path"] for h in habits],
        )

    def _tool_list_goals(self, params: dict) -> dict:
        goals = self.vault.list_active_goals()
        return ok(
            {
                "goals": [
                    {"name": g["metadata"].get("name", ""), "path": g["path"],
                     "progress": g["metadata"].get("progress", 0),
                     "priority": g["metadata"].get("priority")}
                    for g in goals
                ],
            },
            items=[g["path"] for g in goals],
        )

    def _tool_get_daily(self, params: dict) -> dict:
        try:
            from src.services.map_links import hide_map_queries
            daily = self.vault.read_daily_note()
            # A map link's coordinates are for the user's tap, never the model (repair spec §2).
            return ok(
                {"daily": daily["metadata"], "content": hide_map_queries(daily["content"])},
                items=[daily["path"]],
            )
        except Exception:
            return err(ErrorCode.PATH_NOT_FOUND, "No daily note found for today.")

    def _tool_get_tokens(self, params: dict) -> dict:
        try:
            ledger = self.vault.read_token_ledger()
            return ok({
                "total": ledger["metadata"].get("total_tokens", 0),
                "today": ledger["metadata"].get("tokens_today", 0),
                "all_time": ledger["metadata"].get("all_time_tokens", 0),
            })
        except Exception:
            return err(ErrorCode.PATH_NOT_FOUND, "Token ledger not found.")

    def _tool_search_knowledge(self, params: dict) -> dict:
        results = self.memory.search_knowledge(
            query=params["query"],
            limit=params.get("limit", 5),
        )
        return ok({"results": results})

    def _tool_read_knowledge(self, params: dict) -> dict:
        path = params.get("path")
        name = params.get("name")
        if not path and not name:
            return err(
                ErrorCode.SCHEMA_INVALID,
                "read_knowledge requires 'path' or 'name'.",
            )

        if not path:
            slug = name.lower().strip().replace(" ", "-")
            target = name.lower().strip()
            candidates: list[str] = []
            for subdir in ("60-knowledge/notes", "60-knowledge/insights"):
                for file_path in self.vault.list_files(subdir):
                    rel = str(file_path)
                    stem = file_path.stem.lower() if hasattr(file_path, "stem") else rel.lower()
                    try:
                        data = self.vault.read_file(rel)
                    except FileNotFoundError:
                        continue
                    note_name = data["metadata"].get("name", "").lower()
                    if slug == stem or target == note_name:
                        candidates.append(rel)
            candidates = sorted(set(candidates))
            if not candidates:
                return err(
                    ErrorCode.PATH_NOT_FOUND,
                    f"No knowledge note matching {name!r}.",
                )
            if len(candidates) > 1:
                return err(
                    ErrorCode.AMBIGUOUS_MATCH,
                    f"Multiple knowledge notes match {name!r}.",
                    details={"candidates": candidates},
                )
            path = candidates[0]

        try:
            data = self.vault.read_file(path)
        except FileNotFoundError:
            return err(ErrorCode.PATH_NOT_FOUND, f"Knowledge note not found: {path}")

        meta = data["metadata"]
        return ok(
            {
                "path": data["path"],
                "name": meta.get("name", ""),
                "tags": meta.get("tags", []),
                "content": data["content"],
                "links": meta.get("links", []),
                "source": meta.get("source", ""),
            },
            items=[data["path"]],
        )

    def _tool_get_related(self, params: dict) -> dict:
        results = self.memory.get_related(
            topic=params["topic"],
            depth=params.get("depth", 2),
        )
        return ok({"related": results})

    def _tool_create_task(self, params: dict) -> dict:
        planning = [f for f in ("scheduled_at", "duration_minutes", "due_soft") if params.get(f) is not None]
        if planning:
            return err(
                ErrorCode.SCHEMA_INVALID,
                f"{', '.join(planning)} is not a task field: a planned time is a block, made with "
                "create_event with `card` set to the task. `due` is only a deadline.",
            )
        due = params.get("due") or params.get("due_date") or None
        book = self._task_book
        if book is not None:
            # The category is a tag under the tag list's rules (tags spec §10 call 3): an
            # owner's is kept and asked about, Mazkir's must be listed or is proposed, and
            # none is invented. With no list, as given. The owner's message hashtags no item
            # has yet follow it when the model called this (ruling R12).
            category = params.get("category")
            if self._tags_listed():
                category_tags, tag_asks = self._sort_tags(self._with_owner_hashtags([category] if category else []))
            else:
                category_tags, tag_asks = self._sort_tags(self._with_owner_hashtags([category or "personal"]))
            try:
                card = book.create(
                    params["name"],
                    priority=params.get("priority", 3),
                    due=due,
                    tags=category_tags,
                    belongs_to=params.get("belongs_to") or None,
                    repeat=params.get("repeat") or None,
                    heads_up=params.get("heads_up") or None,
                    body=(params.get("description") or "").strip(),
                    today=self._card_today(),
                )
            except CardWriteError as e:
                return err(e.code, e.message)
            tag_asks = self._ask_tags(tag_asks, {"kind": "file", "path": card.path})
            data = {"created": card.name, "path": card.path, "priority": priority_of(card),
                    "due": due_of(card).isoformat() if due_of(card) else None,
                    **tag_questions.tag_report(card.tags, tag_asks)}
            if card.meta.get("repeat"):
                data["repeat"] = card.meta["repeat"]
            return ok(data, items=[card.path])

        card_only = [f for f in ("repeat", "heads_up", "belongs_to") if params.get(f)]
        if card_only:
            return err(ErrorCode.SCHEMA_INVALID, f"{', '.join(card_only)} needs tasks held as cards.")
        result = self.vault.create_task(
            name=params["name"],
            priority=params.get("priority", 3),
            due_date=due,
            category=params.get("category", "personal"),
            description=params.get("description"),
        )
        return ok(
            {
                "created": result["metadata"]["name"],
                "path": result["path"],
                "priority": result["metadata"].get("priority"),
                "due_date": result["metadata"].get("due_date"),
                **tag_questions.tag_report(result["metadata"].get("tags") or [], []),
            },
            items=[result["path"]],
        )

    def _tool_create_habit(self, params: dict) -> dict:
        # The category is a tag under the tag list's rules, as for create_task; with no
        # list, VaultService keeps it as given. Creation never waits on a question.
        category = params.get("category")
        category_tags, tag_asks = None, []
        if self._tags_listed():
            category_tags, tag_asks = self._sort_tags(self._with_owner_hashtags([category] if category else []))
        else:
            with_owner = self._with_owner_hashtags([category or "personal"])
            if len(with_owner) > 1:   # the owner's hashtags; else VaultService keeps the category
                category_tags, tag_asks = self._sort_tags(with_owner)
        try:
            result = self.vault.create_habit(
                name=params["name"],
                frequency=params.get("frequency", "daily"),
                category=category or "personal",
                scheduled_at=params.get("scheduled_at"),
                duration_minutes=params.get("duration_minutes"),
                tags=category_tags,
            )
        except CardWriteError as e:   # a habit card: a taken name, an invalid field
            return err(e.code, e.message)
        tag_asks = self._ask_tags(tag_asks, {"kind": "file", "path": result["path"]})
        return ok(
            {
                "created": result["metadata"]["name"],
                "path": result["path"],
                "frequency": result["metadata"].get("frequency"),
                **tag_questions.tag_report(result["metadata"].get("tags") or [], tag_asks),
            },
            items=[result["path"]],
        )

    def _tool_create_goal(self, params: dict) -> dict:
        extra, tag_asks = self._sort_tags(self._with_owner_hashtags([]))
        result = self.vault.create_goal(
            name=params["name"],
            priority=params.get("priority", "medium"),
            target_date=params.get("target_date"),
            start_date=params.get("start_date"),
            tags=extra or None,
        )
        tag_asks = self._ask_tags(tag_asks, {"kind": "file", "path": result["path"]})
        return ok(
            {
                "created": result["metadata"]["name"],
                "path": result["path"],
                **tag_questions.tag_report(result["metadata"].get("tags") or [], tag_asks),
            },
            items=[result["path"]],
        )

    def _tool_update_task(self, params: dict) -> dict:
        book = self._task_book
        if book is None:
            return self._update_task_file(params)
        card, error = self._task_card(params["name"])
        if error is not None:
            return error
        changes = {
            k: params[k]
            for k in ("priority", "status", "category", "due", "repeat", "heads_up", "belongs_to")
            if k in params
        }
        if "due_date" in params and "due" not in params:
            changes["due"] = params["due_date"]  # the old name, written as `due`
        # The category is a tag under the tag list's rules, as in create_task (call 3).
        tag_asks: list = []
        if changes.get("category") and self._tags_listed():
            written, tag_asks = self._sort_tags([changes["category"]], keep=card.tags)
            if written:
                changes["category"] = written[0]
            else:
                changes.pop("category")   # Mazkir's unlisted category: proposed, not written
        try:
            result = book.update(card.name, changes, note=params.get("append_note"), today=self._card_today())
        except CardWriteError as e:
            return err(e.code, e.message)
        tag_asks = self._ask_tags(tag_asks, {"kind": "file", "path": result["path"]})
        if "category" in params:
            updated = book.find(result.get("name") or card.name)
            result = {**result, **tag_questions.tag_report(
                updated.tags if updated is not None else card.tags, tag_asks)}
        event_id = card.meta.get("google_event_id")
        if event_id and card.status in ("retired", "done") and changes.get("status") == "active":
            # archive_task cancelled it: the sync_to_calendar hook puts it back before syncing.
            result["reopened_event_id"] = event_id
        return ok(result, items=[result["path"]])

    def _update_task_file(self, params: dict) -> dict:
        """update_task on a legacy 40-tasks/ file (no TaskBook attached)."""
        from src.services.resolver import resolve_item

        if "due" in params and "due_date" not in params:
            params = {**params, "due_date": params["due"]}
        resolved = resolve_item("task", params["name"], self.vault)
        if not resolved["ok"]:
            return resolved

        path = resolved["data"]["path"]
        current = self.vault.read_file(path)
        meta = dict(current["metadata"])
        body = current["content"]

        history_lines: list[str] = []

        field_map = [
            ("priority", "Priority"),
            ("status", "Status"),
            ("category", "Category"),
            ("scheduled_at", "Scheduled"),
            ("duration_minutes", "Duration (min)"),
            ("due_date", "Due"),
            ("due_soft", "Soft due"),
        ]
        for key, label in field_map:
            if key in params and params[key] != meta.get(key):
                if key == "priority":
                    history_lines.append(
                        f"{label} changed: {_fmt_priority(meta.get(key))} → {_fmt_priority(params[key])}"
                    )
                else:
                    history_lines.append(f"{label} changed: {meta.get(key)} → {params[key]}")
                meta[key] = params[key]

        if "append_note" in params and params["append_note"]:
            body = body.rstrip() + "\n\n" + params["append_note"].strip() + "\n"
            history_lines.append(f"Note appended: {params['append_note'][:60]}")

        from datetime import datetime
        today = datetime.now(self.vault.tz).strftime("%Y-%m-%d")
        if history_lines:
            meta["updated"] = today
            for line in history_lines:
                body = self.vault.append_history_line(body, line)

        self.vault.write_file(path, meta, body)

        data = {"path": path, "name": meta.get("name", ""), "changes": history_lines}
        if "category" in params:
            data.update(tag_questions.tag_report(meta.get("tags") or [], []))
        return ok(data, items=[path])

    def _tool_update_habit(self, params: dict) -> dict:
        from src.services.resolver import resolve_item

        resolved = resolve_item("habit", params["name"], self.vault)
        if not resolved["ok"]:
            return resolved

        path = resolved["data"]["path"]
        current = self.vault.read_file(path)
        meta = dict(current["metadata"])
        body = current["content"]

        history_lines: list[str] = []
        field_map = [
            ("frequency", "Frequency"),
            ("scheduled_at", "Scheduled at"),
            ("duration_minutes", "Duration (min)"),
            ("tokens_per_completion", "Tokens per completion"),
        ]
        for key, label in field_map:
            if key in params and params[key] != meta.get(key):
                history_lines.append(f"{label} changed: {meta.get(key)} → {params[key]}")
                meta[key] = params[key]

        if "append_note" in params and params["append_note"]:
            body = body.rstrip() + "\n\n" + params["append_note"].strip() + "\n"
            history_lines.append(f"Note appended: {params['append_note'][:60]}")

        from datetime import datetime
        today = datetime.now(self.vault.tz).strftime("%Y-%m-%d")
        if history_lines:
            meta["updated"] = today
            for line in history_lines:
                body = self.vault.append_history_line(body, line)

        self.vault.write_file(path, meta, body)
        return ok(
            {"path": path, "name": meta.get("name", ""), "changes": history_lines},
            items=[path],
        )

    def _tool_update_goal(self, params: dict) -> dict:
        from src.services.resolver import resolve_item

        resolved = resolve_item("goal", params["name"], self.vault)
        if not resolved["ok"]:
            return resolved

        path = resolved["data"]["path"]
        current = self.vault.read_file(path)
        meta = dict(current["metadata"])
        body = current["content"]

        history_lines: list[str] = []
        field_map = [
            ("status", "Status"),
            ("progress", "Progress"),
            ("priority", "Priority"),
            ("start_date", "Start date"),
            ("target_date", "Target date"),
        ]
        for key, label in field_map:
            if key in params and params[key] != meta.get(key):
                history_lines.append(f"{label} changed: {meta.get(key)} → {params[key]}")
                meta[key] = params[key]

        if "append_note" in params and params["append_note"]:
            body = body.rstrip() + "\n\n" + params["append_note"].strip() + "\n"
            history_lines.append(f"Note appended: {params['append_note'][:60]}")

        from datetime import datetime
        today = datetime.now(self.vault.tz).strftime("%Y-%m-%d")
        if history_lines:
            meta["updated"] = today
            for line in history_lines:
                body = self.vault.append_history_line(body, line)

        self.vault.write_file(path, meta, body)
        return ok(
            {"path": path, "name": meta.get("name", ""), "changes": history_lines},
            items=[path],
        )

    def _tool_save_knowledge(self, params: dict) -> dict:
        tags, tag_asks = self._sort_tags(self._with_owner_hashtags(params.get("tags", [])))
        result = self.memory.save_knowledge(
            name=params["name"],
            content=params["content"],
            tags=tags,
            links=params.get("links", []),
            source="conversation",
        )
        tag_asks = self._ask_tags(tag_asks, {"kind": "file", "path": result["path"]})
        written = (result.get("metadata") or {}).get("tags", tags)
        return ok({"saved": result["path"], **tag_questions.tag_report(written, tag_asks)},
                  items=[result["path"]])

    def _tool_attach_to_daily(self, params: dict) -> dict:
        import datetime as dt
        vault_path = params["vault_path"]
        caption = params["caption"]
        wikilinks = params.get("wikilinks", [])
        location = params.get("location")
        section = params.get("section", "Notes")
        date = params.get("date")

        now = dt.datetime.now()
        time_str = now.strftime("%H:%M")

        # Build markdown content block
        from pathlib import Path
        filename = Path(vault_path).name
        lines = []
        lines.append(f"![[{filename}]]")
        meta_parts = [f"*{time_str} — {caption}*"]
        if wikilinks:
            meta_parts.append(" | ".join(f"[[{link}]]" for link in wikilinks))
        lines.append(" | ".join(meta_parts))
        # A map link only when the agent asks for one, with `location` or `anchor`, as
        # before the repair. Its position comes from the server, never from the model
        # (repair spec §8): the photo's own EXIF, else the anchor named. No position, no link.
        position = None
        if location or params.get("anchor"):
            position = self._photo_position(vault_path) or self._anchor_position(params.get("anchor"))
        if position is not None:
            lat, lng = position
            label = (location or {}).get("name") or "Map"
            map_url = f"https://www.google.com/maps?q={lat},{lng}"
            lines.append(f"\U0001f4cd [{label}]({map_url})")

        content = "\n".join(lines)

        result = self.vault.append_to_daily_section(section=section, content=content, date=date)
        daily_path = result.get("path", self.vault.get_daily_note_path())

        return ok(
            {
                "path": daily_path,
                "section": section,
                "attachment": vault_path,
                "map_link": position is not None,
            },
            items=[daily_path],
        )

    def _photo_position(self, vault_path: str) -> tuple[float, float] | None:
        """Where a saved photo was taken, from its sidecar `metadata.json` (durable, local)."""
        name = Path(vault_path).name
        candidates = []
        # The path is the model's words: read a sidecar only from inside the media folder.
        direct = ((self.media_path.parent.parent / vault_path).parent / "metadata.json").resolve()
        if direct.is_relative_to(self.media_path.resolve()):
            candidates.append(direct)
        if self.media_path.exists():
            candidates += sorted(self.media_path.glob("*/metadata.json"), reverse=True)
        for meta in candidates:
            try:
                entries = json.loads(meta.read_text()) if meta.is_file() else []
            except (OSError, ValueError):
                continue
            for entry in reversed(entries if isinstance(entries, list) else []):
                if entry.get("path") == vault_path or entry.get("filename") == name:
                    loc = entry.get("exif_location") or {}
                    if loc.get("lat") is not None and loc.get("lng") is not None:
                        return float(loc["lat"]), float(loc["lng"])
                    return None
        return None

    def _anchor_position(self, anchor: str | None) -> tuple[float, float] | None:
        """A `photo:<file>` / `location:<message_id>` anchor of this chat, resolved server-side."""
        if not anchor:
            return None
        try:
            found = self._handles().resolve(self._current_chat_id or 0, anchor)
        except Exception:
            return None
        if not found or found.get("kind") != "anchor":
            return None
        return float(found["lat"]), float(found["lng"])

    def _tool_delete_task(self, params: dict) -> dict:
        from src.services.resolver import resolve_item

        book = self._task_book
        if book is not None:
            card, error = self._task_card(params["task_name"])
            if error is not None:
                return error
            event_id = card.meta.get("google_event_id")
            try:
                path = book.delete(card.name)
            except CardWriteError as e:
                return err(e.code, e.message)
            return ok(_with_cancel({"deleted": card.name}, event_id), items=[path])

        resolved = resolve_item("task", params["task_name"], self.vault)
        if not resolved["ok"]:
            return resolved

        path = resolved["data"]["path"]
        task = self.vault.read_file(path)
        self.vault.delete_file(path)
        return ok(
            _with_cancel({"deleted": task["metadata"].get("name", "")}, task["metadata"].get("google_event_id")),
            items=[path],
        )

    def _tool_archive_task(self, params: dict) -> dict:
        from src.services.resolver import resolve_item

        book = self._task_book
        if book is not None:
            card, error = self._task_card(params["task_name"])
            if error is not None:
                return error
            if card.status == "retired":
                return err(ErrorCode.ALREADY_DONE, f"Task {card.name!r} is already dropped.",
                           details={"path": card.path})
            try:
                book.decide(card.name, "drop", today=self._card_today())
            except CardWriteError as e:
                return err(e.code, e.message)
            return ok(
                _with_cancel({"task": card.name, "status": "retired", "path": card.path},
                             card.meta.get("google_event_id")),
                items=[card.path],
            )

        resolved = resolve_item("task", params["task_name"], self.vault)
        if not resolved["ok"]:
            return resolved

        path = resolved["data"]["path"]
        event_id = self.vault.read_file(path)["metadata"].get("google_event_id")
        result = self.vault.archive_task(path)
        return ok(
            _with_cancel(
                {
                    "task": result["task_name"],
                    "archived_to": result["archive_path"],
                },
                event_id,
            ),
            items=[result["archive_path"]],
        )

    def _tool_delete_habit(self, params: dict) -> dict:
        from src.services.resolver import resolve_item

        resolved = resolve_item("habit", params["habit_name"], self.vault)
        if not resolved["ok"]:
            return resolved

        path = resolved["data"]["path"]
        habit = self.vault.read_file(path)
        self.vault.delete_file(path)
        return ok(
            _with_cancel({"deleted": habit["metadata"].get("name", "")}, habit["metadata"].get("google_event_id")),
            items=[path],
        )

    def _tool_archive_goal(self, params: dict) -> dict:
        from src.services.resolver import resolve_item

        resolved = resolve_item("goal", params["goal_name"], self.vault)
        if not resolved["ok"]:
            return resolved

        path = resolved["data"]["path"]
        goal = self.vault.read_file(path)
        if goal["metadata"].get("status") == "archived":
            return err(
                ErrorCode.ALREADY_DONE,
                f"Goal '{goal['metadata'].get('name', '')}' is already archived",
                details={"path": path},
            )
        self.vault.update_file(path, {"status": "archived"})
        return ok({"archived": goal["metadata"].get("name", "")}, items=[path])

    def _parse_date(self, date_str: str | None):
        """Parse YYYY-MM-DD string to datetime or None for today."""
        if not date_str:
            return None
        import datetime as dt
        return dt.datetime.fromisoformat(date_str)

    def _tool_read_daily_section(self, params: dict) -> dict:
        date = self._parse_date(params.get("date"))
        content = self.vault.read_daily_section(params["section"], date)
        from src.services.map_links import hide_map_queries
        # A map link's coordinates are for the user's tap, never the model (repair spec §2).
        return ok({"section": params["section"], "content": hide_map_queries(content)})

    def _tool_edit_daily_section(self, params: dict) -> dict:
        from src.services.map_links import restore_map_queries
        date = self._parse_date(params.get("date"))
        # The model saw each map link as `q=(hidden)` (read_daily_section): the real
        # queries come back from the section on disk, in order. A different count means
        # links were added or dropped, and no position can be guessed for them.
        current = self.vault.read_daily_section(params["section"], date)
        content = restore_map_queries(params["content"], current)
        if content is None:
            return err(ErrorCode.STATE_CONFLICT,
                       "keep map links as they are: copy each map link, with its q=(hidden), unchanged")
        result = self.vault.replace_daily_section(
            section=params["section"],
            new_content=content,
            date=date,
        )
        return ok(
            {"path": result["path"], "section": result["section"]},
            items=[result["path"]],
        )

    # ── Memory cards ─────────────────────────────────────────────

    def _card_today(self):
        import datetime as _dt
        return _dt.datetime.now(self.vault.tz).date()

    def _card_store_or_error(self) -> dict | None:
        if self.card_store is None:
            return err(ErrorCode.EXTERNAL_FAILURE, "The card store is not available.")
        return None

    def _tool_find_by_tag(self, params: dict) -> dict:
        from src.services.tag_search import find_by_tag
        return find_by_tag(params, tag_list=self.tag_list, vault=self.vault, events=self.events,
                           cards=self.cards, today=self._card_today())

    def _tool_read_card(self, params: dict) -> dict:
        from src.services.tool_handlers.cards import read_card
        return read_card(self.cards, self.events, self.vault, params, self._card_today())

    def _tool_create_card(self, params: dict) -> dict:
        from src.services.tool_handlers.cards import create_card
        fields = params.get("fields") or {}
        if isinstance(fields, dict) and (fields.get("tags") is None or isinstance(fields["tags"], list)):
            sent = fields.get("tags") or []
            with_owner = self._with_owner_hashtags(sent)
            if len(with_owner) > len(sent):
                params = {**params, "fields": {**fields, "tags": with_owner}}
        return self._card_store_or_error() or create_card(
            self.card_store, params, self._card_today(), places_path=self.places_path,
            tag_list=self.tag_list, message=tag_questions.current_message())

    def _calendar_card(self, name: Any):
        """The habit or task card `name` names, when it has a Google event; else None."""
        card = self.cards.get(str(name or "")) if self.cards is not None else None
        if card is None or card.category != "activity" or not card.meta.get("google_event_id"):
            return None
        return card if {"habit", "task"} & set(card.tags) else None

    def _tool_update_card(self, params: dict) -> dict:
        from src.services.tool_handlers.cards import update_card
        before = self._calendar_card(params.get("name"))
        current = self.cards.get(params.get("name") or "") if self.cards is not None else None
        result = self._card_store_or_error() or update_card(
            self.card_store, params, self._card_today(),
            tag_list=self.tag_list, message=tag_questions.current_message(),
            current_tags=current.tags if current is not None else ())
        status = (params.get("fields") or {}).get("status")
        if result.get("ok") and before is not None and status and status != before.status:
            # Retiring a habit or task by hand stops its Google entry, as delete_habit and
            # archive_task do; bringing it back restores it (the sync_to_calendar hook acts).
            event_id = before.meta["google_event_id"]
            if status == "retired":
                result["data"]["cancel_event_id"] = event_id
            elif status == "active" and before.status == "retired":
                result["data"]["reopened_event_id"] = event_id
        return result

    def _tool_delete_card(self, params: dict) -> dict:
        from src.services.tool_handlers.cards import delete_card
        before = self._calendar_card(params.get("name"))
        result = self._card_store_or_error() or delete_card(self.card_store, params)
        if result.get("ok") and before is not None:
            result["data"]["cancel_event_id"] = before.meta["google_event_id"]
        return result

    def _tool_daily_add_task(self, params: dict) -> dict:
        from src.services.tool_handlers.daily import daily_add_task
        return daily_add_task(self.vault, params)

    def _tool_daily_set_task_state(self, params: dict) -> dict:
        from src.services.tool_handlers.daily import daily_set_task_state
        return daily_set_task_state(self.vault, params)

    def _tool_daily_check_todo(self, params: dict) -> dict:
        from src.services.tool_handlers.daily import daily_check_todo
        return daily_check_todo(self.vault, params)

    def _tool_daily_rollover(self, params: dict) -> dict:
        from src.services.tool_handlers.daily import daily_rollover
        return daily_rollover(self.vault, params)

    def _tool_promote_daily_task(self, params: dict) -> dict:
        from src.services.tool_handlers.daily import promote_daily_task
        return promote_daily_task(self.vault, params)

    def _reconciled_events(self, date: str) -> tuple[list[dict], bool]:
        """The day as `/day` renders it, plus whether it is degraded.

        Merges from every source and reconciles against the persisted
        store — but does not persist. Reading a day must not rewrite it;
        that is Ship 2's rule and it applies to the agent looking at a day
        exactly as it applies to the user browsing one.

        On a source failure this falls back to the persisted store rather
        than to an empty list. An empty list would read to the agent as
        "that block does not exist", which is the shape of the 2026-08-20
        denial bug — a temporary outage must not become a confident denial.
        Every event carries a `date` key, which `resolve_block` needs.
        """
        import datetime as dt

        if not self.events:
            return [], True

        degraded = False
        try:
            from src.services.async_bridge import maybe_await
            import src.services.day_assembly as day_assembly
            fresh, available = maybe_await(
                day_assembly.merge_from_sources(dt.date.fromisoformat(date))
            )
        except Exception as e:
            # Only source failures degrade. `reconcile` below is pure local
            # logic (see its docstring) — a bug there must surface as an
            # error, not be laundered into "the calendar was unavailable".
            logger.warning(f"Falling back to the persisted store for {date}: {e}")
            events = self.events.get_events(date)
            degraded = True
        else:
            events = self.events.reconcile(date, fresh, available)

        for event in events:
            event["date"] = date
        return events, degraded

    def _tool_list_events(self, params: dict) -> dict:
        import datetime as dt
        from src.services.approval import still_running
        from src.services.events_service import card_tags, is_complete, own_tags

        date = params.get("date", dt.date.today().isoformat())
        if not self.events:
            return err(ErrorCode.EXTERNAL_FAILURE, "Events service not available")

        events, degraded = self._reconciled_events(date)
        summary = []
        for e in events:
            summary.append({
                "id": e["id"],
                "date": date,
                "name": e["name"],
                "type": e.get("type", "unknown"),
                "start_time": e.get("start_time"),
                "end_time": e.get("end_time"),
                "location": e.get("location"),
                "tags": own_tags(e),
                "card_tags": card_tags(e, self.cards),
                "complete": is_complete(e),
                "logical_id": e.get("logical_id"),
                "photo_count": len(e.get("photos", [])),
                "source": e.get("source"),
            })
            if e.get("trip"):
                # A trip block: set_trip_purpose names it, by this id.
                summary[-1]["trip"] = e["trip"]
            if still_running(e):
                summary[-1]["ongoing"] = True

        # A block opened yesterday and still going on is part of today, as
        # `/day` draws it (`_with_ongoing`) — but its row lives in yesterday's
        # file, so a list of today alone never showed it. "01:50 end of Mazkir
        # #dev session", said at 01:52, found nothing open, and became a
        # second block with only an end (2026-12-19). Listed under its own
        # date, which is where update_event will find it.
        try:
            previous = (dt.date.fromisoformat(date) - dt.timedelta(days=1)).isoformat()
            for e in self.events.get_events(previous):
                if still_running(e):
                    summary.append({
                        "id": e["id"],
                        "date": previous,
                        "name": e["name"],
                        "type": e.get("type", "unknown"),
                        "start_time": e.get("start_time"),
                        "end_time": None,
                        "location": e.get("location"),
                        "tags": own_tags(e),
                        "card_tags": card_tags(e, self.cards),
                        "complete": False,
                        "ongoing": True,
                        "logical_id": e.get("logical_id"),
                        "photo_count": len(e.get("photos", [])),
                        "source": e.get("source"),
                    })
        except Exception:
            logger.warning("list_events: reading the day before %s failed", date, exc_info=True)

        result = {"events": summary, "date": date}
        if degraded:
            result["degraded"] = True
        return ok(result)

    def _tool_attach_photo_to_event(self, params: dict) -> dict:
        if not self.events:
            return err(ErrorCode.EXTERNAL_FAILURE, "Events service not available")
        # date is an optional hint — attach_photo locates the event by ID across
        # all date files when it's omitted or doesn't match.
        date = params.get("date")
        result = self.events.attach_photo(
            date=date,
            event_id=params["event_id"],
            photo_path=params["photo_path"],
            caption=params.get("caption"),
            wikilinks=params.get("wikilinks"),
        )
        if "error" in result:
            return err(ErrorCode.PATH_NOT_FOUND, result["error"], details={"event_id": params["event_id"]})
        resolved_date = result.get("date")
        items = [str(self.events._file_path(resolved_date))] if resolved_date else []
        return ok(result, items=items)

    def _resolve_reference(self, params: dict) -> dict:
        """Turn `event_id` or `block_reference` into a concrete event id.

        A `block_reference` is resolved against the reconciled view of the
        day being viewed and today — an inferred block has no persisted row
        yet, so the day is materialised (`refresh_events`) before the write
        proceeds. Persisting here is correct: an explicit edit is write
        intent, unlike navigation, which Ship 2 deliberately made read-only.
        """
        import datetime as dt
        from src.services.block_resolver import resolve_block

        event_id = params.get("event_id")
        if event_id:
            date = self.events.resolve_event_date(event_id, params.get("date"))
            if date is None:
                return err(
                    ErrorCode.PATH_NOT_FOUND,
                    f"Event {event_id} not found",
                    details={"event_id": event_id},
                )
            return ok({"event_id": event_id, "date": date})

        reference = params.get("block_reference")
        if not reference:
            return err(
                ErrorCode.SCHEMA_INVALID,
                "Supply either event_id or block_reference",
            )

        today = dt.date.today().isoformat()
        selected_date = params.get("selected_date") or getattr(self, "_selected_date", None)
        dates = [d for d in dict.fromkeys([selected_date, today]) if d]

        candidates: list[dict] = []
        for date in dates:
            events, _ = self._reconciled_events(date)
            candidates.extend(events)

        resolved = resolve_block(reference, candidates)
        if not resolved["ok"]:
            return resolved

        target_date = resolved["data"]["date"]
        # The resolved id came from a merge that was never persisted, and
        # MergerService assigns a fresh uuid on every construction — so it is
        # not the id the store will end up holding. `source_ids` is the stable
        # identity (exactly one entry per merged event) and is what reconcile
        # itself matches on, so re-find by that after materialising. An empty
        # `source_ids` means a manual event, which was already persisted and
        # whose id therefore is stable.
        matched = next(
            (c for c in candidates if c.get("id") == resolved["data"]["id"]), {}
        )
        source_ids = matched.get("source_ids") or {}

        event_id = resolved["data"]["id"]
        try:
            from src.services.async_bridge import maybe_await
            import src.services.day_assembly as day_assembly
            fresh, available = maybe_await(
                day_assembly.merge_from_sources(dt.date.fromisoformat(target_date))
            )
            persisted = self.events.refresh_events(target_date, fresh, available)
        except Exception as e:
            logger.warning(f"Could not materialise {target_date} before editing: {e}")
            persisted = self.events.get_events(target_date)

        if source_ids:
            for evt in persisted:
                if (evt.get("source_ids") or {}) == source_ids:
                    event_id = evt["id"]
                    break

        return ok({"event_id": event_id, "date": target_date})

    _TRIPS_OFF = "Location trips are off (LOCATION_AWARENESS is not on)"

    def _tool_set_trip_purpose(self, params: dict) -> dict:
        """The user's answer about a location trip: name_trip, or name_stop with a stop (spec §7.4)."""
        args: dict = {"name": params["purpose"]}
        if params.get("stop_id"):
            args["stop_id"] = params["stop_id"]
            if params.get("place"):
                args["place"] = params["place"]
            op = "name_stop"
        else:
            if params.get("place"):
                args["destination"] = params["place"]
            op = "name_trip"
        return self._tool_edit_trip({"trip_id": params["trip_id"], "op": op, **args})

    def _place_at_now(self, chat_id: int) -> str | None:
        """The place the user's open stop is at, if known; None with no trip runtime or on any failure."""
        try:
            from src.services.location import now as location_now, runtime as location_runtime

            rt = location_runtime.get_runtime()
            if rt is None:
                return None
            return (location_now.where_now(rt, chat_id).get("at_stop") or {}).get("place") or None
        except Exception as exc:
            logger.debug(f"Could not tell which place the user is at: {type(exc).__name__}")
            return None

    def _tool_get_trip(self, params: dict) -> dict:
        from src.services.location import runtime as location_runtime, view

        rt = location_runtime.get_runtime()
        if rt is None:
            return err(ErrorCode.STATE_CONFLICT, self._TRIPS_OFF)
        from src.services.location import now as location_now
        chat = self._current_chat_id or 0
        try:
            where = location_now.where_now(rt, chat)
        except Exception as exc:
            logger.debug(f"Could not describe where the user is: {type(exc).__name__}")
            where = None
        try:
            return ok(view.get_trip(rt.deps, rt.handles, chat,
                                    trip_id=params.get("trip_id"), date=params.get("date"), now=where))
        except KeyError:
            return err(ErrorCode.PATH_NOT_FOUND, "No such trip", details={"trip_id": params.get("trip_id")})
        except ValueError as exc:
            return err(ErrorCode.STATE_CONFLICT, str(exc))

    def _tool_find_place(self, params: dict) -> dict:
        from src.services.location import runtime as location_runtime, view

        rt = location_runtime.get_runtime()
        if rt is None:
            return err(ErrorCode.STATE_CONFLICT, self._TRIPS_OFF)
        try:
            return ok(view.find_place(rt.deps, rt.handles, self._current_chat_id or 0,
                                      params["query"], params.get("near")))
        except KeyError:
            return err(ErrorCode.PATH_NOT_FOUND, "search again")
        except ValueError as exc:
            return err(ErrorCode.STATE_CONFLICT, str(exc))

    def _tool_find_visit(self, params: dict) -> dict:
        from src.services.location import runtime as location_runtime, view

        rt = location_runtime.get_runtime()
        if rt is None:
            return err(ErrorCode.STATE_CONFLICT, self._TRIPS_OFF)
        try:
            return ok(view.find_visit(rt.deps, rt.handles, self._current_chat_id or 0, params["ref"],
                                      trip_id=params.get("trip_id"), date=params.get("date")))
        except KeyError:
            return err(ErrorCode.PATH_NOT_FOUND, "search again")
        except ValueError as exc:
            return err(ErrorCode.STATE_CONFLICT, str(exc))

    def _tool_edit_trip(self, params: dict) -> dict:
        """One trip edit (spec §7.4). The redrawn message goes to the turn, not to the model."""
        from src.services.location import edits, runtime as location_runtime, view

        rt = location_runtime.get_runtime()
        if rt is None:
            return err(ErrorCode.STATE_CONFLICT, self._TRIPS_OFF)
        from src.services.location.model import safe_error, safe_text

        # `_fast.card`: the trip card's own call (run_tool only). It has no chat
        # and no turn: no handles, nothing drawn, and no read-back of the trip,
        # which would be read for whichever chat a concurrent turn has set.
        card_call = bool((params.get("_fast") or {}).get("card"))
        chat_id = 0 if card_call else (self._current_chat_id or 0)
        trip_id, op = params["trip_id"], params["op"]
        args = {k: v for k, v in params.items()
                if k not in ("trip_id", "op", "_confidence", "_reasoning", "_fast") and v is not None}
        try:
            result = edits.apply_edit(trip_id, op, args, rt.deps,
                                      resolve=None if card_call else (lambda h: rt.handles.resolve(chat_id, h)),
                                      osm=(params.get("_fast") or {}).get("osm") if card_call else None)
        except KeyError as exc:
            msg = "search again" if exc.args and exc.args[0] == "search again" else "No such trip or stop"
            return err(ErrorCode.PATH_NOT_FOUND, msg, details={"trip_id": trip_id, "stop_id": args.get("stop_id")})
        except ValueError as exc:
            # The message is shown and logged: never one that quotes a position.
            return err(ErrorCode.STATE_CONFLICT, safe_text(str(exc), "That edit cannot be made"))
        except Exception as exc:
            # Caught here rather than by the executor, which logs the message and its traceback.
            logger.error("edit_trip failed: %s", safe_error(exc))
            return err(ErrorCode.EXTERNAL_FAILURE, "The edit failed")

        if card_call:
            return ok({"shown_to_user": False, **({"conflict": result["conflict"]} if result.get("conflict") else {}),
                       **({"cancelled": list(result["cancelled"])} if result.get("cancelled") else {})})

        # The edit is saved from here on: nothing below may report it as failed.
        kept = result.get("trip_id") or trip_id
        ids = [kept] + ([result["split_into"]] if result.get("split_into") else [])
        receipts = [result.get("receipt")] + ([result.get("other_receipt")] if result.get("split_into") else [])
        shown = False
        notes: list[str] = []
        for i, (tid, receipt) in enumerate(zip(ids, receipts)):
            rec = result.get("record") if i == 0 else None
            why = self._why_no_trip_receipt(rt.deps, tid, rec)
            if why is None and receipt:
                turn_receipts.add(receipt)
                shown = True
            elif why:
                notes.append(why)
        data: dict = {"shown_to_user": shown}
        try:
            trips = [t for i in ids for t in view.get_trip(rt.deps, rt.handles, chat_id, trip_id=i)["trips"][:1]]
        except Exception as exc:
            # By type only: a message could quote a position.
            logger.warning("edit_trip: saved, but the trip could not be re-read (%s)", type(exc).__name__)
            trips = None
            notes.append("saved; the trip could not be read back, call get_trip to see it")
        if trips is not None:
            if len(trips) == 1:
                data["trip"] = trips[0]
            else:
                data["trips"] = trips
        if result.get("conflict"):
            data["conflict"] = result["conflict"]
        if result.get("cancelled"):
            data["cancelled"] = list(result["cancelled"])
        if result.get("calendar_failed"):
            data["calendar_failed"] = list(result["calendar_failed"])
        if result.get("street"):
            notes.append("saved as the street, not as a place of yours")
        if notes:
            data["note"] = "; ".join(dict.fromkeys(notes))
        return ok(data)

    @staticmethod
    def _why_no_trip_receipt(deps, trip_id: str, rec: dict | None) -> str | None:
        """Why the redrawn trip is not drawn under the reply, or None when it is.

        A trip still going on sends nothing new mid-trip (spec §2 anti-goals);
        a closed trip whose arrival message is still waiting to be sent has it
        updated instead, so drawing it twice would only repeat it. A record
        that cannot be read is not drawn either: nothing is better than a guess.
        """
        try:
            if rec is None:
                rec = deps.records.get(trip_id)
            if not isinstance(rec, dict):
                return ""
            if not rec.get("closed"):
                return "the trip is still going on: nothing is shown until you are home"
            if deps.outbox.find(rec.get("id") or trip_id, "arrival") is not None:
                return "the trip's arrival message, not yet sent, shows this now"
        except Exception as exc:
            logger.warning("edit_trip: could not tell whether to draw the trip (%s)", type(exc).__name__)
            return ""
        return None

    def _tool_edit_place(self, params: dict) -> dict:
        from src.services.cards.store import CardWriteError
        from src.services.location import places_edit, runtime as location_runtime

        rt = location_runtime.get_runtime()
        if rt is None:
            return err(ErrorCode.STATE_CONFLICT, self._TRIPS_OFF)
        try:
            return ok(places_edit.edit_place(rt.deps, rt.handles, self._current_chat_id or 0,
                                             params["ref"], params["op"], params.get("value")))
        except KeyError:
            return err(ErrorCode.PATH_NOT_FOUND, "search again")
        except ValueError as exc:
            return err(ErrorCode.STATE_CONFLICT, str(exc))
        except CardWriteError as exc:   # the place card refused (a name another card holds)
            return err(exc.code, exc.message)

    def _event_card_link(self, params: dict) -> tuple[str | None, dict | None]:
        """`(link, error)` for an event tool's `card` param.

        With no card index the param is ignored. A name that resolves to no
        single card is an error, since writing it would link the block to nothing,
        and so is a place card: a block's place is its location (ruling R9).
        """
        name = params.get("card")
        if self.cards is None or not name:
            return None, None
        from src.services.cards.facts import card_ref
        link = card_ref(self.cards, name)
        named = self.cards.get(name) if link is None else None
        if named is not None and named.category == "place":
            return None, err(
                ErrorCode.SCHEMA_INVALID,
                f"{named.name!r} is a place card; a block's place is set with its location "
                "(the `location` field), not `card`, which names an activity, person or group",
            )
        if link is None:
            return None, err(
                ErrorCode.PATH_NOT_FOUND,
                f"no card named {name!r}; create it with create_card first",
            )
        return link, None

    def _rival_tag(self, name: str | None, aliases: Any = (), own_tags: Any = (),
                   among: list | None = None) -> str | None:
        """The tag a card or habit is about instead of the owner's hashtag: `music/guitar` for
        "Practice guitar" when the message says #piano. None when nothing clashes, or when the
        owner's message names that other tag too. `among` keeps to the hashtags on one item."""
        if not self._tags_listed():
            return None
        hashtags = tag_questions.message_hashtags(self.tag_list)
        if among is not None:
            sent = {self._tag_fold(t) for t in among}
            hashtags = [t for t in hashtags if self._tag_fold(t) in sent]
        rival = self.tag_list.rival(hashtags, [name, *(aliases or ())], own_tags)
        return None if rival is None or self._owner_typed(rival) else rival

    def _rival_card(self, link: str | None, sent: list) -> str | None:
        """Why a block carrying `sent` is not linked to `link`'s card, or None when it may be."""
        from src.services.cards.facts import block_card
        card = block_card(self.cards, {"card": link}) if link else None
        rival = self._rival_tag(card.name, card.aliases, card.tags, sent) if card is not None else None
        if rival is None:
            return None
        return (f"{card.name} is about {rival}, not what the owner tagged this: "
                "not linked, and its habit is not this one")

    def _tool_create_event(self, params: dict) -> dict:
        import datetime as dt
        if not self.events:
            return err(ErrorCode.EXTERNAL_FAILURE, "Events service not available")
        card_link, card_error = self._event_card_link(params)
        if card_error:
            return card_error
        date = params.get("date", dt.date.today().isoformat())

        from src.services.approval import is_open as _is_open
        from src.services.interval import (
            crosses_midnight, derive_interval, split_at_midnight,
        )

        derived = derive_interval(
            params.get("start_time"),
            params.get("end_time"),
            params.get("duration_minutes"),
            date,
        )
        if not derived["ok"]:
            return err(ErrorCode.SCHEMA_INVALID, derived["error"])

        start_time = derived["start_time"]
        end_time = derived["end_time"]

        if params.get("photo_path") and start_time and not end_time:
            # The one place a zero-length event is deliberately synthesised
            # rather than stated: a photo is a moment with a known time, not
            # an unfinished block, so a bare start_time for a photo is a
            # complete point in time, not a missing end. Without this, every
            # photo event with only a start would land in the "needs a time"
            # list a later task renders for genuinely incomplete blocks.
            end_time = start_time

        complete = bool(start_time and end_time)
        spans_midnight = complete and crosses_midnight(start_time, end_time)
        proposed = bool(params.get("proposed"))

        # The fast lane's hidden argument (spec §9.1, §7.5): the block's own
        # fields, and whether Google waits until the receipt has been shown.
        fast = params.get("_fast") or {}
        fields = dict(fast.get("fields") or {})
        if card_link:
            fields["card"] = card_link
        # The tool's own tags win over a fast-lane field, through the owner's tag list.
        tag_asks: list = []
        model_tags = params.get("tags") or []
        if isinstance(model_tags, str):
            model_tags = [model_tags]
        sent = self._with_owner_hashtags(model_tags)
        owner_added = len(sent) > len(model_tags)
        card_skipped = self._rival_card(card_link, sent)
        if card_skipped:
            card_link = None
            fields.pop("card", None)
        if "tags" in params or owner_added:
            # Its card's tags are read through the link, never copied (final review I2).
            sent = self._drop_card_only_tags(sent, {"card": card_link})
            event_tags, tag_asks = self._sort_tags(sent)
            if event_tags:
                fields["tags"] = event_tags
            else:
                fields.pop("tags", None)

        # Extract HH:MM for GCal (strip date prefix if present)
        def _extract_hhmm(iso_time: str | None) -> str | None:
            if not iso_time:
                return None
            if "T" in iso_time:
                return iso_time.split("T")[1][:5]
            return iso_time[:5]

        # Sync to Google Calendar if available.
        #
        # The outcome is reported as `calendar_sync` — the same
        # {ok, attempted, reason?, event_id?} shape the sync_to_calendar
        # post-hook stamps on task/habit writes, and the shape the agent's
        # reporting rule reads. Both branches emit it: silence on failure
        # would let the agent claim a sync the result never confirmed.
        source_ids: dict | None = None
        calendar_synced = False
        calendar_sync: dict
        if not start_time:
            # No start means there is nothing Google could be told: an event
            # known only by when it ended ("just got back from the walk") is
            # deliberately left for the user to finish.
            #
            # Having a start but no end used to land here too, as
            # reason="incomplete" — which is how "add a calendar reminder for
            # the dog pill in a month" became a row that never reached
            # Google while the agent reported success (2026-09-11 03:22).
            # A reminder is a point in time by definition, so gating the sync
            # on an end time made reminders unsyncable in principle.
            # `_build_event` has always defaulted a missing end to
            # start + default_event_duration, so this guard was refusing a
            # call that would have worked.
            calendar_sync = {"ok": False, "attempted": False, "reason": "no_start_time"}
        elif _is_open({"start_time": start_time, "end_time": end_time}):
            # Begun and not ended: "starting Mazkir #dev". The reminder above
            # also has no end, but lies ahead; this one is happening now, and
            # Google's made-up end would merge back as when it finished.
            # `update_event` syncs it once it is closed (`approval.is_open`).
            calendar_sync = {"ok": False, "attempted": False, "reason": "open"}
        elif proposed:
            # A suggestion the user has not accepted must not raise alerts on
            # their phone, and a dismissed one must not linger in Google.
            calendar_sync = {"ok": False, "attempted": False, "reason": "proposed"}
        elif fast.get("defer_calendar_sync"):
            # The fast lane syncs after its receipt is on screen
            # (`calendar_push.sync_block`), so the user never waits on Google.
            calendar_sync = {"ok": False, "attempted": False, "reason": "deferred"}
        elif spans_midnight:
            # Google stores this natively as one event, which would then hand
            # a single fresh event to two per-day fragments on the next
            # merge. Deferred rather than guessed at.
            calendar_sync = {"ok": False, "attempted": False, "reason": "crosses_midnight"}
        elif params.get("photo_path"):
            # Photo events are deliberately never pushed to the calendar.
            calendar_sync = {"ok": False, "attempted": False, "reason": "not_applicable"}
        elif not self.calendar:
            calendar_sync = {
                "ok": False,
                "attempted": False,
                "reason": "calendar_not_configured",
            }
        else:
            calendar_sync = {
                "ok": False,
                "attempted": True,
                "reason": "no_event_created",
            }
            try:
                import asyncio
                coro = self.calendar.create_event(
                    name=params["name"],
                    date=date,
                    start_time=_extract_hhmm(start_time),
                    end_time=_extract_hhmm(end_time),
                    # Forwarded so the agent's judgement reaches Google: the
                    # span it chose when there is no end time, and the alerts
                    # it chose for this kind of event. Mazkir used to impose
                    # 30 minutes and one 10-minute popup on everything.
                    duration_minutes=params.get("duration_minutes"),
                    remind_minutes_before=params.get("remind_minutes_before"),
                )
                try:
                    loop = asyncio.get_running_loop()
                    # Already in an async context — create a task
                    import concurrent.futures
                    future = concurrent.futures.Future()
                    async def _run():
                        try:
                            future.set_result(await coro)
                        except Exception as exc:
                            future.set_exception(exc)
                    loop.create_task(_run())
                    gcal_id = future.result(timeout=30)
                except RuntimeError:
                    # No running loop — use asyncio.run
                    gcal_id = asyncio.run(coro)
                if gcal_id:
                    source_ids = {"calendar_id": gcal_id}
                    calendar_synced = True
                    calendar_sync = {
                        "ok": True,
                        "attempted": True,
                        "event_id": gcal_id,
                    }
            except Exception as e:
                logger.warning(f"Failed to sync event to Google Calendar: {e}")
                calendar_sync = {"ok": False, "attempted": True, "reason": str(e)}

        from uuid import uuid4
        fragments = split_at_midnight(start_time, end_time) if spans_midnight else [(start_time, end_time)]
        # A shared id so Ship 5 can approve both halves of one night's sleep
        # at once. Written now because the link is unrecoverable later;
        # nothing in this ship branches on it.
        logical_id = uuid4().hex[:8] if len(fragments) > 1 else None

        created = []
        items = []
        rows = []
        for frag_start, frag_end in fragments:
            frag_date = (frag_start or frag_end or f"{date}T00:00:00")[:10]
            frag = self.events.create_event(
                date=frag_date,
                name=params["name"],
                start_time=frag_start,
                end_time=frag_end,
                location=params.get("location"),
                photo_path=params.get("photo_path"),
                caption=params.get("caption"),
                wikilinks=params.get("wikilinks"),
                source_ids=source_ids,
                logical_id=logical_id,
                proposed=proposed,
                fields=fields,
            )
            created.append(frag)
            items.append(frag["path"])
            rows.append({
                "event_id": frag["id"],
                "date": frag_date,
                "start_time": frag_start,
                "end_time": frag_end,
            })

        standing = tag_asks
        for row in rows:
            standing = self._ask_tags(tag_asks, {"kind": "event", "date": row["date"], "event_id": row["event_id"]})
        # A fast-lane block's own hashtags are placed too, so the agent's items in a mixed
        # turn do not take them again (ruling R12).
        tag_questions.place(fields.get("tags"), self.tag_list)

        result = dict(created[0])
        if "tags" in params or owner_added:
            result.update(tag_questions.tag_report(fields.get("tags") or [], standing))
        if card_skipped:
            result["card_skipped"] = card_skipped
        result["event_id"] = result.pop("id")
        result["complete"] = complete
        # The interval as it was actually stored, so the reply quotes the
        # day's record rather than the times the call meant to write. Without
        # these the result named no timestamp at all: on 2026-12-18 the agent
        # stored a Sleep from 12-17 04:35 to 12-18 14:06 — a wrong date on the
        # start — and replied "a solid ~9.5 hours", with nothing in front of
        # it to say otherwise. The length is the number that gives that away.
        result["start_time"] = rows[0]["start_time"]
        result["end_time"] = rows[-1]["end_time"]
        if complete:
            from src.services.interval import minutes_between
            result["duration_minutes"] = minutes_between(start_time, end_time)
        if len(created) > 1:
            # `fragments` stays a list of ids: the habit hook picks the last
            # one to tick, and the location writer turns them into refs.
            result["fragments"] = [c["id"] for c in created]
            result["logical_id"] = logical_id
            result["split_across_days"] = True
            # One entry per stored row, so the agent can say where each half
            # went: a night's sleep is 23:00–23:59 under the first date and
            # 00:00–04:35 under the second, and /day — which reads one date's
            # file — shows the second half beginning at 00:00.
            result["days"] = rows
        result["calendar_sync"] = calendar_sync
        if proposed:
            result["proposed"] = True
        if calendar_synced:
            # Legacy key, kept for the existing tests that read it. New
            # readers should use `calendar_sync`, which also reports failure.
            result["calendar_synced"] = True

        # Unified record: also log the event in the daily note's ## Schedule section.
        # Best-effort — a failure here never invalidates the events-store write.
        #
        # Incomplete blocks are deliberately skipped and must stay skipped.
        # `- HH:MM[-HH:MM] text` is the only shape `parse_schedule_section`
        # can read, so a block with no start has no line to write: the
        # renderer used to emit `- None-16:40 Dog walk`, which nothing could
        # parse and which the next rewrite of the section therefore silently
        # dropped — written wrong, then lost, with no error anywhere. An
        # unfinished block is not a schedule line yet; the edit that
        # completes it is the natural moment for one.
        # A proposal is skipped too: the note is what the user did or settled,
        # and a suggestion they later dismiss would leave a line behind.
        if not params.get("photo_path") and complete and not proposed:
            try:
                from src.services.daily_schedule import append_schedule_entry

                text = params["name"]
                loc = params.get("location") or {}
                if loc.get("name"):
                    text = f"{text} @ {loc['name']}"
                for link in params.get("wikilinks") or []:
                    text = f"{text} [[{link}]]"

                daily = self.vault.read_daily_note(date)
                new_body = append_schedule_entry(
                    daily["content"], _extract_hhmm(start_time), _extract_hhmm(end_time), text,
                )
                self.vault.write_daily_note(date, new_body)
                daily_path = f"10-daily/{date}.md"
                items.append(daily_path)
                result["daily_note"] = daily_path
            except Exception as e:
                logger.warning(f"Failed to write event to daily note: {e}")

        return ok(result, items=items)

    def _tool_update_event(self, params: dict) -> dict:
        if not self.events:
            return err(ErrorCode.EXTERNAL_FAILURE, "Events service not available")

        from src.services.events_service import USER_SETTABLE_FIELDS

        card_link, card_error = self._event_card_link(params)
        if card_error:
            return card_error

        resolved = self._resolve_reference(params)
        if not resolved["ok"]:
            return resolved
        event_id = resolved["data"]["event_id"]
        current_date = resolved["data"]["date"]

        new_date = params.get("new_date")
        date = new_date or current_date

        # A move and a duration in one call are refused, not reconciled.
        # Deriving an endpoint anchors on whichever timestamp is known, and
        # with no endpoint named that is the stored one — which still carries
        # the OLD date. Both derived values would then land in `updates`,
        # `EventsService.update_event` re-dates only the fields `updates`
        # does NOT already carry, and so nothing moves: the row stays in its
        # original file and the tool returns ok with no `moved_from`, leaving
        # the agent free to report a move that never happened.
        #
        # This is deliberately a refusal rather than a derivation. Making it
        # work means re-dating the anchor before deriving, inside the
        # trickiest function on this branch; a guard's worst failure is
        # refusing something it could have accepted, which the user fixes
        # with a second sentence. The ship already refuses ambiguous input
        # this way — three mutually inconsistent values are rejected rather
        # than resolved by guesswork. Do not "fix" this into the version that
        # writes silently to the wrong day.
        if new_date and params.get("duration_minutes") is not None:
            return err(
                ErrorCode.SCHEMA_INVALID,
                "new_date and duration_minutes cannot be combined: the duration "
                "would be measured from a time on the old date and the move would "
                "silently not happen. Move the event in one call, then set its "
                "duration in another.",
                details={"event_id": event_id, "new_date": new_date},
            )

        shift = params.get("shift_minutes")
        if shift:
            import datetime as _dt
            from src.services.events_service import is_complete
            event = next(
                (e for e in self.events.get_events(current_date) if e["id"] == event_id), {}
            )
            if not is_complete(event):
                return err(
                    ErrorCode.SCHEMA_INVALID,
                    "Cannot shift a block that is missing a start or end time",
                    details={"event_id": event_id},
                )
            delta = _dt.timedelta(minutes=shift)
            for field in ("start_time", "end_time"):
                moved = _dt.datetime.fromisoformat(event[field]) + delta
                params[field] = moved.strftime("%Y-%m-%dT%H:%M:%S")

        def _normalize_time(t: str | None) -> str | None:
            # One rule, shared with create_event: a bare clock time of any
            # shape ("4:35", "04:35", "23:00:00") is anchored to the date the
            # event lives on. This used to anchor only a five-character value,
            # so "23:00:00" was stored as a naked time with no date — and a
            # start with no date is a row no day can read back.
            if not t:
                # Preserved rather than normalized: an explicit None or "" is
                # a caller clearing the field, not a time to anchor.
                return t
            from src.services.interval import normalize_time
            return normalize_time(t, date)

        updates = {}
        if "name" in params:
            updates["name"] = params["name"]
        if "start_time" in params:
            updates["start_time"] = _normalize_time(params["start_time"])
        if "end_time" in params:
            updates["end_time"] = _normalize_time(params["end_time"])
        # A time is checked before it is stored, as create_event's are
        # (`derive_interval`). On 2026-12-20 the agent passed end_time "null"
        # to take back an end it had set, and the old five-character rule
        # anchored it into "2026-12-19Tnull:00" — stored, pinned in user_set,
        # and unreadable by everything after.
        from src.services.interval import is_readable_time
        for field in ("start_time", "end_time"):
            value = updates.get(field)
            if value and not is_readable_time(value):
                return err(
                    ErrorCode.SCHEMA_INVALID,
                    f"{field} {params[field]!r} is not a time that can be read. "
                    "Use a 24-hour HH:MM, or a full YYYY-MM-DDTHH:MM.",
                )
        if "location" in params:
            updates["location"] = params["location"]
        # What the time was is the block's `tags` (below); the free-form `activity`
        # and its older `category` spelling retired (tags spec §6).

        # A duration is the second half of a partial capture: "just got back
        # from the dog walk" writes an end and no start, and "it was 40
        # minutes" has to land somewhere. Deriving the missing endpoint here
        # rather than asking the model for it is the same reason create_event
        # takes any two of three — this is precisely the arithmetic that
        # shifted a block by its own length on 2026-08-16.
        duration = params.get("duration_minutes")
        if duration is not None:
            from src.services.interval import derive_interval
            stored_now = next(
                (e for e in self.events.get_events(current_date) if e["id"] == event_id),
                {},
            )
            said_start = updates.get("start_time")
            said_end = updates.get("end_time")
            start_known = said_start or stored_now.get("start_time")
            end_known = said_end or stored_now.get("end_time")

            if said_start and said_end:
                # Both endpoints named in this call: three values were
                # supplied, so let derive_interval reject them when they
                # disagree rather than silently picking two.
                args = (said_start, said_end, duration)
            elif said_end:
                # An endpoint named in this call anchors, ahead of a stored
                # one: "it ended at 16:40 and took 40 minutes" must move the
                # start, not recompute the end that was just stated.
                args = (None, said_end, duration)
            elif said_start:
                args = (said_start, None, duration)
            elif start_known:
                # Nothing named — the stored start anchors: "it lasted 40
                # minutes" keeps where it began and moves where it ended.
                args = (start_known, None, duration)
            elif end_known:
                args = (None, end_known, duration)
            else:
                return err(
                    ErrorCode.SCHEMA_INVALID,
                    "duration_minutes needs a start_time or an end_time to measure "
                    "from — this block has neither. Supply one of them in the same "
                    "call, or ask.",
                    details={"event_id": event_id},
                )

            try:
                derived = derive_interval(*args, date)
            except (ValueError, TypeError) as exc:
                # A stored timestamp we cannot parse is not the user's error
                # to be raised at — report it as a rejected edit.
                return err(
                    ErrorCode.SCHEMA_INVALID,
                    f"Could not compute the interval: {exc}",
                    details={"event_id": event_id},
                )
            if not derived["ok"]:
                return err(
                    ErrorCode.SCHEMA_INVALID, derived["error"],
                    details={"event_id": event_id},
                )
            updates["start_time"] = derived["start_time"]
            updates["end_time"] = derived["end_time"]

        # The fast lane's hidden argument: its own fields and a decided state.
        # Neither is a user override, so neither is pinned.
        from src.services.events_service import FAST_FIELDS
        fast = params.get("_fast") or {}
        for key, value in (fast.get("fields") or {}).items():
            if key in FAST_FIELDS:
                updates[key] = value
        if fast.get("state") in ("approved", "dismissed"):
            updates["state"] = fast["state"]
        on_block = params.get("tags") if "tags" in params else next(
            (e.get("tags") for e in self.events.get_events(current_date) if e["id"] == event_id), None)
        card_skipped = self._rival_card(card_link, [on_block] if isinstance(on_block, str) else on_block or [])
        if card_skipped:
            card_link = None
        # The tool's own `card` param wins over a fast-lane field; null unlinks.
        if self.cards is not None and "card" in params:
            if params["card"] is None:
                updates["card"] = None
            elif card_link:
                updates["card"] = card_link
        # `tags` replaces the block's own tags, through the owner's tag list.
        tag_asks: list = []
        if "tags" in params:
            stored_now = next(
                (e for e in self.events.get_events(current_date) if e["id"] == event_id), {})
            sent = params.get("tags") or []
            if isinstance(sent, str):
                sent = [sent]
            # A tag the block has only through its card stays the card's (final review I2):
            # list_events shows it apart, and storing it would copy it onto the block.
            sent = self._drop_card_only_tags(
                sent, {**stored_now, "card": updates.get("card", stored_now.get("card"))})
            updates["tags"], tag_asks = self._sort_tags(sent, keep=stored_now.get("tags") or ())

        # Every field the user names in an edit is a field they have now
        # claimed: without pinning, the next merge puts the source's value
        # back and the edit silently disappears. A derived endpoint counts —
        # the user supplied the duration that produced it, and an unpinned
        # endpoint is undone by the next merge.
        user_set_fields = [f for f in updates if f in USER_SETTABLE_FIELDS]
        # A location trip filling in what it measured is not the user speaking:
        # pinning it would make a later, better measurement unable to replace it.
        if fast.get("inferred"):
            user_set_fields = []

        result = self.events.update_event(
            date=current_date,
            event_id=event_id,
            updates=updates,
            new_date=new_date,
            user_set_fields=user_set_fields,
            revert_fields=params.get("revert_fields"),
        )
        if "error" in result:
            return err(ErrorCode.PATH_NOT_FOUND, result["error"], details={"event_id": event_id})

        stored_date = result.get("date", current_date)
        tag_asks = self._ask_tags(tag_asks, {"kind": "event", "date": stored_date, "event_id": event_id})
        if "tags" in updates:
            result.update(tag_questions.tag_report(updates["tags"], tag_asks))
        if card_skipped:
            result["card_skipped"] = card_skipped
        fragments = [] if result.get("moved_from") else self._update_fragments(
            stored_date, event_id, result.get("event") or {}, updates, user_set_fields,
            params.get("revert_fields"), defer_sync=bool(fast.get("defer_calendar_sync")))
        if fragments:
            result["fragments_updated"] = fragments

        # Push the edit upstream. The ledger holding the change is only half
        # of it: an un-propagated source value gets merged back over the
        # edit on the very next read.
        #
        # A cross-date move is out of scope for this ship: EventsService has
        # detached source_ids, so this block would read the event as "not in
        # the calendar yet" and create a duplicate at the new date — which
        # the moved_from branch below would then report as having not
        # happened. Leave the calendar alone and let that branch speak.
        if result.get("moved_from"):
            pass
        elif fast.get("defer_calendar_sync"):
            result["calendar_sync"] = {"ok": False, "attempted": False, "reason": "deferred"}
        else:
            from src.services.calendar_push import sync_block
            result["calendar_sync"] = sync_block(self.calendar, self.events, stored_date, event_id)

        items = [str(self.events._file_path(stored_date))]
        moved_from = result.get("moved_from")
        if moved_from:
            items.append(str(self.events._file_path(moved_from)))
            # A moved event keeps nothing pointing at its upstream entry, and
            # CalendarService has no move/update call — so if this came from
            # Google Calendar, that entry is still sitting on the old date and
            # will be re-merged there on the next read. Say so rather than let
            # the agent report a clean move.
            upstream = result.get("event", {}).get("moved_from_source_ids") or {}
            if upstream.get("calendar_id"):
                # attempted: True is deliberate. The prompt's reporting rule
                # reads attempted: false as "there was nothing to sync, stay
                # quiet" — but there was something here and it did not
                # happen, and the user only finds out otherwise when the old
                # day re-merges the event back.
                result["calendar_sync"] = {
                    "ok": False,
                    "attempted": True,
                    "reason": "cross_date_move_not_supported",
                    "event_id": upstream["calendar_id"],
                    "detail": (
                        f"The Google Calendar entry is still on {moved_from}; "
                        "only the Mazkir event moved."
                    ),
                }
        return ok(result, items=items)

    # What a block *is*, as opposed to when its piece of the day is: shared by
    # every fragment of a block split at midnight.
    _SHARED_FRAGMENT_FIELDS = ("name", "location", "tags")

    def _update_fragments(self, date: str, event_id: str, event: dict, updates: dict,
                          user_set_fields: list[str], revert_fields: list[str] | None,
                          defer_sync: bool) -> list[str]:
        """Carry a rename to the other halves of a block split at midnight.

        `create_event` splits a cross-midnight block into one row per day
        sharing a `logical_id`. To the user it is one block, so a name,
        tag or place edit on either half applies to all of them
        (2026-11-15: renaming the 14th's half of a night at a bar left the
        15th's half under its old name). Times stay per fragment.
        """
        import datetime as _dt

        logical_id = event.get("logical_id")
        shared = {k: v for k, v in updates.items() if k in self._SHARED_FRAGMENT_FIELDS}
        reverts = [f for f in (revert_fields or []) if f in self._SHARED_FRAGMENT_FIELDS]
        if not logical_id or not (shared or reverts):
            return []
        try:
            day = _dt.date.fromisoformat(date)
        except ValueError:
            return []
        done: list[str] = []
        for other in (day - _dt.timedelta(days=1), day + _dt.timedelta(days=1)):
            other_date = other.isoformat()
            for e in self.events.get_events(other_date):
                if e.get("logical_id") != logical_id or e.get("id") == event_id:
                    continue
                res = self.events.update_event(
                    date=other_date, event_id=e["id"], updates=shared,
                    user_set_fields=[f for f in user_set_fields if f in shared],
                    revert_fields=reverts or None,
                )
                if "error" in res:
                    continue
                done.append(e["id"])
                if not defer_sync:
                    from src.services.calendar_push import sync_block
                    sync_block(self.calendar, self.events, other_date, e["id"])
        return done

    def _tool_delete_event(self, params: dict) -> dict:
        if not self.events:
            return err(ErrorCode.EXTERNAL_FAILURE, "Events service not available")

        resolved = self._resolve_reference(params)
        if not resolved["ok"]:
            return resolved
        event_id = resolved["data"]["event_id"]
        date = resolved["data"]["date"]

        event = next((e for e in self.events.get_events(date) if e["id"] == event_id), {})
        source_ids = event.get("source_ids") or {}

        # Delete upstream first. A calendar-sourced event deleted only from the
        # store comes straight back on the next merge — that is precisely the
        # duplicate-event case this tool exists for — so a delete that leaves
        # Google Calendar alone is not a delete. It stays best-effort: the
        # store write below is what the user asked for either way.
        calendar_sync: dict
        calendar_id = source_ids.get("calendar_id")
        if not calendar_id:
            calendar_sync = {"ok": False, "attempted": False, "reason": "not_applicable"}
        elif not self.calendar or not getattr(self.calendar, "is_initialized", False):
            calendar_sync = {"ok": False, "attempted": False, "reason": "calendar_not_configured"}
        else:
            try:
                from src.services.async_bridge import maybe_await as _maybe_await
                deleted = _maybe_await(self.calendar.delete_event(calendar_id))
                calendar_sync = {
                    "ok": bool(deleted),
                    "attempted": True,
                    "event_id": calendar_id,
                }
                if not deleted:
                    calendar_sync["reason"] = "delete_failed"
            except Exception as e:
                logger.warning(f"Failed to delete event from Google Calendar: {e}")
                calendar_sync = {"ok": False, "attempted": True, "reason": str(e)}

        result = self.events.delete_event(date=date, event_id=event_id)
        if "error" in result:
            return err(ErrorCode.PATH_NOT_FOUND, result["error"], details={"event_id": event_id})

        result["calendar_sync"] = calendar_sync
        if isinstance(event.get("trip"), dict) and event["trip"].get("id"):
            # Which trip lost a part: the trip_version hook bumps its card's version.
            result["trip"] = {"id": event["trip"]["id"], "part": event["trip"].get("part")}
        # An event derived from a daily-note checkbox or a scheduled habit is
        # regenerated by MergerService on every read, so deleting the row only
        # clears it until the next one. The agent must not promise otherwise;
        # the checkbox or habit is what has to change.
        regenerating = {k for k in ("note_line", "habit_slug", "visit_id", "transit_id") if source_ids.get(k)}
        if regenerating or (calendar_id and not calendar_sync["ok"]):
            result["reappears_from_source"] = True
        return ok(result, items=[str(self.events._file_path(date))])

    def _tool_complete_task(self, params: dict) -> dict:
        from src.services.resolver import resolve_item

        # Google is updated by the sync_to_calendar post-hook: a one-off task's
        # event is marked done, a repeating task's moves to its next due date.
        book = self._task_book
        if book is not None:
            card, error = self._task_card(params["task_name"])
            if error is not None:
                return error
            try:
                done = book.complete(card.name, today=self._card_today())
            except CardWriteError as e:
                return err(e.code, e.message, details={"path": card.path})
            data = {"task": done["name"], "tokens_earned": done["tokens_earned"], "path": done["path"]}
            if done["repeating"]:
                data["repeating"] = True
                data["next_due"] = done["next_due"]
            return ok(data, items=[done["path"]])

        resolved = resolve_item("task", params["task_name"], self.vault)
        if not resolved["ok"]:
            return resolved

        path = resolved["data"]["path"]
        task = self.vault.read_file(path)

        if task["metadata"].get("status") == "done":
            return err(
                ErrorCode.ALREADY_DONE,
                f"Task '{task['metadata'].get('name', '')}' is already done",
                details={"path": path},
            )

        result = self.vault.complete_task(path)
        name = result["task_name"]
        tokens = result["tokens_earned"]
        archive_path = result["archive_path"]

        return ok(
            {
                "task": name,
                "tokens_earned": tokens,
                "archived_to": archive_path,
            },
            items=[archive_path],
        )

    def _tool_propose_coding_session(self, params: dict) -> dict:
        return _propose_coding_session(self.coding_tasks, params, self._current_chat_id)

    def _tool_complete_habit(self, params: dict) -> dict:
        from src.services.habit_completion import complete_habit
        from src.services.resolver import resolve_item

        resolved = resolve_item("habit", params["habit_name"], self.vault)
        if not resolved["ok"]:
            return resolved

        path = resolved["data"]["path"]
        meta = next((h["metadata"] for h in self.vault.list_active_habits() if h["path"] == path), {})
        from src.services.cards.habitbook import aliases_of
        rival = self._rival_tag(meta.get("name"), aliases_of(meta), meta.get("tags"))
        if rival:
            return err(
                ErrorCode.STATE_CONFLICT,
                f"'{meta.get('name')}' is about {rival}, not what the owner tagged this message: "
                "not ticked. Do not ask about it; what they did is logged without this habit.",
                details={"path": path, "rival_tag": rival},
            )
        # Shared with PATCH /habits/{name}: one implementation of what a
        # completion means, so the tool and the inline keyboard cannot
        # disagree about the same habit.
        outcome = complete_habit(self.vault, path)

        if outcome["already_completed"]:
            return err(
                ErrorCode.ALREADY_DONE,
                f"Habit '{outcome['name']}' already completed "
                f"{outcome['completions_today']}/{outcome['daily_target']} times today",
                details={
                    "path": path,
                    "streak": outcome["new_streak"],
                    "completions_today": outcome["completions_today"],
                    "daily_target": outcome["daily_target"],
                },
            )

        return ok(
            {
                "habit": outcome["name"],
                "old_streak": outcome["old_streak"],
                "new_streak": outcome["new_streak"],
                "longest_streak": outcome["longest_streak"],
                "tokens_earned": outcome["tokens_earned"],
                "completions_today": outcome["completions_today"],
                "daily_target": outcome["daily_target"],
                "path": path,
                "completed_at": outcome["completed_at"],
                "prior": outcome["prior"],
            },
            items=[path],
        )
