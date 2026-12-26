"""Ledger blocks carry tags; the free-form `activity` field leaves the code (tags spec §6, §10 calls 4-5).

- The fast lane stores the owner's hashtags as typed, normalised; a derived prefix only routes.
- "Same activity" is stored tags intersected with the time matrix's activity keys.
- A block's tags as read are its own plus its card's, computed and never copied.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from src.services.cards.index import CardIndex
from src.services.events_service import EventsService, tags_as_read
from src.services.fast_lane.contract import validate
from src.services.fast_lane.matching import match_record, same_activity
from src.services.tag_questions import TagQuestionStore
from src.services.tags import TagList
from src.services.vault_service import VaultService

TZ = ZoneInfo("Asia/Jerusalem")

LIST = """\
version: 1
tags:
  dev:           { about: "software work", variants: [development] }
  work:          {}
  explore:       { about: "input" }
  explore/watch: {}
  idea:          { variants: [ideas, thought] }
  green:         {}
"""

MATRIX = """\
activities:
  dev: {share: 60}
  explore: {share: 40}
categories:
  work: {share: 100}
"""


@pytest.fixture
def tag_list(tmp_path):
    vault = tmp_path / "tv"
    (vault / "00-system").mkdir(parents=True)
    (vault / "00-system" / "tags.yaml").write_text(LIST, encoding="utf-8")
    (vault / "00-system" / "time-matrix.yaml").write_text(MATRIX, encoding="utf-8")
    return TagList(vault)


@pytest.fixture
def cards(tmp_path):
    root = tmp_path / "cv"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    vault = VaultService(root, "Asia/Jerusalem")
    vault.write_file("20-cards/activities/Band practice.md", {
        "type": "card", "category": "activity", "name": "Band practice",
        "status": "active", "tags": ["music", "dev"]}, "")
    return CardIndex(vault.vault_path)


def raw_clause(evidence, op="log_block", name=None, start="18:00", end="19:00"):
    return {"op": op, "intent": "record", "stated": True, "evidence": evidence, "name": name or evidence,
            "target": None, "place": None, "people": [], "project": None,
            "time": {"start": start, "end": end, "duration": None, "shift": None, "day": None,
                     "after": None, "with": None}}


def fast_turn(tmp_path, vault_service, tag_list, text, *, evidence=None):
    from src.services.agent_service import AgentService
    from src.services.fast_lane.context import FastContext
    from src.services.fast_lane.turn import FastDeps, run_fast_turn
    from tests.test_fast_lane_turn import SETTINGS
    from unittest.mock import MagicMock

    events = EventsService(tmp_path / "events")
    memory = MagicMock()
    store = TagQuestionStore(tmp_path / "data" / "tag_questions.json", "Asia/Jerusalem")
    agent = AgentService(claude=MagicMock(), vault=vault_service, memory=memory, media_path=tmp_path / "media",
                         events=events, tag_list=tag_list, tag_question_store=store)
    deps = FastDeps(claude=None, run_tool=agent.run_tool, events=events, vault=vault_service, memory=memory,
                    actions_dir=tmp_path / "actions", places_path=tmp_path / "places.json",
                    suggestions_path=tmp_path / "suggestions.json", skills_dir=None,
                    tag_list=tag_list, tag_questions=store)
    raw = {"clauses": [raw_clause(evidence or text)], "fallthrough_skill": None}

    def parse(ctx, claude, **kw):
        return validate(raw, ctx.text, tag_list=kw.get("tag_list"))

    ctx = FastContext(now=dt.datetime(2026, 1, 10, 20, 0, tzinfo=TZ), chat_id=1, text=text)
    fast = run_fast_turn(ctx, deps, SETTINGS, message_id=5, parse=parse)
    return fast, events.get_events("2026-01-10")


# -- the fast lane stores typed hashtags ----------------------------------------

def test_fast_lane_stores_typed_hashtags_not_derived(tmp_path, vault_service, tag_list):
    fast, [block] = fast_turn(tmp_path, vault_service, tag_list, "Film 18:00-19:00 #explore/watch")
    assert block["tags"] == ["explore/watch"]          # not the derived parent `explore`
    assert "activity" not in block
    assert fast.tag_questions == []

    fast, [block] = fast_turn(tmp_path / "2", vault_service, tag_list, "Coding 18:00-19:00 #dev-session")
    assert block["tags"] == ["dev-session"]            # as typed; the derived `dev` routes only
    [q] = fast.tag_questions
    assert (q["kind"], q["tag"], q["closest"]) == ("new", "dev-session", "dev")
    assert q["refs"] == [{"kind": "event", "date": "2026-01-10", "event_id": block["id"]}]


def test_fast_lane_writes_a_variant_as_its_tag(tmp_path, vault_service, tag_list):
    fast, [block] = fast_turn(tmp_path, vault_service, tag_list, "Coding 18:00-19:00 #Development")
    assert block["tags"] == ["dev"] and fast.tag_questions == []


def test_fast_lane_with_no_list_stores_hashtags_as_typed(tmp_path, vault_service):
    fast, [block] = fast_turn(tmp_path, vault_service, None, "Coding 18:00-19:00 #dev-session #green")
    assert block["tags"] == ["dev-session", "green"] and fast.tag_questions == []


def test_a_mixed_turn_asks_about_a_tag_once_for_the_fast_lane_and_the_agent(
        monkeypatch, tmp_path, vault_service, tag_list):
    """One question per tag per turn (tags spec §5): the fast lane's block and the agent's note
    both carry the owner's unlisted #mazkir, and the reply and the store hold one record with
    both refs, so a tap on it acts on both items."""
    from unittest.mock import MagicMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import src.services.calendar_push as calendar_push
    import src.services.fast_lane.context as context_module
    import src.services.fast_lane.turn as turn_module
    from src.api.routes import message as route
    from src.config import settings
    from src.services import tag_questions
    from src.services.agent_service import AgentResponse
    from src.services.fast_lane.context import FastContext
    from src.services.fast_lane.turn import FastDeps
    from tests.test_tag_questions import make_agent

    text = "Coding 18:00-19:00 #mazkir and save a note about it"
    events = EventsService(tmp_path / "events")
    store = TagQuestionStore(tmp_path / "data" / "tag_questions.json", "Asia/Jerusalem")
    agent = make_agent(tmp_path, tag_list=tag_list, store=store, vault=vault_service, events=events)
    seen = {}

    def inner(*a, **k):   # the agent's half: a note carrying the same owner's tag
        seen["message"] = tag_questions.current_message()
        agent.run_tool("save_knowledge", {"name": "Mazkir idea", "content": "c", "tags": ["mazkir"]})
        return AgentResponse(response="noted")

    agent._handle_message_inner = inner
    deps = FastDeps(claude=None, run_tool=agent.run_tool, events=events, vault=vault_service, memory=MagicMock(),
                    actions_dir=tmp_path / "actions", places_path=tmp_path / "places.json",
                    suggestions_path=tmp_path / "suggestions.json", skills_dir=None,
                    tag_list=tag_list, tag_questions=store)
    raw = {"clauses": [raw_clause("Coding 18:00-19:00 #mazkir", name="Coding"),
                       {**raw_clause("save a note about it", op="other"), "name": None, "time": None}],
           "fallthrough_skill": "knowledge-management"}
    monkeypatch.setattr(settings, "fast_lane_mode", "on")
    monkeypatch.setattr(route, "get_agent", lambda: agent)
    monkeypatch.setattr(route, "get_fast_turn_deps", lambda a: (deps, MagicMock()))
    monkeypatch.setattr(context_module, "assemble_fast_context", lambda **kw: FastContext(
        now=dt.datetime(2026, 1, 10, 20, 0, tzinfo=TZ), chat_id=1, text=kw["text"]))
    monkeypatch.setattr(turn_module, "parse_message",
                        lambda ctx, claude, **kw: validate(raw, ctx.text, tag_list=kw.get("tag_list")))
    monkeypatch.setattr(calendar_push, "sync_block", lambda *a: {"ok": True, "attempted": True, "event_id": "g1"})
    app = FastAPI()
    app.include_router(route.router)

    body = TestClient(app).post("/message", json={"text": text, "chat_id": 1, "message_id": 9}).json()

    assert body["route"] == "mixed" and body["response"] == "noted" and seen["message"] == text
    [block] = events.get_events("2026-01-10")
    assert block["tags"] == ["mazkir"]
    [q] = body["tag_questions"]
    assert (q["kind"], q["tag"]) == ("new", "mazkir")
    refs = [{"kind": "event", "date": "2026-01-10", "event_id": block["id"]},
            {"kind": "file", "path": "60-knowledge/notes/Mazkir idea.md"}]
    assert q["refs"] == refs
    assert store.get(q["id"])["refs"] == refs   # what a ✓, swap or ✕ tap acts on


# -- routing --------------------------------------------------------------------

def test_routing_matches_normalised_tags(tag_list):
    raw = {"clauses": [raw_clause("a new way to plan #ideas", op="log_block")], "fallthrough_skill": None}
    result = validate(raw, "a new way to plan #ideas", tag_list=tag_list)
    assert result.clauses[0].op == "other" and result.fallthrough_skill == "knowledge-management"
    # without the list the variant is just a word
    result = validate(raw, "a new way to plan #ideas")
    assert result.clauses[0].op == "log_block" and result.fallthrough_skill is None


# -- "same activity" ------------------------------------------------------------

def block(id, name, start, end, **kw):
    return {"id": id, "name": name, "start_time": start, "end_time": end, "source": "manual",
            "date": (start or end)[:10], **kw}


def at(h, m):
    return dt.datetime(2026, 9, 28, h, m, tzinfo=TZ)


def test_same_activity_uses_matrix_activity_tags(tag_list, cards):
    keys = tag_list.activity_keys()
    dev = block("d", "Evening coding", "2026-09-28T20:00:00", None, tags=["dev"])
    assert same_activity("Mazkir", ["dev"], dev, activity_keys=keys)
    assert match_record("Mazkir", ["dev"], at(20, 0), at(22, 0), [dev], TZ, activity_keys=keys).kind == "close"

    work = block("w", "Evening coding", "2026-09-28T20:00:00", None, tags=["work"])   # a category
    assert not same_activity("Mazkir", ["work"], work, activity_keys=keys)
    assert match_record("Mazkir", ["work"], at(20, 0), at(22, 0), [work], TZ,
                        activity_keys=keys).kind != "close"

    # Band practice's card carries `dev`; inherited tags never make two blocks the same activity
    linked = block("c", "Evening coding", "2026-09-28T20:00:00", None, card="[[Band practice]]")
    assert "dev" in tags_as_read(linked, cards)
    assert not same_activity("Mazkir", ["dev"], linked, activity_keys=keys)

    # the retired `activity` field matches nothing
    legacy = block("l", "Evening coding", "2026-09-28T20:00:00", None, activity="dev")
    assert not same_activity("Mazkir", ["dev"], legacy, activity_keys=keys)
    # no matrix: no tag ever makes two blocks the same activity
    assert not same_activity("Mazkir", ["dev"], dev)


# -- tags as read ---------------------------------------------------------------

def test_tags_as_read_inherit_card_tags_without_copying(tmp_path, cards):
    events = EventsService(tmp_path / "events")
    made = events.create_event("2026-09-28", "Rehearsal", "2026-09-28T20:00:00", "2026-09-28T21:00:00",
                               fields={"card": "[[Band practice]]", "tags": ["green", "music"]})
    [stored] = events.get_events("2026-09-28")
    assert tags_as_read(stored, cards) == ["green", "music", "dev"]   # own first, then the card's, once each
    assert stored["tags"] == ["green", "music"]                       # never copied onto the block
    assert tags_as_read(stored, None) == ["green", "music"]
    assert tags_as_read({"id": made["id"], "card": "[[Nobody]]"}, cards) == []


def test_list_events_and_day_view_keep_own_and_card_tags_apart(tmp_path, cards):
    """Final review I2: a block's own tags and its card's are two fields, so a list read back
    into update_event can never copy the card's tags onto the block."""
    from unittest.mock import MagicMock

    from src.api.routes.daily import _build_blocks_and_coverage
    from src.services.agent_service import AgentService

    events = EventsService(tmp_path / "events")
    events.create_event("2026-09-28", "Rehearsal", "2026-09-28T20:00:00", "2026-09-28T21:00:00",
                        fields={"card": "[[Band practice]]", "tags": ["green", "Music"]})
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(), media_path=tmp_path / "m",
                         events=events, cards=cards, card_store=MagicMock())
    agent._reconciled_events = lambda date: (events.get_events(date), False)
    [row] = agent._tool_list_events({"date": "2026-09-28"})["data"]["events"]
    assert row["tags"] == ["green", "Music"]          # its own, as stored
    assert row["card_tags"] == ["dev"]                 # the card's, less what it already has
    assert "activity" not in row

    blocks, _gaps, _cov = _build_blocks_and_coverage(events.get_events("2026-09-28"), "2026-09-28", 1440,
                                                     cards=cards)
    assert blocks[0].tags == ["green", "Music"] and blocks[0].card_tags == ["dev"]


