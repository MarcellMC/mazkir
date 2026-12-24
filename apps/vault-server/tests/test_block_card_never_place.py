"""A block's `card:` names an activity, person or group, never a place (ruling R9).

A block's place is `place_id` / `place_text`. Before step 3 no place card
existed, so a block named after a place linked to nothing; once places became
cards, a stop's block named "Corner Café", or a fast-lane "Sauna" when a place
is called "Sauna", would have linked to the place by name. These pin that
neither the automatic links nor the agent's `card` param can make that link,
and that a place-card link already on a block reads as no link at all.
"""
from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.services.agent_service import AgentService
from src.services.cards.facts import block_card, card_ref, linked_block_count
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.events_service import EventsService
from src.services.fast_lane.actions import PlanInputs, plan_turn
from src.services.fast_lane.contract import Clause, ParseResult
from src.services.fast_lane.matching import same_activity
from src.services.fast_lane.time_resolver import ClauseResolution, Placement, logical_date
from src.services.location.writer import apply_blocks, plan_blocks
from src.services.vault_service import VaultService
from tests.location_fixtures import TZ as LOC_TZ, t
from tests.test_location_writer import record, stop

TZ = ZoneInfo("Asia/Jerusalem")
DAY = "2026-11-09"


def _card(category, name, **extra):
    return {"type": "card", "category": category, "name": name, "status": "active", **extra}


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    v = VaultService(root, "Asia/Jerusalem")
    v.write_file("20-cards/places/Corner Café.md", _card("place", "Corner Café", place_id="corner-cafe"),
                 "# Corner Café\n")
    v.write_file("20-cards/activities/Sauna.md", _card("activity", "Sauna"), "")
    return v


@pytest.fixture
def index(vault):
    return CardIndex(vault.vault_path)


# -- the lookup ------------------------------------------------------------------------------

def test_card_ref_skips_a_place_card_and_falls_through_to_the_next_name(index):
    assert index.get("Corner Café").category == "place"
    assert card_ref(index, "Corner Café") is None
    assert card_ref(index, "Corner Café", "Sauna") == "[[Sauna]]"


def test_an_activity_named_like_a_place_still_links(vault, index):
    # The store keeps names unique across cards, but a hand edit in Obsidian can
    # give a place and an activity one name. The block links the activity, the
    # only card a block may name, rather than refusing the name as ambiguous.
    vault.write_file("20-cards/places/Sauna.md", _card("place", "Sauna", place_id="sauna"), "# Sauna\n")
    assert len(index.candidates("Sauna")) == 2
    assert card_ref(index, "Sauna") == "[[Sauna]]"
    assert block_card(index, {"card": "[[Sauna]]"}).category == "activity"


def test_a_place_card_link_already_on_a_block_reads_as_no_link(index, tmp_path):
    assert block_card(index, {"card": "[[Corner Café]]"}) is None
    events = EventsService(events_path=tmp_path / "events")
    today = dt.datetime.now(TZ).date()
    events.save_events(today.isoformat(), [{
        "id": "e1", "name": "Coffee", "start_time": f"{today}T10:00:00", "end_time": f"{today}T10:30:00",
        "source": "manual", "card": "[[Corner Café]]"}])
    assert linked_block_count(index.get("Corner Café"), index, events, today) == 0


def test_two_blocks_never_match_through_a_place_card(index):
    block = {"name": "Coffee", "card": "[[Corner Café]]"}
    assert same_activity("Breakfast", (), block, card="[[Corner Café]]", cards=index) is False
    assert same_activity("Steam", (), {"name": "Sweat", "card": "[[Sauna]]"},
                         card="[[Sauna]]", cards=index) is True


# -- the fast lane ---------------------------------------------------------------------------

