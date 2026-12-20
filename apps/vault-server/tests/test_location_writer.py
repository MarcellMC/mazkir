"""Trips spec §4.2, §4.3, §6.5: trips become proposed blocks, merged with yours."""

from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock

import pytest

from src.services.agent_service import AgentService
from src.services.approval import resolve_state
from src.services.events_service import EventsService
from src.services.fast_lane.places import Place
from src.services.location.model import Leg, Stop, Trip
from src.services.location.records import new_record
from src.services.location.writer import apply_blocks, plan_blocks
from tests.location_fixtures import TZ, t


@pytest.fixture
def store(tmp_path):
    events = EventsService(events_path=tmp_path / "events")
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(), calendar=None,
                         events=events, media_path=tmp_path / "media")
    return events, agent.run_tool


def stop(sid, start, end, from_home=300.0, place_id=None):
    return Stop(sid, start, end, 32.0, 34.0, 8.0, from_home, place_id)


def record(left, back, stops=(), legs=None, purpose=None, named=None, distance=1100.0, tid="1a2b3c4d"):
    legs = legs or [Leg(left, back, distance, "walk")]
    trip = Trip(tid, "home", left, "location", list(stops), legs, back, "location" if back else None,
                distance, 500.0)
    rec = new_record(trip)
    rec["purpose"] = purpose
    for s in stops:
        rec["stops"][s.id] = {"status": "unnamed", "name": None, "place": None, "options": [], "asked_at": None}
    for sid, (name, place) in (named or {}).items():
        rec["stops"][sid].update({"status": "named", "name": name, "place": place})
    return rec


def apply(rec, store, places=()):
    events, run_tool = store
    return apply_blocks(rec, plan_blocks(rec, list(places)), run_tool=run_tool, events=events, tz=TZ)


WALK = {"name": "Dog walk", "destination": None, "source": "guess"}


def test_unnamed_stops_get_no_block():
    stops = [stop("s1", t(8, 7, 40), t(8, 7, 46)), stop("s2", t(8, 8, 30), t(8, 8, 36)),
             stop("s3", t(8, 9, 10), t(8, 9, 14))]
    rec = record(t(8, 7, 20), t(8, 10, 10), stops, purpose=WALK)
    specs = plan_blocks(rec, [])
    assert [(s.part, s.name) for s in specs] == [("trip", "Dog walk")]


def test_named_stop_inside_an_activity_overlaps_it():
    stops = [stop("s1", t(9, 8, 0), t(9, 8, 4)), stop("s2", t(9, 8, 10), t(9, 8, 25))]
    rec = record(t(9, 7, 50), t(9, 9, 0), stops, purpose={"name": "Walk with Dana", "destination": None},
                 named={"s2": ("Coffee at Gan Meir", "Gan Meir")})
    specs = plan_blocks(rec, [])
    assert [s.part for s in specs] == ["trip", "stop:s2"]
    assert specs[0].start < specs[1].start < specs[1].end < specs[0].end
    assert specs[1].place_text == "Gan Meir"


def test_travel_trip_becomes_legs_and_stops():           # 7 Nov morning
    s1 = stop("s1", t(7, 8, 4), t(7, 9, 14), 1750, place_id="gan-meir")
    legs = [Leg(t(7, 7, 54), t(7, 8, 4), 1750, "walk"), Leg(t(7, 9, 14), t(7, 9, 50), 1750, "walk")]
    rec = record(t(7, 7, 54), t(7, 9, 50), [s1], legs, {"name": "Coffee at Gan Meir", "destination": "Gan Meir"},
                 named={"s1": ("Café at Gan Meir", "Gan Meir")})
    specs = plan_blocks(rec, [Place("gan-meir", "Gan Meir")])
    assert [s.name for s in specs] == ["Walk to Gan Meir", "Café at Gan Meir", "Walk home"]
    assert specs[1].place_id == "gan-meir"
    assert [s.part for s in specs] == ["leg:start-s1", "stop:s1", "leg:s1-home"]


def test_unnamed_stops_never_split_a_leg():
    s1 = stop("s1", t(6, 19, 50), t(6, 19, 55))
    s2 = stop("s2", t(6, 20, 10), None, 2400)
    rec = record(t(6, 19, 36), None, [s1, s2], [Leg(t(6, 19, 36), t(6, 20, 10), 2400, "vehicle")],
                 {"name": "Alex's birthday", "destination": "Alex's"}, named={"s2": ("Alex's birthday", "Alex's")})
    assert [s.name for s in plan_blocks(rec, [])] == ["Drive to Alex's", "Alex's birthday"]