def _round_trip_agent(tmp_path, tag_list, cards):
    from unittest.mock import MagicMock

    from src.services.agent_service import AgentService

    events = EventsService(tmp_path / "events")
    store = TagQuestionStore(tmp_path / "data" / "tag_questions.json", "Asia/Jerusalem")
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(), media_path=tmp_path / "m",
                         events=events, cards=cards, card_store=MagicMock(), tag_list=tag_list,
                         tag_question_store=store)
    agent._reconciled_events = lambda date: (events.get_events(date), False)
    return agent, events, store


def test_list_then_update_never_copies_card_tags(tmp_path, tag_list, cards):
    from src.services.tag_questions import collecting

    agent, events, store = _round_trip_agent(tmp_path, tag_list, cards)
    made = events.create_event("2026-09-28", "Rehearsal", "2026-09-28T20:00:00", "2026-09-28T21:00:00",
                               fields={"card": "[[Band practice]]", "tags": ["green"]})

    def stored():
        return next(e for e in events.get_events("2026-09-28") if e["id"] == made["id"])

    # Sending back everything it was shown leaves the block's stored tags as they were.
    [row] = agent._tool_list_events({"date": "2026-09-28"})["data"]["events"]
    with collecting(store) as questions:
        result = agent.run_tool("update_event", {
            "event_id": made["id"], "date": "2026-09-28", "tags": row["tags"] + row["card_tags"],
            "_confidence": 0.99}, source="test", message="same tags")
    assert result["ok"], result
    assert stored()["tags"] == ["green"]
    assert questions == []                             # `music` is the card's: nothing to ask

    # Adding one tag the same way: the block gains only that tag.
    with collecting(store) as questions:
        result = agent.run_tool("update_event", {
            "event_id": made["id"], "date": "2026-09-28",
            "tags": ["green", "music", "dev", "explore"], "_confidence": 0.99}, source="test",
            message="add #explore")
    assert stored()["tags"] == ["green", "explore"]
    assert result["data"]["tags_written"] == ["green", "explore"]
    assert questions == []
    # The card's `dev` is a matrix key, and it never makes this block the same activity.
    assert not same_activity("Coding", ["dev"], stored(), activity_keys=tag_list.activity_keys())


