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
    with_runtime(env, rec)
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


# --- ✓/✕ in /day settles the trip's merges, as ✓ All/✕ All does (ruling R12) ---------------

def with_runtime(env, rec):
    """A real trip runtime over the env's store, holding `rec`, and installed as the server's."""
    from src.services.location.runtime import LocationRuntime
    from tests.location_pipeline_fixtures import make_deps

    deps, _ = make_deps(env.tmp / "rt")
    deps.events, deps.run_tool, deps.cards = env.events, env.run_tool, env.cards
    rt = LocationRuntime(env.tmp / "rt" / "loc", deps, synchronous=True)
    deps.records.save(rec)
    env.monkeypatch.setattr(runtime_mod, "_runtime", rt)
    return rt


def count_syncs(env):
    from src.services import calendar_push

    calls = []
    env.monkeypatch.setattr(calendar_push, "sync_block",
                            lambda calendar, events, day, event_id: calls.append((day, event_id)) or {})
    return calls


def test_dismissing_the_trip_in_day_puts_your_booking_back(env):
    rec, plan_id, trip_id = booked_trip(env)
    assert by_id(env, plan_id)["start_time"] == "2026-11-09T11:00:00"      # location filled it
    rt = with_runtime(env, rec)
    settle(env, trip_id, "dismissed")
    booking = by_id(env, plan_id)
    assert booking["start_time"] is None and booking["end_time"] is None
    assert booking.get("state") != "dismissed" and resolve_state(booking) == "pending"
    merge = rt.deps.records.get(rec["id"])["merged"]["stop:s1"]
    assert merge["confirmed"] is True and merge["rejected"] is True
    # The next point reruns the writer: it does not fill the booking again.
    with rt.deps.records.lock_for(rec["id"]):
        again = rt.deps.records.get(rec["id"])
        apply(again, env)
        rt.deps.records.save(again)
    assert by_id(env, plan_id)["start_time"] is None and by_id(env, plan_id)["end_time"] is None
    assert rt.deps.records.get(rec["id"])["merged"]["stop:s1"]["rejected"] is True


def test_approving_the_trip_in_day_confirms_the_merge_and_syncs_your_booking_once(env):
    rec, plan_id, trip_id = booked_trip(env)
    rt = with_runtime(env, rec)
    syncs = count_syncs(env)
    settle(env, trip_id, "approved")
    booking = by_id(env, plan_id)
    assert resolve_state(booking) == "approved"
    assert booking["start_precision"] == "exact" and booking["end_precision"] == "exact"
    assert rt.deps.records.get(rec["id"])["merged"]["stop:s1"]["confirmed"] is True
    assert syncs == [(DAY, plan_id)]


def test_without_the_runtime_dismissing_the_trip_still_spares_your_booking(env):
    rec, plan_id, trip_id = booked_trip(env)
    syncs = count_syncs(env)
    settle(env, trip_id, "dismissed")                  # env leaves the runtime down
    booking = by_id(env, plan_id)
    assert resolve_state(booking) == "pending" and booking["start_time"] == "2026-11-09T11:00:00"
    assert syncs == []


def test_a_merge_settled_before_is_not_touched_again(env):
    rec, plan_id, trip_id = booked_trip(env)
    rec["merged"]["stop:s1"]["confirmed"] = True       # ✓ All kept what location filled, earlier
    rt = with_runtime(env, rec)
    syncs = count_syncs(env)
    settle(env, trip_id, "dismissed")
    assert by_id(env, plan_id)["start_time"] == "2026-11-09T11:00:00"
    assert "rejected" not in rt.deps.records.get(rec["id"])["merged"]["stop:s1"]
    assert syncs == []


@pytest.mark.parametrize("state", ["dismissed", "approved"])
def test_with_the_runtime_a_trip_written_stop_still_follows_the_trip(env, state):
    rec, plan_id, trip_id = booked_trip(env, stop_name="Cafe")
    with_runtime(env, rec)
    stop_id = fragments(rec["blocks"]["stop:s1"])[0]["event_id"]
    settle(env, trip_id, state)
    assert resolve_state(by_id(env, stop_id)) == state


def rerun_writer(env, rt, trip_id):
    """The next point: the writer runs over the stored record, as the worker does."""
    with rt.deps.records.lock_for(trip_id):
        rec = rt.deps.records.get(trip_id)
        apply(rec, env)
        rt.deps.records.save(rec)
    return rec


def tap(env, rt, trip_id, parts, action):
    out = rt.settle_parts(trip_id, parts, action, confirm=False)
    for day, event_id, state in out["approvals"]:
        asyncio.run(events_route.set_event_state(dt.date.fromisoformat(day), event_id,
                                                 events_route.SetStateBody(state=state)))


def test_a_booking_you_approved_on_its_line_survives_a_rerun_and_the_trip_dismissed(env):
    """Review: the writer rebuilt the merge without `confirmed`, so ✕ in /day wiped a booking you had ✓'d."""
    rec, plan_id, trip_id = booked_trip(env)
    rt = with_runtime(env, rec)
    tap(env, rt, rec["id"], ["stop:s1"], "ok")
    assert resolve_state(by_id(env, plan_id)) == "approved"
    again = rerun_writer(env, rt, rec["id"])
    assert again["merged"]["stop:s1"]["confirmed"] is True and again["merged"]["stop:s1"]["event_id"] == plan_id
    settle(env, trip_id, "dismissed")
    booking = by_id(env, plan_id)
    assert booking["start_time"] == "2026-11-09T11:00:00" and booking["end_time"] == "2026-11-09T15:00:00"
    assert resolve_state(booking) == "approved"
    assert "rejected" not in rt.deps.records.get(rec["id"])["merged"]["stop:s1"]


def test_a_booking_you_put_back_on_its_line_stays_back_when_the_trip_is_approved(env):
    rec, plan_id, trip_id = booked_trip(env)
    rt = with_runtime(env, rec)
    tap(env, rt, rec["id"], ["stop:s1"], "no")
    assert by_id(env, plan_id)["start_time"] is None
    rerun_writer(env, rt, rec["id"])
    syncs = count_syncs(env)
    settle(env, trip_id, "approved")
    assert by_id(env, plan_id)["start_time"] is None and by_id(env, plan_id)["end_time"] is None
    assert rt.deps.records.get(rec["id"])["merged"]["stop:s1"]["rejected"] is True
    assert syncs == []


def test_a_failed_push_after_the_cascade_does_not_fail_the_approval(env):
    from src.services import calendar_push

    rec, plan_id, trip_id = booked_trip(env)
    with_runtime(env, rec)

    def boom(*args):
        raise RuntimeError("store unreadable")

    env.monkeypatch.setattr(calendar_push, "sync_block", boom)
    settle(env, trip_id, "approved")                    # no exception reaches the route
    assert resolve_state(by_id(env, trip_id)) == "approved"
    assert resolve_state(by_id(env, plan_id)) == "approved"
