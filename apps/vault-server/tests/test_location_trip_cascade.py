"""✓/✕ on a trip's own block settles its parts, never a block of yours it merged with (ruling R11).

The failure this fixes: `_merge` stamped a booking of yours with the same
`trip: {id, part}` a trip-written stop carries, so ✕ on the whole trip
(✕ All, ✕ Not right on the card) dismissed the booking with it and moved its
photos to the note.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.api.routes import events as events_route
from src.services.agent_service import AgentService
from src.services.approval import resolve_state
from src.services.cards.index import CardIndex
from src.services.events_service import EventsService
from src.services.location import runtime as runtime_mod
from src.services.location.records import TripRecords
from src.services.location.writer import apply_blocks, fragments, plan_blocks
from src.services.vault_service import VaultService
from tests.location_fixtures import TZ, t
from tests.test_location_writer import record, stop

DAY = "2026-11-09"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MAZKIR_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    vault = VaultService(root, TZ)
    vault.write_file("20-cards/activities/Work with Dani.md", {
        "type": "card", "category": "activity", "name": "Work with Dani", "status": "active",
        "aliases": ["LCD setup"]}, "")
    events = EventsService(events_path=tmp_path / "events")
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(), calendar=None,
                         events=events, media_path=tmp_path / "media")

    main = SimpleNamespace(get_events=lambda: events, get_vault=lambda: vault, get_calendar=lambda: None)
    monkeypatch.setitem(sys.modules, "src.main", main)

    async def no_sources(date):
        return [], set()

    monkeypatch.setattr(events_route, "_merge_from_sources", no_sources)
    monkeypatch.setattr(runtime_mod, "_runtime", None)
    return SimpleNamespace(events=events, run_tool=agent.run_tool, cards=CardIndex(root), vault=vault,
                           tmp=tmp_path, monkeypatch=monkeypatch)


def apply(rec, env):
    return apply_blocks(rec, plan_blocks(rec, []), run_tool=env.run_tool, events=env.events, tz=TZ,
                        cards=env.cards)


def by_id(env, event_id):
    return next(e for e in env.events.get_events(DAY) if e["id"] == event_id)


def settle(env, event_id, state):
    asyncio.run(events_route.set_event_state(dt.date.fromisoformat(DAY), event_id,
                                             events_route.SetStateBody(state=state)))


def booked_trip(env, stop_name="LCD setup"):
    """A trip of its own ("Errands") with a stop named after a booked card, plus the booking it merged with."""
    plan_id = env.events.create_event(date=DAY, name="Work with Dani", start_time=None, end_time=None, proposed=True,
                                      fields={"intent": "plan", "card": "[[Work with Dani]]"})["id"]
    env.events.attach_photo(DAY, plan_id, "00-system/media/2026-11-09/lcd.jpg", "the new panel")
    s1 = stop("s1", t(9, 11, 0), t(9, 15, 0))
    rec = record(t(9, 10, 0), t(9, 16, 0), [s1], purpose={"name": "Errands", "destination": None, "source": "answer"},
                 named={"s1": (stop_name, None)})
    rec = apply(rec, env)
    trip_id = fragments(rec["blocks"]["trip"])[0]["event_id"]
    return rec, plan_id, trip_id


def test_the_merged_booking_is_marked_as_yours(env):
    rec, plan_id, _ = booked_trip(env)
    assert rec["merged"]["stop:s1"]["event_id"] == plan_id
    booking = by_id(env, plan_id)
    assert booking["trip"] == {"id": rec["id"], "part": "stop:s1", "merged": True}
    # Reruns leave the stamp as it is: no rewrite loop on the equality check.
    apply(rec, env)
    assert by_id(env, plan_id)["trip"] == {"id": rec["id"], "part": "stop:s1", "merged": True}


def test_dismissing_the_trip_leaves_your_merged_booking(env):
    rec, plan_id, trip_id = booked_trip(env)
    assert resolve_state(by_id(env, plan_id)) == "pending"
    settle(env, trip_id, "dismissed")
    assert by_id(env, trip_id)["state"] == "dismissed"
    booking = by_id(env, plan_id)
    assert booking.get("state") != "dismissed" and resolve_state(booking) == "pending"
    assert [p["path"] for p in booking["photos"]] == ["00-system/media/2026-11-09/lcd.jpg"]


def test_approving_the_trip_approves_your_merged_booking(env):
    rec, plan_id, trip_id = booked_trip(env)
    settle(env, trip_id, "approved")
    assert resolve_state(by_id(env, trip_id)) == "approved"
    assert resolve_state(by_id(env, plan_id)) == "approved"


def test_a_stamp_written_before_the_marker_is_known_by_the_trip_record(env):
    """A booking stamped before this fix carries no marker: the record's merges say it is yours."""
    rec, plan_id, trip_id = booked_trip(env)
    env.events.update_event(date=DAY, event_id=plan_id, updates={"trip": {"id": rec["id"], "part": "stop:s1"}})
    records = TripRecords(env.tmp / "loc")
    records.save(rec)
    env.monkeypatch.setattr(runtime_mod, "_runtime", SimpleNamespace(deps=SimpleNamespace(records=records)))
    settle(env, trip_id, "dismissed")
    assert resolve_state(by_id(env, plan_id)) == "pending"
    assert by_id(env, plan_id)["photos"]


def test_a_trip_written_stop_is_still_dismissed_with_the_trip(env):
    rec, plan_id, trip_id = booked_trip(env, stop_name="Cafe")
    assert rec["merged"] == {}
    stop_id = fragments(rec["blocks"]["stop:s1"])[0]["event_id"]
    settle(env, trip_id, "dismissed")
    assert by_id(env, stop_id)["state"] == "dismissed"
    assert by_id(env, plan_id).get("state") is None and "trip" not in by_id(env, plan_id)