def test_update_event_keeps_a_tag_the_block_and_its_card_share(tmp_path, tag_list, cards):
    agent, events, _store = _round_trip_agent(tmp_path, tag_list, cards)
    made = events.create_event("2026-09-28", "Rehearsal", "2026-09-28T20:00:00", "2026-09-28T21:00:00",
                               fields={"card": "[[Band practice]]", "tags": ["music"]})
    result = agent.run_tool("update_event", {"event_id": made["id"], "date": "2026-09-28",
                                             "tags": ["music", "dev", "green"], "_confidence": 0.99},
                            source="test", message="add green")
    assert result["ok"], result
    [row] = events.get_events("2026-09-28")
    assert row["tags"] == ["music", "green"]           # its own `music` stays; the card's `dev` does not


def test_update_event_drops_the_tags_of_a_card_linked_in_the_same_call(tmp_path, tag_list, cards):
    agent, events, _store = _round_trip_agent(tmp_path, tag_list, cards)
    made = events.create_event("2026-09-28", "Rehearsal", "2026-09-28T20:00:00", "2026-09-28T21:00:00")
    result = agent.run_tool("update_event", {"event_id": made["id"], "date": "2026-09-28",
                                             "card": "Band practice", "tags": ["dev", "green"],
                                             "_confidence": 0.99}, source="test", message="link it")
    assert result["ok"], result
    [row] = events.get_events("2026-09-28")
    assert row["card"] == "[[Band practice]]" and row["tags"] == ["green"]


