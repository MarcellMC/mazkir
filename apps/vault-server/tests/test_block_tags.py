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


def test_fast_lane_questions_reach_the_reply(monkeypatch, tmp_path):
    from tests.test_fast_lane_on_route import fast_turn as route_fast_turn, make, post

    fast = route_fast_turn()
    fast.tag_questions = [{"id": "q1", "kind": "new", "tag": "dev-session", "closest": "dev", "refs": []}]
    client, _agent = make(monkeypatch, tmp_path, fast)
    assert post(client).json()["tag_questions"] == fast.tag_questions


def test_a_mixed_turn_carries_both_the_fast_lanes_and_the_agents_questions(monkeypatch, tmp_path):
    from src.services.agent_service import AgentResponse
    from src.services.fast_lane.turn import FastTurn
    from tests.test_fast_lane_on_route import a_turn, make, post

    fast = FastTurn(route="mixed", turn={**a_turn(), "route": "mixed"}, receipt=None,
                    tag_questions=[{"id": "q1", "kind": "new", "tag": "dev-session", "closest": "dev", "refs": []}])
    client, agent = make(monkeypatch, tmp_path, fast)
    agent.handle_message.return_value = AgentResponse(
        response="skill reply", iterations=1,
        tag_questions=[{"id": "q2", "kind": "propose", "tag": "cooking", "closest": None, "refs": []}])
    assert [q["id"] for q in post(client).json()["tag_questions"]] == ["q1", "q2"]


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


def test_list_events_and_day_view_expose_tags_as_read(tmp_path, cards):
    from unittest.mock import MagicMock

    from src.api.routes.daily import _build_blocks_and_coverage
    from src.services.agent_service import AgentService

    events = EventsService(tmp_path / "events")
    events.create_event("2026-09-28", "Rehearsal", "2026-09-28T20:00:00", "2026-09-28T21:00:00",
                        fields={"card": "[[Band practice]]", "tags": ["green"]})
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(), media_path=tmp_path / "m",
                         events=events, cards=cards, card_store=MagicMock())
    agent._reconciled_events = lambda date: (events.get_events(date), False)
    [row] = agent._tool_list_events({"date": "2026-09-28"})["data"]["events"]
    assert row["tags"] == ["green", "music", "dev"] and "activity" not in row

    blocks, _gaps, _cov = _build_blocks_and_coverage(events.get_events("2026-09-28"), "2026-09-28", 1440,
                                                     cards=cards)
    assert blocks[0].tags == ["green", "music", "dev"]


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
    assert "activity" not in stored or stored["activity"] is None


# -- habits match on stored activity tags -------------------------------------------

def test_a_block_ticks_its_habit_by_a_stored_activity_tag(vault_service, tmp_path):
    from src.services.fast_lane.habits import tick_if_habit

    vault_service.write_file("20-habits/dog-walk.md", {
        "type": "habit", "name": "Dog Walk", "status": "active", "streak": 0, "longest_streak": 0,
        "tokens_per_completion": 5, "aliases": ["walk"],
    }, "# Dog Walk\n")
    events = EventsService(tmp_path / "events")
    now = dt.datetime(2026, 9, 28, 0, 30)
    legacy = events.create_event("2026-09-27", "Evening stroll", "2026-09-27T20:00:00", "2026-09-27T20:30:00")
    events.update_event("2026-09-27", legacy["id"], {"activity": "walk"})
    tagged = events.create_event("2026-09-27", "Evening stroll", "2026-09-27T21:00:00", "2026-09-27T21:30:00",
                                 fields={"tags": ["walk"]})

    keys = frozenset({"walk"})
    assert tick_if_habit(vault_service, events, "2026-09-27", legacy["id"], now=now, activity_keys=keys) is None
    assert tick_if_habit(vault_service, events, "2026-09-27", tagged["id"], now=now) is None   # not an activity key
    done = tick_if_habit(vault_service, events, "2026-09-27", tagged["id"], now=now, activity_keys=keys)
    assert done["name"] == "Dog Walk"