def _plan_one(name, project, cards):
    now = dt.datetime(2026, 12, 16, 12, 0, tzinfo=TZ)
    start, end = dt.datetime(2026, 12, 16, 10, 0, tzinfo=TZ), dt.datetime(2026, 12, 16, 11, 0, tzinfo=TZ)
    c = Clause(op="log_block", intent="record", stated=True, evidence="words", name=name, project=project)
    res = ClauseResolution("fact", Placement(start, end, "exact", "exact", logical_date(start, 5)))
    [line] = plan_turn(ParseResult((c,), None), [res], PlanInputs(now=now, message_id=7, cards=cards))
    return line.steps[0].params["_fast"]["fields"]


def test_fast_lane_block_named_like_a_place_gets_no_card(index):
    assert _plan_one("Corner Café", None, index)["card"] is None
    assert _plan_one("Sauna", "Corner Café", index)["card"] == "[[Sauna]]"


# -- the trip writer -------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    events = EventsService(events_path=tmp_path / "events")
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(), calendar=None,
                         events=events, media_path=tmp_path / "media")
    return events, agent.run_tool


def test_trip_stop_named_like_a_place_gets_no_card(store, index):
    events, run_tool = store
    stops = [stop("s1", t(9, 8, 10), t(9, 8, 40))]
    rec = record(t(9, 7, 50), t(9, 9, 0), stops, purpose={"name": "Sauna", "destination": None},
                 named={"s1": ("Corner Café", "Corner Café")})
    apply_blocks(rec, plan_blocks(rec, []), run_tool=run_tool, events=events, tz=LOC_TZ, cards=index)
    by_name = {e["name"]: e for e in events.get_events(DAY)}
    assert by_name["Corner Café"].get("card") is None
    assert by_name["Sauna"]["card"] == "[[Sauna]]"


def test_trip_replan_drops_a_place_link_it_wrote_itself(store, index):
    events, run_tool = store
    stops = [stop("s1", t(9, 8, 10), t(9, 8, 40))]
    rec = record(t(9, 7, 50), t(9, 9, 0), stops, purpose={"name": "Walk", "destination": None},
                 named={"s1": ("Corner Café", "Corner Café")})
    apply_blocks(rec, plan_blocks(rec, []), run_tool=run_tool, events=events, tz=LOC_TZ, cards=index)
    # As a build of this branch before R9 would have left it: the trip linked the stop to the place.
    ref = rec["blocks"]["stop:s1"]
    rows = events.get_events(DAY)
    for e in rows:
        if e["id"] == ref["event_id"]:
            e["card"] = "[[Corner Café]]"
    events.save_events(DAY, rows)
    ref["card"] = "[[Corner Café]]"

    apply_blocks(rec, plan_blocks(rec, []), run_tool=run_tool, events=events, tz=LOC_TZ, cards=index)
    [cafe] = [e for e in events.get_events(DAY) if e["name"] == "Corner Café"]
    assert cafe.get("card") is None
    assert "card" not in rec["blocks"]["stop:s1"]


# -- the agent's explicit `card` param --------------------------------------------------------

def test_create_and_update_event_refuse_a_place_card(vault, index, tmp_path):
    events = EventsService(events_path=tmp_path / "agent-events")
    agent = AgentService(claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=None,
                         events=events, cards=index, card_store=CardStore(vault, index))
    date = dt.datetime.now(TZ).date().isoformat()
    params = {"name": "Coffee", "date": date, "start_time": f"{date}T10:00:00", "end_time": f"{date}T10:30:00"}

    refused = agent._tool_create_event({**params, "card": "corner café"})
    assert refused["ok"] is False and refused["error"]["code"] == "SCHEMA_INVALID"
    assert "place" in refused["error"]["message"] and "location" in refused["error"]["message"]
    assert events.get_events(date) == []

    created = agent._tool_create_event({**params, "card": "Sauna"})
    event_id = created["data"]["event_id"]
    moved = agent._tool_update_event({"event_id": event_id, "date": date, "card": "Corner Café"})
    assert moved["error"]["code"] == "SCHEMA_INVALID"
    assert events.get_events(date)[0]["card"] == "[[Sauna]]"