def test_create_event_never_copies_its_cards_tags(tmp_path, tag_list, cards):
    agent, events, store = _round_trip_agent(tmp_path, tag_list, cards)
    from src.services.tag_questions import collecting
    with collecting(store) as questions:
        result = agent.run_tool("create_event", {
            "name": "Rehearsal", "date": "2026-09-28", "card": "Band practice",
            "start_time": "2026-09-28T20:00:00", "end_time": "2026-09-28T21:00:00",
            "tags": ["music", "dev", "green"], "_confidence": 0.99}, source="test", message="rehearsal")
    assert result["ok"], result
    [row] = events.get_events("2026-09-28")
    assert row["tags"] == ["green"] and result["data"]["tags_written"] == ["green"]
    assert questions == []


def test_a_tag_the_owner_typed_survives_the_card_filter(tmp_path, tag_list, cards):
    """Ruling R10: the card filter is for tags Mazkir sends back, not for the owner's words.
    'Band practice 20-21 #music', where the card carries music, stores music on the block."""
    from src.services.tag_questions import collecting

    agent, events, store = _round_trip_agent(tmp_path, tag_list, cards)
    with collecting(store):
        result = agent.run_tool("create_event", {
            "name": "Band practice", "date": "2026-09-28", "card": "Band practice",
            "start_time": "2026-09-28T20:00:00", "end_time": "2026-09-28T21:00:00",
            "tags": ["music"], "_confidence": 0.99}, source="test", message="Band practice 20–21 #music")
    assert result["ok"], result
    made = result["data"]["event_id"]
    [row] = events.get_events("2026-09-28")
    assert row["tags"] == ["music"] and result["data"]["tags_written"] == ["music"]

    # An update: the owner's #dev stays, though the card has it; the card's music sent back
    # alongside it is already the block's own, so it stays too.
    result = agent.run_tool("update_event", {"event_id": made, "date": "2026-09-28",
                                             "tags": ["music", "DEV"], "_confidence": 0.99},
                            source="test", message="that was #dev as well")
    assert result["ok"], result
    [row] = events.get_events("2026-09-28")
    assert row["tags"] == ["music", "dev"] and result["data"]["tags_written"] == ["music", "dev"]


