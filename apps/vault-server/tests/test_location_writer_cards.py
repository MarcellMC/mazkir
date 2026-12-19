"""A shared card makes a plan and a trip the same activity (memory cards, task 6).

The failure this fixes: booked days for a job were stored as untimed proposed
plans, which the writer never looked at, and a trip named differently from
the plan it was never matched to it.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.services.agent_service import AgentService
from src.services.cards.index import CardIndex
from src.services.events_service import EventsService
from src.services.location.writer import apply_blocks, plan_blocks
from src.services.vault_service import VaultService
from tests.location_fixtures import TZ, t
from tests.test_location_writer import record

DAY = "2026-11-09"


@pytest.fixture
def store(tmp_path):
    events = EventsService(events_path=tmp_path / "events")
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(), calendar=None,
                         events=events, media_path=tmp_path / "media")
    return events, agent.run_tool


@pytest.fixture
def cards(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    vault = VaultService(root, TZ)
    vault.write_file("20-cards/activities/Work with Dani.md", {
        "type": "card", "category": "activity", "name": "Work with Dani", "status": "active",
        "aliases": ["LCD setup"]}, "")
    vault.write_file("20-cards/activities/Work with Avi.md", {
        "type": "card", "category": "activity", "name": "Work with Avi", "status": "active"}, "")
    return CardIndex(root)


def apply(rec, store, cards):
    events, run_tool = store
    return apply_blocks(rec, plan_blocks(rec, []), run_tool=run_tool, events=events, tz=TZ, cards=cards)


def booked(events, card="[[Work with Dani]]", start=None, end=None, proposed=True):
    """A booked day for a job, as the fast lane writes one: a plan, often with no time yet."""
    return events.create_event(date=DAY, name="Work with Dani", start_time=start, end_time=end,
                               proposed=proposed, fields={"intent": "plan", "card": card})["id"]


LCD = {"name": "LCD setup", "destination": None}


def test_trip_confirms_untimed_booked_plan_of_same_card(store, cards):
    events, _ = store
    plan_id = booked(events)
    rec = apply(record(t(9, 10, 0), t(9, 16, 0), purpose=LCD), store, cards)
    [e] = events.get_events(DAY)
    assert e["id"] == plan_id and e["name"] == "Work with Dani"
    assert e["start_time"] == "2026-11-09T10:00:00" and e["end_time"] == "2026-11-09T16:00:00"
    assert e["trip"] == {"id": rec["id"], "part": "trip"}
    assert rec["merged"]["trip"]["event_id"] == plan_id and rec["blocks"] == {}

    # The next point reruns the writer: the plan stays merged, never adopted and renamed.
    apply(rec, store, cards)
    [e] = events.get_events(DAY)
    assert e["id"] == plan_id and e["name"] == "Work with Dani"
    assert rec["merged"]["trip"]["event_id"] == plan_id and rec["blocks"] == {}


def test_trip_confirms_a_timed_plan_of_same_card_it_barely_overlaps(store, cards):
    events, _ = store
    plan_id = booked(events, start="2026-11-09T08:00:00", end="2026-11-09T09:00:00", proposed=False)
    apply(record(t(9, 8, 50), t(9, 16, 0), purpose=LCD), store, cards)
    [e] = events.get_events(DAY)
    assert e["id"] == plan_id and e["end_time"] == "2026-11-09T16:00:00"


def test_a_plan_of_same_card_hours_away_is_not_taken(store, cards):
    events, _ = store
    plan_id = booked(events, start="2026-11-09T07:00:00", end="2026-11-09T08:00:00")
    apply(record(t(9, 10, 0), t(9, 16, 0), purpose=LCD), store, cards)
    blocks = {e["id"]: e for e in events.get_events(DAY)}
    assert len(blocks) == 2 and blocks[plan_id]["end_time"] == "2026-11-09T08:00:00"


def test_trip_does_not_take_plan_of_other_card(store, cards):
    events, _ = store
    plan_id = booked(events, card="[[Work with Avi]]")
    apply(record(t(9, 10, 0), t(9, 16, 0), purpose=LCD), store, cards)
    blocks = {e["id"]: e for e in events.get_events(DAY)}
    assert len(blocks) == 2
    assert blocks[plan_id]["start_time"] is None and "trip" not in blocks[plan_id]
    [trip_block] = [e for i, e in blocks.items() if i != plan_id]
    assert trip_block["name"] == "LCD setup" and trip_block["card"] == "[[Work with Dani]]"


def test_trip_without_cards_behaves_as_before(store, cards):
    events, _ = store
    plan_id = booked(events)
    apply(record(t(9, 10, 0), t(9, 16, 0), purpose=LCD), store, None)
    blocks = {e["id"]: e for e in events.get_events(DAY)}
    assert len(blocks) == 2 and blocks[plan_id]["start_time"] is None
    [trip_block] = [e for i, e in blocks.items() if i != plan_id]
    assert trip_block["name"] == "LCD setup" and "card" not in trip_block


def test_a_trip_whose_name_is_no_card_ignores_proposed_plans(store, cards):
    events, _ = store
    plan_id = booked(events)
    apply(record(t(9, 10, 0), t(9, 16, 0), purpose={"name": "Dog walk", "destination": None}), store, cards)
    blocks = {e["id"]: e for e in events.get_events(DAY)}
    assert len(blocks) == 2 and blocks[plan_id]["start_time"] is None


def test_a_renamed_trip_keeps_the_plan_it_merged_with(store, cards):
    events, _ = store
    plan_id = booked(events)
    rec = apply(record(t(9, 10, 0), t(9, 16, 0), purpose=LCD), store, cards)
    rec["purpose"] = {"name": "Errands", "destination": None}      # no card: only the overlap is left
    apply(rec, store, cards)
    [e] = events.get_events(DAY)
    assert e["id"] == plan_id and rec["merged"]["trip"]["event_id"] == plan_id


def test_the_trip_worker_hands_its_cards_to_the_writer(store, cards):
    from types import SimpleNamespace

    from src.services.location import pipeline

    events, run_tool = store
    plan_id = booked(events)
    deps = SimpleNamespace(run_tool=run_tool, events=events, tz=TZ, vault=None, cards=cards)
    pipeline._apply(record(t(9, 10, 0), t(9, 16, 0), purpose=LCD), deps, [])
    [e] = events.get_events(DAY)
    assert e["id"] == plan_id