def test_short_leg_folds_into_the_shop():                # 9 Nov 20:29
    s1 = stop("s1", t(9, 20, 29), t(9, 20, 32), 48)
    legs = [Leg(t(9, 20, 28), t(9, 20, 29), 50, "walk"), Leg(t(9, 20, 32), t(9, 20, 33), 50, "walk")]
    rec = record(t(9, 20, 28), t(9, 20, 33), [s1], legs, {"name": "Convenience store", "destination": "Convenience store"})
    specs = plan_blocks(rec, [])
    assert [s.name for s in specs] == ["Convenience store"]
    assert (specs[0].start, specs[0].end) == (t(9, 20, 28), t(9, 20, 33))


def test_unknown_trips_are_named_trip():
    assert plan_blocks(record(t(9, 18, 2), None), [])[0].name == "Trip"
    assert plan_blocks(record(t(9, 18, 2), t(9, 18, 40)), [])[0].name == "Trip 1.1 km"
    assert plan_blocks(record(t(9, 18, 2), t(9, 18, 40), distance=350), [])[0].name == "Trip 350 m"


def test_trip_block_is_a_pending_proposal(store):
    events, _ = store
    rec = apply(record(t(9, 20, 0), t(9, 20, 13), purpose=WALK), store)
    [e] = events.get_events("2026-11-09")
    assert e["proposed"] is True and e["trip"] == {"id": "1a2b3c4d", "part": "trip"}
    assert resolve_state(e) == "pending" and e["name"] == "Dog walk"
    assert e["start_time"] == "2026-11-09T20:00:00" and e["end_time"] == "2026-11-09T20:13:00"
    assert rec["blocks"]["trip"] == {"date": "2026-11-09", "event_id": e["id"]}


def test_an_ongoing_trip_is_an_open_block_then_closes(store):
    events, _ = store
    rec = apply(record(t(9, 20, 0), None), store)
    assert events.get_events("2026-11-09")[0]["end_time"] is None
    rec["trip"]["back_at"] = t(9, 20, 13).isoformat()
    rec["purpose"] = WALK
    apply(rec, store)
    [e] = events.get_events("2026-11-09")
    assert e["end_time"] == "2026-11-09T20:13:00" and e["name"] == "Dog walk" and e["user_set"] == {}


def test_apply_twice_writes_once(store):
    events, _ = store
    rec = record(t(9, 20, 0), t(9, 20, 13), purpose=WALK)
    apply(rec, store)
    apply(rec, store)
    assert len(events.get_events("2026-11-09")) == 1


def test_completes_your_block_and_keeps_your_name(store):    # "Dog walk 10:24" with no end
    events, _ = store
    events.create_event(date="2026-11-06", name="Dog walk", start_time="2026-11-06T10:24:00")
    rec = apply(record(t(6, 10, 24), t(6, 10, 38), purpose={"name": "Walk", "destination": None}), store)
    [e] = events.get_events("2026-11-06")
    assert e["name"] == "Dog walk" and e["end_time"] == "2026-11-06T10:38:00"
    assert e["start_time"] == "2026-11-06T10:24:00" and e["end_precision"] == "location"
    assert rec["merged"]["trip"]["filled"] == {"end_time": None} and "trip" not in rec["blocks"]


def test_message_time_inferred_start_is_replaced(store):
    events, _ = store
    events.create_event(date="2026-11-06", name="Dog walk", start_time="2026-11-06T10:35:00",
                        fields={"start_precision": "inferred"})
    apply(record(t(6, 10, 24), t(6, 10, 38), purpose=WALK), store)
    [e] = events.get_events("2026-11-06")
    assert e["start_time"] == "2026-11-06T10:24:00" and e["start_precision"] == "location"


def test_big_disagreement_is_reported_not_written(store):
    events, _ = store
    events.create_event(date="2026-11-06", name="Dog walk", start_time="2026-11-06T09:45:00",
                        end_time="2026-11-06T10:20:00")
    rec = apply(record(t(6, 9, 45), t(6, 10, 38), purpose=WALK), store)
    [e] = events.get_events("2026-11-06")
    assert rec["merged"]["trip"]["disagree"] == {"field": "end_time", "location_value": "10:38"}
    assert e["end_time"] == "2026-11-06T10:20:00"