def test_owner_typed_card_tag_survives_with_no_list(tmp_path, cards):
    agent, events, _store = _round_trip_agent(tmp_path, None, cards)
    result = agent.run_tool("create_event", {
        "name": "Rehearsal", "date": "2026-09-28", "card": "Band practice",
        "start_time": "2026-09-28T20:00:00", "end_time": "2026-09-28T21:00:00",
        "tags": ["music", "dev"], "_confidence": 0.99}, source="test", message="rehearsal, #Music")
    assert result["ok"], result
    [row] = events.get_events("2026-09-28")
    assert row["tags"] == ["music"]                     # typed; the card's `dev` is not copied

    result = agent.run_tool("update_event", {"event_id": row["id"], "date": "2026-09-28",
                                             "tags": ["music", "dev"], "_confidence": 0.99},
                            source="test", message="it was dev work too")
    [row] = events.get_events("2026-09-28")
    assert row["tags"] == ["music", "dev"]


def test_day_view_facet_skips_green_and_system_tags(tmp_path, tag_list):
    from src.api.routes.daily import _build_blocks_and_coverage

    def ev(id, start, **kw):
        return {"id": id, "name": id, "start_time": f"2026-09-28T{start}:00:00",
                "end_time": f"2026-09-28T{start}:30:00", "source": "manual", **kw}

    events = [ev("a", "08", tags=["green", "Habit", "idea"]),
              ev("b", "09", tags=["green", "task", "daily", "goal", "moc"]),
              ev("c", "10", tags=["#green"], activity="running")]
    blocks, _gaps, _cov = _build_blocks_and_coverage(events, "2026-09-28", 1440,
                                                     activity_keys=tag_list.activity_keys())
    assert [b.facet for b in blocks] == ["idea", None, "running"]


