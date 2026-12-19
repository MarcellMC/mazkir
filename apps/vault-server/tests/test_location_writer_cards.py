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


def _trip_into_booked_plan(tmp_path, cards):
    """A trip you named "LCD setup" (an alias of Work with Dani), on a day booked for that job."""
    from src.services.location import pipeline
    from src.services.location.runtime import LocationRuntime
    from tests.location_fixtures import Track
    from tests.location_pipeline_fixtures import make_deps
    from tests.test_location_runtime import points

    deps, _ = make_deps(tmp_path)
    deps.cards = cards
    plan = deps.events.create_event(date="2026-11-13", name="Work with Dani", start_time=None, proposed=True,
                                    fields={"intent": "plan", "card": "[[Work with Dani]]"})["id"]
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(Track(t(13, 7, 40)).stay(10).walk_to(250).walk_to(0).stay(5)):
        rt.feed(p)
    [rec] = deps.records.all()
    with deps.records.lock_for(rec["id"]):
        rec = deps.records.get(rec["id"])
        rec["purpose"] = {"name": "LCD setup", "destination": None, "source": "answer"}
        pipeline._apply(rec, deps, [])
        deps.records.save(rec)
    assert rec["merged"]["trip"]["event_id"] == plan and "trip" not in rec["blocks"]
    rt.render_arrival(rec["id"])
    return deps, rt, rec, plan


def test_ok_on_the_trip_approves_the_booked_plan_it_merged_with(tmp_path, cards):
    deps, rt, rec, plan = _trip_into_booked_plan(tmp_path, cards)
    out = rt.tap(rec["id"], "1", "ok")
    # Through the route's set_event_state, like a trip part: it makes the proposal real (Google, Schedule).
    assert ("2026-11-13", plan, "approved") in out["approvals"]


def test_not_right_on_the_trip_leaves_the_booked_plan_pending(tmp_path, cards):
    deps, rt, rec, plan = _trip_into_booked_plan(tmp_path, cards)
    out = rt.tap(rec["id"], "all", "no")
    assert all(a[1] != plan for a in out["approvals"])
    [e] = [e for e in deps.events.get_events("2026-11-13") if e["id"] == plan]
    assert e["start_time"] is None and e.get("state") is None      # put back as booked, still waiting


def _trip_block(events):
    [e] = [e for e in events.get_events(DAY) if (e.get("trip") or {}).get("part") == "trip"]
    return e


def test_a_purpose_named_later_gives_the_trip_block_its_card(store, cards):
    events, _ = store
    rec = apply(record(t(9, 10, 0), t(9, 16, 0)), store, cards)        # "Trip 1.1 km": no card
    assert "card" not in _trip_block(events)
    rec["purpose"] = {"name": "Work with Dani", "destination": None, "source": "answer"}
    apply(rec, store, cards)
    e = _trip_block(events)
    assert e["name"] == "Work with Dani" and e["card"] == "[[Work with Dani]]"


def test_a_trip_renamed_off_its_card_drops_the_card_it_wrote(store, cards):
    events, _ = store
    rec = apply(record(t(9, 10, 0), t(9, 16, 0), purpose=LCD), store, cards)
    assert _trip_block(events)["card"] == "[[Work with Dani]]"
    rec["purpose"] = {"name": "Errands", "destination": None, "source": "answer"}
    apply(rec, store, cards)
    assert _trip_block(events).get("card") is None
    apply(rec, store, None)                         # no index: nothing about cards is touched
    assert _trip_block(events).get("card") is None


def test_a_card_you_set_on_a_trip_block_is_kept(store, cards):
    events, run_tool = store
    rec = apply(record(t(9, 10, 0), t(9, 16, 0), purpose=LCD), store, cards)
    e = _trip_block(events)
    events.update_event(date=DAY, event_id=e["id"], updates={"card": "[[Work with Avi]]"})   # your link
    rec["purpose"] = {"name": "Work with Dani", "destination": None, "source": "answer"}
    apply(rec, store, cards)
    assert _trip_block(events)["card"] == "[[Work with Avi]]"
    events.update_event(date=DAY, event_id=e["id"], updates={"card": None, "user_set": {"card": True}})
    apply(rec, store, cards)
    assert _trip_block(events).get("card") is None      # pinned, even as "no card"


def test_without_cards_the_trip_ref_is_unchanged(store):
    events, _ = store
    rec = apply(record(t(9, 10, 0), t(9, 16, 0), purpose=LCD), store, None)
    assert set(rec["blocks"]["trip"]) == {"date", "event_id"}