def _written_at(events, day, event_id, when):
    events.update_event(date=day, event_id=event_id, updates={"created_at": when})


def test_a_plan_takes_the_times_location_saw(store):                       # band practice, 2 Dec
    events, _ = store
    e = events.create_event(date="2026-11-06", name="Dog walk", start_time="2026-11-06T09:00:00",
                            end_time="2026-11-06T10:00:00")
    _written_at(events, "2026-11-06", e["id"], "2026-11-04T15:13:48+02:00")          # scheduled two days ahead
    rec = apply(record(t(6, 9, 20), t(6, 10, 40), purpose=WALK), store)
    [block] = events.get_events("2026-11-06")
    assert block["start_time"].startswith("2026-11-06T09:20") and block["end_time"].startswith("2026-11-06T10:40")
    assert rec["merged"]["trip"]["disagree"] is None
    assert set(rec["merged"]["trip"]["filled"]) == {"start_time", "end_time"}     # waits for ✓, restorable on ✕


def test_a_block_logged_after_the_fact_keeps_your_times(store):
    events, _ = store
    e = events.create_event(date="2026-11-06", name="Dog walk", start_time="2026-11-06T09:45:00",
                            end_time="2026-11-06T10:20:00")
    _written_at(events, "2026-11-06", e["id"], "2026-11-06T10:30:00+02:00")
    rec = apply(record(t(6, 9, 45), t(6, 10, 38), purpose=WALK), store)
    assert rec["merged"]["trip"]["disagree"] == {"field": "end_time", "location_value": "10:38"}


def test_a_guessed_destination_keeps_the_trip_one_block():                  # 2 Dec: one trip, stops inside
    stops = [stop("s1", t(7, 8, 0), t(7, 8, 20))]
    rec = record(t(7, 7, 54), t(7, 8, 30), stops, purpose={"name": "Dog walk", "destination": "Dog park",
                                                           "source": "guess"}, named={"s1": ("Dog park", "Dog park")})
    assert [s.part for s in plan_blocks(rec, [])] == ["trip", "stop:s1"]


def test_a_short_stated_block_does_not_swallow_a_trip(store):             # I-11
    events, _ = store
    events.create_event(date="2026-11-06", name="Phone call", start_time="2026-11-06T10:00:00",
                        end_time="2026-11-06T10:10:00")
    rec = apply(record(t(6, 10, 0), t(6, 10, 40), purpose=WALK), store)
    assert rec["merged"] == {} and sorted(e["name"] for e in events.get_events("2026-11-06")) == ["Dog walk", "Phone call"]


def test_your_later_block_absorbs_the_trip_block(store):     # the reverse direction
    events, _ = store
    rec = apply(record(t(9, 10, 20), None, purpose=WALK), store)
    events.create_event(date="2026-11-09", name="Dog walk", start_time="2026-11-09T10:25:00")
    rec["trip"]["back_at"] = t(9, 10, 50).isoformat()
    apply(rec, store)
    [e] = events.get_events("2026-11-09")
    assert e["name"] == "Dog walk" and e.get("proposed") is not True and e["end_time"] == "2026-11-09T10:50:00"


def test_pinned_fields_are_not_overwritten(store):           # Review Focus 4
    events, _ = store
    rec = apply(record(t(9, 10, 20), None, purpose=WALK), store)
    eid = rec["blocks"]["trip"]["event_id"]
    events.update_event(date="2026-11-09", event_id=eid, updates={"start_time": "2026-11-09T10:15:00"},
                        user_set_fields=["start_time"])
    rec["trip"]["back_at"] = t(9, 10, 50).isoformat()
    apply(rec, store)
    e = events.get_events("2026-11-09")[0]
    assert e["start_time"] == "2026-11-09T10:15:00" and e["end_time"] == "2026-11-09T10:50:00"


def test_a_dismissed_block_is_left_alone(store):
    events, _ = store
    rec = apply(record(t(9, 10, 20), None, purpose=WALK), store)
    eid = rec["blocks"]["trip"]["event_id"]
    events.update_event(date="2026-11-09", event_id=eid, updates={"state": "dismissed"})
    rec["trip"]["back_at"] = t(9, 10, 50).isoformat()
    apply(rec, store)
    [e] = events.get_events("2026-11-09")
    assert e["end_time"] is None and e["state"] == "dismissed"