# -- the /day label comes from tags (final review I3) ---------------------------------

def test_day_view_facet_is_the_first_matrix_activity_tag(tmp_path, tag_list, cards):
    from src.api.routes.daily import _build_blocks_and_coverage

    keys = tag_list.activity_keys()
    events = [
        {"id": "a", "name": "Film", "start_time": "2026-09-28T08:00:00", "end_time": "2026-09-28T09:00:00",
         "source": "manual", "tags": ["green", "Explore"]},                          # a matrix key, not first
        {"id": "b", "name": "Rehearsal", "start_time": "2026-09-28T09:00:00", "end_time": "2026-09-28T10:00:00",
         "source": "manual", "tags": ["green"], "card": "[[Band practice]]"},        # the card's `dev`
        {"id": "c", "name": "Walk", "start_time": "2026-09-28T10:00:00", "end_time": "2026-09-28T11:00:00",
         "source": "manual", "tags": ["green", "idea"]},                             # no key: the first, less green
        {"id": "d", "name": "Run", "start_time": "2026-09-28T11:00:00", "end_time": "2026-09-28T12:00:00",
         "source": "manual", "activity": "running"},                                 # not migrated yet
        {"id": "e", "name": "Nap", "start_time": "2026-09-28T12:00:00", "end_time": "2026-09-28T13:00:00",
         "source": "manual"},
    ]
    blocks, _gaps, _cov = _build_blocks_and_coverage(events, "2026-09-28", 1440, cards=cards,
                                                     activity_keys=keys)
    assert [b.facet for b in blocks] == ["Explore", "dev", "idea", "running", None]

    # No matrix: the first tag as read that is not green.
    blocks, _gaps, _cov = _build_blocks_and_coverage(events, "2026-09-28", 1440, cards=cards)
    assert [b.facet for b in blocks] == ["Explore", "music", "idea", "running", None]


def test_day_route_sends_the_facet(tmp_path, tag_list, cards):
    from unittest.mock import MagicMock, patch

    from fastapi.testclient import TestClient

    from src.main import app

    async def _events(target_date):
        return {"date": target_date.isoformat(), "summary": {}, "events": [{
            "id": "evt_1", "name": "Rehearsal", "start_time": "2026-09-28T09:00:00",
            "end_time": "2026-09-28T10:00:00", "source": "manual", "type": "manual",
            "tags": ["green"], "card": "[[Band practice]]"}]}

    vault = MagicMock()
    vault.read_daily_note.return_value = {"content": "", "path": "10-daily/x.md"}
    vault.list_active_habits.return_value = []
    vault.read_token_ledger.return_value = {"metadata": {}}
    with patch("src.main.get_vault", return_value=vault), \
            patch("src.main.get_cards", return_value=cards), \
            patch("src.main.get_tags", return_value=tag_list), \
            patch("src.api.routes.events.get_events_preview", side_effect=_events):
        body = TestClient(app).get("/daily", params={"date": "2026-09-28"}).json()
    [b] = body["blocks"]
    assert (b["tags"], b["card_tags"], b["facet"]) == (["green"], ["music", "dev"], "dev")


# -- the tools lose `activity` ----------------------------------------------------