def test_parts_no_longer_planned_are_removed(store):
    events, _ = store
    s1 = stop("s1", t(7, 8, 4), t(7, 9, 14), 1750)
    legs = [Leg(t(7, 7, 54), t(7, 8, 4), 1750, "walk"), Leg(t(7, 9, 14), t(7, 9, 50), 1750, "walk")]
    rec = apply(record(t(7, 7, 54), t(7, 9, 50), [s1], legs), store)
    assert list(rec["blocks"]) == ["trip"]
    rec["purpose"] = {"name": "Coffee at Gan Meir", "destination": "Gan Meir"}
    rec["stops"]["s1"].update({"status": "named", "name": "Café at Gan Meir", "place": "Gan Meir"})
    rec = apply(rec, store)
    assert sorted(rec["blocks"]) == ["leg:s1-home", "leg:start-s1", "stop:s1"]
    assert sorted(e["name"] for e in events.get_events("2026-11-07")) == ["Café at Gan Meir", "Walk home", "Walk to Gan Meir"]


def test_cross_midnight_block_is_split(store):
    events, _ = store
    s1 = stop("s1", t(6, 20, 10), None, 2400)
    rec = record(t(6, 19, 36), None, [s1], [Leg(t(6, 19, 36), t(6, 20, 10), 2400, "vehicle")],
                 {"name": "Alex's birthday", "destination": "Alex's"}, named={"s1": ("Alex's birthday", "Alex's")})
    rec = apply(rec, store)
    s1_end = t(7, 7, 54)
    rec["trip"]["stops"][0]["end"] = s1_end.isoformat()
    rec = apply(rec, store)
    first = [e for e in events.get_events("2026-11-06") if e["name"] == "Alex's birthday"]
    second = [e for e in events.get_events("2026-11-07") if e["name"] == "Alex's birthday"]
    assert len(first) == 1 and len(second) == 1
    assert first[0]["logical_id"] and first[0]["logical_id"] == second[0]["logical_id"]


def test_a_rejected_merge_is_not_filled_again(store):
    events, _ = store
    events.create_event(date="2026-11-06", name="Dog walk", start_time="2026-11-06T10:24:00")
    rec = apply(record(t(6, 10, 24), t(6, 10, 38), purpose=WALK), store)
    eid = rec["merged"]["trip"]["event_id"]
    events.update_event(date="2026-11-06", event_id=eid, updates={"end_time": None})
    rec["merged"]["trip"]["rejected"] = True
    apply(rec, store)
    assert events.get_events("2026-11-06")[0]["end_time"] is None


# --- final review fixes --------------------------------------------------------

def test_filling_your_block_waits_for_approval_before_google(store):      # I-1
    events, run_tool = store
    seen = []

    def spy(name, params):
        seen.append((name, params))
        return run_tool(name, params)

    events.create_event(date="2026-11-06", name="Dog walk", start_time="2026-11-06T10:24:00")
    rec = record(t(6, 10, 24), t(6, 10, 38), purpose=WALK)
    apply_blocks(rec, plan_blocks(rec, []), run_tool=spy, events=events, tz=TZ)
    [(name, params)] = [s for s in seen if s[0] == "update_event"]
    assert params["_fast"]["defer_calendar_sync"] is True and params["_fast"]["inferred"] is True


def test_the_previous_precision_is_kept_for_undo(store):                 # I-2
    events, _ = store
    events.create_event(date="2026-11-06", name="Dog walk", start_time="2026-11-06T10:35:00",
                        fields={"start_precision": "inferred"})
    rec = apply(record(t(6, 10, 24), t(6, 10, 38), purpose=WALK), store)
    m = rec["merged"]["trip"]
    assert m["filled"] == {"start_time": "2026-11-06T10:35:00", "end_time": None}
    assert m["filled_precision"] == {"start_precision": "inferred", "end_precision": None}


def _bar_trip(purpose=None):
    rec = record(t(9, 23, 40), t(10, 0, 25), purpose=purpose, distance=900)
    return rec


def test_a_split_trip_block_is_renamed(store):                          # I-6a
    events, _ = store
    rec = apply(_bar_trip(), store)
    assert len(rec["blocks"]["trip"]["fragments"]) == 2
    rec["purpose"] = WALK
    apply(rec, store)
    names = [e["name"] for d in ("2026-11-09", "2026-11-10") for e in events.get_events(d)]
    assert names == ["Dog walk", "Dog walk"]


def test_an_approved_open_block_still_gets_its_end(store):               # I-6b
    events, _ = store
    s1 = stop("s1", t(6, 20, 10), None, 2400)
    rec = record(t(6, 19, 36), None, [s1], [Leg(t(6, 19, 36), t(6, 20, 10), 2400, "vehicle")],
                 {"name": "Alex's birthday", "destination": "Alex's"}, named={"s1": ("Alex's birthday", "Alex's")})
    rec = apply(rec, store)
    eid = rec["blocks"]["stop:s1"]["event_id"]
    events.update_event(date="2026-11-06", event_id=eid, updates={"state": "approved"})
    rec["trip"]["stops"][0]["end"] = t(7, 7, 54).isoformat()
    apply(rec, store)
    e = next(e for e in events.get_events("2026-11-06") if e["id"] == eid)
    assert e["end_time"] == "2026-11-07T07:54:00"


def test_a_pinned_pending_block_is_never_recreated(store):               # I-6e
    events, _ = store
    rec = apply(_bar_trip(WALK), store)
    first = rec["blocks"]["trip"]["fragments"][0]
    events.update_event(date=first["date"], event_id=first["event_id"], updates={"name": "Night walk"},
                        user_set_fields=["name"])
    rec["trip"]["back_at"] = t(10, 0, 40).isoformat()
    apply(rec, store)
    e = next(e for e in events.get_events(first["date"]) if e["id"] == first["event_id"])
    assert e["name"] == "Night walk"
    last = [e for e in events.get_events("2026-11-10")]
    assert last and last[0]["end_time"] == "2026-11-10T00:40:00"


def test_a_pinned_part_dropped_from_the_plan_is_kept(store):             # I-6e
    events, _ = store
    s1 = stop("s1", t(9, 8, 0), t(9, 8, 20))
    rec = apply(record(t(9, 7, 50), t(9, 9, 0), [s1], purpose={"name": "Walk", "destination": None},
                       named={"s1": ("Coffee", None)}), store)
    ref = rec["blocks"]["stop:s1"]
    events.update_event(date=ref["date"], event_id=ref["event_id"], updates={"name": "Espresso"},
                        user_set_fields=["name"])
    rec["stops"]["s1"]["status"] = "unnamed"
    apply(rec, store)
    assert "Espresso" in [e["name"] for e in events.get_events("2026-11-09")]


# --- legs only while moving (spec §6) ------------------------------------------

TRAVEL = {"name": "Coffee", "destination": "Gan Meir", "source": "answer"}


def _three_stops(s2_end):
    return [stop("s1", t(7, 8, 4), t(7, 8, 20), 900), stop("s2", t(7, 8, 30), s2_end, 1200),
            stop("s3", t(7, 9, 20), t(7, 9, 40), 1700)]


def test_long_unnamed_stop_ends_a_leg():
    stops = _three_stops(t(7, 8, 50))
    rec = record(t(7, 7, 54), t(7, 10, 0), stops, purpose=TRAVEL,
                 named={"s1": ("Café", "Gan Meir"), "s3": ("Bakery", "Bakery")})
    specs = {s.part: s for s in plan_blocks(rec, [])}
    assert specs["leg:s1-s2"].end == stops[1].start
    assert specs["leg:s2-s3"].start == stops[1].end
    assert not any(s.start < stops[1].end and (s.end or s.start) > stops[1].start for s in specs.values())


def test_short_unnamed_stop_stays_in_leg():
    stops = _three_stops(t(7, 8, 35))
    rec = record(t(7, 7, 54), t(7, 10, 0), stops, purpose=TRAVEL,
                 named={"s1": ("Café", "Gan Meir"), "s3": ("Bakery", "Bakery")})
    parts = [s.part for s in plan_blocks(rec, [])]
    assert parts == ["leg:start-s1", "stop:s1", "leg:s1-s3", "stop:s3", "leg:s3-home"]


def test_activity_trip_keeps_unnamed_stops_inside():
    stops = _three_stops(t(7, 8, 50))
    rec = record(t(7, 7, 54), t(7, 10, 0), stops, purpose=WALK)
    assert [s.part for s in plan_blocks(rec, [])] == ["trip"]