def test_event_tools_have_no_activity_param(tmp_path):
    from unittest.mock import MagicMock

    from src.services.agent_service import AgentService

    events = EventsService(tmp_path / "events")
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(), media_path=tmp_path / "m",
                         events=events)
    for name in ("create_event", "update_event"):
        props = agent.tools[name]["schema"]["input_schema"]["properties"]
        assert "activity" not in props and "category" not in props and "tags" in props

    result = agent.run_tool("create_event", {"name": "Walk", "date": "2026-09-28",
                                             "start_time": "2026-09-28T10:00:00", "end_time": "2026-09-28T10:30:00",
                                             "activity": "walk", "category": "walk"}, source="test")
    assert result["ok"]
    [stored] = events.get_events("2026-09-28")
    assert "activity" not in stored


# -- habits match on stored activity tags -------------------------------------------

def test_a_tag_naming_a_habit_still_ticks_it(vault_service, tmp_path, tag_list):
    """Ruling R5: call 4's matrix filter governs two blocks being the same activity, not habit
    naming. `#dogwalk` (a habit alias, not a matrix key) still names the habit; `#dev` still
    makes two blocks the same activity, and a non-key tag does not."""
    from src.services.fast_lane.actions import PlanInputs, plan_turn
    from src.services.fast_lane.contract import Clause, ParseResult
    from src.services.fast_lane.habits import tick_if_habit
    from src.services.fast_lane.time_resolver import ClauseResolution

    vault_service.write_file("20-habits/dog-walk.md", {
        "type": "habit", "name": "Dog Walk", "status": "active", "streak": 0, "longest_streak": 0,
        "tokens_per_completion": 5, "aliases": ["dogwalk"],
    }, "# Dog Walk\n")
    assert "dogwalk" not in tag_list.activity_keys()

    events = EventsService(tmp_path / "events")
    now = dt.datetime(2026, 9, 28, 0, 30)
    legacy = events.create_event("2026-09-27", "Evening stroll", "2026-09-27T20:00:00", "2026-09-27T20:30:00")
    events.update_event("2026-09-27", legacy["id"], {"activity": "dogwalk"})
    tagged = events.create_event("2026-09-27", "Evening stroll", "2026-09-27T21:00:00", "2026-09-27T21:30:00",
                                 fields={"tags": ["dogwalk"]})
    assert tick_if_habit(vault_service, events, "2026-09-27", legacy["id"], now=now) is None   # retired field
    assert tick_if_habit(vault_service, events, "2026-09-27", tagged["id"], now=now)["name"] == "Dog Walk"

    # The fast lane: a clause's #dogwalk names the habit too, with the list active.
    c = Clause(op="tick_habit", intent="record", stated=True, evidence="evening stroll #dogwalk",
               name="evening stroll", typed_tags=("dogwalk",))
    [line] = plan_turn(ParseResult((c,), None), [ClauseResolution("fact")],
                       PlanInputs(now=now.replace(tzinfo=TZ), message_id=1, habits=vault_service.list_active_habits(),
                                  tag_list=tag_list))
    assert line.steps[0].params == {"habit_name": "Dog Walk"}

    # Block to block stays on matrix activity keys.
    keys = tag_list.activity_keys()
    open_dev = block("d", "Evening coding", "2026-09-28T20:00:00", None, tags=["dev"])
    open_walk = block("w", "Evening stroll", "2026-09-28T20:00:00", None, tags=["dogwalk"])
    assert match_record("Mazkir", ["dev"], at(20, 0), at(22, 0), [open_dev], TZ, activity_keys=keys).kind == "close"
    assert match_record("Outing", ["dogwalk"], at(20, 0), at(22, 0), [open_walk], TZ,
                        activity_keys=keys).kind != "close"


def test_activity_leaves_the_remaining_paths():
    """Ruling R4: no PATCH, pin, undo comparison or merge carries the retired `activity`."""
    from pydantic import ValidationError

    from src.api.routes.events import PatchEventBody
    from src.services.events_service import USER_SETTABLE_FIELDS
    from src.services.fast_lane import undo
    from src.services.merger_service import MergedEvent

    with pytest.raises(ValidationError):
        PatchEventBody(activity="walk")
    assert "activity" not in USER_SETTABLE_FIELDS
    assert "activity" not in undo._COMPARED
    assert "activity" not in MergedEvent.model_fields