def test_old_leg_keys_are_rekeyed(store):
    events, _ = store
    stops = [stop("s1", t(7, 8, 4), t(7, 8, 20), 900), stop("s3", t(7, 9, 20), t(7, 9, 40), 1700)]
    rec = record(t(7, 7, 54), t(7, 10, 0), stops, purpose=TRAVEL,
                 named={"s1": ("Café", "Gan Meir"), "s3": ("Bakery", "Bakery")})
    leg = events.create_event(date="2026-11-07", name="Walk to Bakery", start_time="2026-11-07T08:20:00",
                              end_time="2026-11-07T09:20:00", fields={"proposed": True, "state": "approved"})
    rec["blocks"] = {"leg:2": {"date": "2026-11-07", "event_id": leg["id"]}}
    rec = apply(rec, store)
    assert rec["blocks"]["leg:s1-s3"]["event_id"] == leg["id"]
    assert "leg:2" not in rec["blocks"]
    assert len([e for e in events.get_events("2026-11-07") if e["name"].startswith("Walk to Bakery")]) == 1


def test_photos_survive_recreate(store):
    events, _ = store
    s1 = stop("s1", t(6, 20, 10), None, 2400)
    rec = record(t(6, 19, 36), None, [s1], [Leg(t(6, 19, 36), t(6, 20, 10), 2400, "vehicle")],
                 {"name": "Alex's birthday", "destination": "Alex's"}, named={"s1": ("Alex's birthday", "Alex's")})
    rec = apply(rec, store)
    eid = rec["blocks"]["stop:s1"]["event_id"]
    events.attach_photo("2026-11-06", eid, "/m/a.jpg")
    rec["trip"]["stops"][0]["end"] = t(7, 7, 54).isoformat()
    rec = apply(rec, store)
    first = [e for e in events.get_events("2026-11-06") if e["name"] == "Alex's birthday"][0]
    assert [p["path"] for p in first.get("photos") or []] == ["/m/a.jpg"]


def test_dismissing_a_proposal_moves_its_photos_to_the_note(tmp_path, monkeypatch):
    import asyncio
    import src.main as main
    from src.api.routes import events as events_route
    events = EventsService(events_path=tmp_path / "events")
    e = events.create_event("2026-01-10", "Walk", "2026-01-10T08:00:00", "2026-01-10T08:20:00")
    events.update_event(date="2026-01-10", event_id=e["id"], updates={"proposed": True})
    events.attach_photo("2026-01-10", e["id"], "/media/2026-01-10/a.jpg")
    vault = MagicMock()
    monkeypatch.setattr(main, "get_events", lambda: events)
    monkeypatch.setattr(main, "get_vault", lambda: vault)

    async def no_sources(date):
        return [], set()

    monkeypatch.setattr(events_route, "_merge_from_sources", no_sources)
    asyncio.run(events_route.set_event_state(dt.date(2026, 1, 10), e["id"],
                                             events_route.SetStateBody(state="dismissed")))
    kwargs = vault.append_to_daily_section.call_args
    assert "![[a.jpg]]" in (kwargs.kwargs.get("content") or kwargs.args[1])
    assert events.get_events("2026-01-10")[0]["photos"] == []


def _leg_with_photo(store, rec, part, start, end):
    events, _ = store
    e = events.create_event(date="2026-11-07", name="Walk", start_time=start, end_time=end)
    events.update_event(date="2026-11-07", event_id=e["id"], updates={"proposed": True})
    events.attach_photo("2026-11-07", e["id"], "/m/a.jpg")
    rec["blocks"] = {part: {"date": "2026-11-07", "event_id": e["id"]}}
    return e


def test_photo_of_a_dropped_leg_moves_to_its_replacement(store):
    events, _ = store
    stops = [stop("s1", t(7, 8, 4), t(7, 8, 20), 900), stop("s2", t(7, 8, 30), t(7, 8, 35), 1200),
             stop("s3", t(7, 9, 20), t(7, 9, 40), 1700)]
    rec = record(t(7, 7, 54), t(7, 10, 0), stops, purpose=TRAVEL,
                 named={"s1": ("Café", "Gan Meir"), "s3": ("Bakery", "Bakery")})
    _leg_with_photo(store, rec, "leg:s1-s2", "2026-11-07T08:20:00", "2026-11-07T08:30:00")
    rec = apply(rec, store)
    new = next(e for e in events.get_events("2026-11-07") if e["id"] == rec["blocks"]["leg:s1-s3"]["event_id"])
    assert [p["path"] for p in new["photos"]] == ["/m/a.jpg"]


def test_photo_with_no_replacement_goes_to_the_note(store):
    events, _ = store
    rec = record(t(7, 7, 54), t(7, 8, 10), purpose=WALK)
    _leg_with_photo(store, rec, "stop:s9", "2026-11-07T15:00:00", "2026-11-07T15:20:00")
    vault = MagicMock()
    events_, run_tool = store
    apply_blocks(rec, plan_blocks(rec, []), run_tool=run_tool, events=events_, tz=TZ, vault=vault)
    assert "![[a.jpg]]" in vault.append_to_daily_section.call_args.kwargs["content"]


# --- your block is what a stop was (6 Dec Sauna, trip activities spec §3) ------

def apply_yours(rec, store, places=()):
    """What the pipeline does: your blocks name the stops they are, then the plan is applied."""
    from src.services.location.writer import name_stops_from_yours

    events, _ = store
    named = name_stops_from_yours(rec, events, TZ)
    return apply(rec, store, places), named


SAUNA_TRIP = {"name": "Sauna", "destination": None, "source": "guess"}


def _sauna_day(store, named=None, name="Sauna", start="21:53", end="22:23"):
    events, _ = store
    mine = events.create_event(date="2026-11-06", name=name, start_time=f"2026-11-06T{start}:00",
                               end_time=f"2026-11-06T{end}:00")
    s1 = stop("s1", t(6, 21, 37), t(6, 22, 57))
    rec = record(t(6, 21, 27), t(6, 23, 9), [s1], purpose=SAUNA_TRIP, named=named)
    return mine, rec


def test_your_block_inside_a_longer_stop_is_that_stop(store):          # 6 Dec
    events, _ = store
    mine, rec = _sauna_day(store, named={"s1": ("Country Club", "Country Club")})
    rec, named = apply_yours(rec, store)
    assert named == ["s1"]
    info = rec["stops"]["s1"]
    assert (info["name"], info["place"], info["status"], info["answered"]) == ("Sauna", "Country Club", "named", True)
    assert info["from_block"] == mine["id"]
    assert rec["merged"]["stop:s1"]["event_id"] == mine["id"] and "stop:s1" not in rec["blocks"]
    assert rec["merged"]["stop:s1"]["disagree"] is None          # a stop is where you were: longer than what you did
    [yours] = [e for e in events.get_events("2026-11-06") if e["id"] == mine["id"]]
    assert (yours["start_time"], yours["end_time"]) == ("2026-11-06T21:53:00", "2026-11-06T22:23:00")
    assert yours["trip"] == {"id": rec["id"], "part": "stop:s1", "merged": True}
    assert "trip" in rec["blocks"]                                # the trip stays, with Sauna inside it


def test_your_block_names_an_unnamed_stop(store):
    _, rec = _sauna_day(store)
    rec, named = apply_yours(rec, store)
    assert named == ["s1"] and rec["stops"]["s1"]["name"] == "Sauna" and rec["stops"]["s1"]["place"] is None
    assert "stop:s1" in rec["merged"]


def test_a_short_block_does_not_take_a_stop(store):                    # a phone call during the sauna
    _, rec = _sauna_day(store, named={"s1": ("Country Club", "Country Club")}, name="Phone call",
                        start="22:00", end="22:10")
    rec, named = apply_yours(rec, store)
    assert named == [] and rec["stops"]["s1"]["name"] == "Country Club" and rec["merged"] == {}


def test_a_block_the_length_of_the_trip_is_the_trip_not_its_stop(store):
    _, rec = _sauna_day(store, named={"s1": ("Country Club", "Country Club")}, name="Dog walk",
                        start="21:27", end="23:09")
    rec, named = apply_yours(rec, store)
    assert named == [] and rec["stops"]["s1"]["name"] == "Country Club"
    assert set(rec["merged"]) == {"trip"}


def test_a_stop_you_named_as_an_activity_keeps_your_answer(store):
    _, rec = _sauna_day(store, named={"s1": ("Coffee", "Cafe Blue")})
    rec["stops"]["s1"]["answered"] = True
    rec, named = apply_yours(rec, store)
    assert named == [] and rec["stops"]["s1"]["name"] == "Coffee"


def test_naming_a_stop_from_your_block_is_idempotent(store):
    _, rec = _sauna_day(store)
    rec, _ = apply_yours(rec, store)
    rec, named = apply_yours(rec, store)
    assert named == [] and rec["stops"]["s1"]["name"] == "Sauna" and "stop:s1" in rec["merged"]
