"""The trip card's edit route (trip card spec §4.2-4.3): edits by code, addressed by part and version.

Synthetic tracks only. Every test runs write tools, so each sets MAZKIR_AUDIT_LOG_PATH to a tmp file;
there is no Google (the calendar is None) and no model: the Claude client raises if anything calls it.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routes import events as events_route
from src.api.routes import locations as route
from src.auth import verify_api_key
from src.services import claude_service
from src.services.approval import resolve_state
from src.services.fast_lane.places import PAUSE_KIND, learn_place, load_places
from src.services.location import card as card_mod
from src.services.location import card_undo
from src.services.location import edits as edits_mod
from src.services.location import runtime as runtime_mod
from src.services.location.edits import trip_of
from src.services.location.pipeline import handle_event
from src.services.location.runtime import LocationRuntime
from src.services.location.tracker import Tracker
from src.services.location.writer import fragments
from tests.location_fixtures import HOME, Track, feed_all, t
from tests.location_pipeline_fixtures import make_deps
from tests.test_location_edits import TRIP, closed_trip, record_points
from tests.test_place_cards import TODAY, attached_cards, place_card_files, raw

COORD = re.compile(r"\d{1,3}\.\d{3,}")


class _Exploding:
    """A Claude client that fails the test if anything reaches for it."""

    def __getattr__(self, name):
        raise AssertionError(f"no model call is allowed here (ClaudeService.{name})")


def _no_model(*_a, **_k):
    raise AssertionError("no model call is allowed here")


def _setup(tmp_path, monkeypatch, deps):
    # A stand-in for src.main, never the real one: importing it configures
    # tracing (a global provider and an exporter), which would send these
    # tests' spans out and break span tests that run after this module.
    main = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "src.main", main)

    monkeypatch.setenv("MAZKIR_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    agent = deps.run_tool.__self__
    agent.claude = _Exploding()
    for name in ("create", "create_router_choice", "create_fast_parse"):
        if hasattr(claude_service.ClaudeService, name):
            monkeypatch.setattr(claude_service.ClaudeService, name, _no_model)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    monkeypatch.setattr(route, "_runtime", lambda: rt)
    monkeypatch.setattr(runtime_mod, "_runtime", rt)
    main.get_agent = lambda: agent
    main.get_events = lambda: deps.events
    main.get_vault = lambda: deps.vault
    main.get_calendar = lambda: None
    monkeypatch.setattr(card_mod, "_has_map", lambda *a, **k: False)

    async def no_sources(date):
        return [], set()

    monkeypatch.setattr(events_route, "_merge_from_sources", no_sources)
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[verify_api_key] = lambda: None
    return TestClient(app), rt


@pytest.fixture
def env(tmp_path, monkeypatch):
    deps, clock = closed_trip(tmp_path)
    client, rt = _setup(tmp_path, monkeypatch, deps)
    return client, deps


@pytest.fixture
def open_env(tmp_path, monkeypatch):
    """A trip still going on: one finished stop, then walking on."""
    deps, clock = make_deps(tmp_path)
    deps.raw_dir = tmp_path / "loc" / "raw"
    track = Track(t(13, 10, 0)).stay(10).walk_to(700).stay(8).walk_to(1400)
    record_points(track, tmp_path)
    for ev in feed_all(Tracker(HOME, [], new_id=lambda: TRIP), track.fixes, flush=False):
        clock["now"] = ev.ts
        handle_event(ev, deps)
    clock["now"] = t(13, 10, 40)
    client, rt = _setup(tmp_path, monkeypatch, deps)
    return client, deps


def edit(client, version, op, part=None, **args):
    body = {"version": version, "op": op}
    if part is not None:
        body["part"] = part
    if args:
        body["args"] = args
    return client.post(f"/locations/trips/{TRIP}/edit", json=body)


def version(deps):
    return int(deps.records.get(TRIP).get("version") or 0)


def part(card, pid):
    return next(p for p in card["parts"] if p["id"] == pid)


def block_state(deps, key):
    ref = deps.records.get(TRIP)["blocks"][key]
    frag = fragments(ref)[0]
    return resolve_state(next(e for e in deps.events.get_events(frag["date"]) if e["id"] == frag["event_id"]))


def audit_rows(tmp_path):
    path = tmp_path / "audit.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# --- edit_trip through the agent's own executor ---------------------------------

def _map_at_s1(monkeypatch, deps, *labels):
    """The map around s1 holds these named places, lettered A, B… in this order."""
    from src.services.location.map_lookup import MapPlace

    stop = trip_of(deps.records.get(TRIP)).stop("s1")
    found = [MapPlace(f"node/{40 + k}", "place", "cafe", label, label, None, 10.0 * (k + 1),
                      lat=stop.lat, lng=stop.lng) for k, label in enumerate(labels)]
    monkeypatch.setattr(card_mod, "map_near", lambda *a, **k: found)


def test_a_map_letter_names_the_stop_and_learns_the_place(env, monkeypatch):
    client, deps = env
    _map_at_s1(monkeypatch, deps, "Corner cafe", "Park kiosk")
    r = edit(client, version(deps), "name_stop", "s1", letter="b")
    assert r.status_code == 200, r.text
    assert part(r.json()["card"], "s1")["name"] == "Park kiosk"
    learned = [p for p in load_places(deps.places_path) if p.name == "Park kiosk"]
    assert [p.osm for p in learned] == ["node/41"]          # the map place it came from


def test_an_unknown_map_letter_is_refused(env, monkeypatch):
    client, deps = env
    _map_at_s1(monkeypatch, deps, "Corner cafe", "Park kiosk")
    before = version(deps)
    r = edit(client, before, "name_stop", "s1", letter="e")
    assert r.status_code == 422 and "not on the map" in r.text
    assert version(deps) == before
    assert not [p for p in load_places(deps.places_path) if p.name in ("Corner cafe", "Park kiosk")]


def test_name_stop_goes_through_run_tool(env, tmp_path):
    client, deps = env
    asked = len(deps.claude.calls)            # the fixture's own stops asked the location model
    r = edit(client, version(deps), "name_stop", "s1", name="Cafe")
    assert r.status_code == 200, r.text
    body = r.json()
    assert part(body["card"], "s1")["name"] == "Cafe"
    assert body["toast"]
    [row] = [x for x in audit_rows(tmp_path) if x["tool"] == "edit_trip"]
    assert row["ok"] is True
    assert len(deps.claude.calls) == asked             # the location model was not asked by the edit


def test_version_bumps_on_each_edit(env):
    client, deps = env
    start = version(deps)
    first = edit(client, start, "name_stop", "s1", name="Cafe").json()["card"]
    assert first["version"] > start and first["version"] == version(deps)
    # addressed by index into the card at that version: #1 is s2
    assert [p["id"] for p in first["parts"]] == ["s1", "s2"]
    second = edit(client, first["version"], "name_stop", "#1", name="Shop").json()["card"]
    assert second["version"] > first["version"] and second["version"] == version(deps)
    assert part(second, "s2")["name"] == "Shop"


def test_stale_version_409_with_current_card(env):
    client, deps = env
    old = version(deps)
    now = edit(client, old, "name_stop", "s1", name="Cafe").json()["card"]["version"]
    r = edit(client, old, "name_stop", "#1", name="Shop")
    assert r.status_code == 409
    body = r.json()
    assert body["toast"] == "That trip changed; here it is now"
    assert body["card"]["version"] == now == version(deps)
    assert part(body["card"], "s2")["name"] is None    # nothing was applied to any part


def test_unknown_part_404(env):
    client, deps = env
    start = version(deps)
    assert edit(client, version(deps), "name_stop", "s9", name="X").status_code == 404
    assert edit(client, version(deps), "name_stop", "#7", name="X").status_code == 404
    assert edit(client, version(deps), "name_stop", "#-1", name="X").status_code in (404, 422)
    assert version(deps) == start


def test_stop_op_on_the_trip_is_refused(env):
    client, deps = env
    start = version(deps)
    assert edit(client, start, "remove_stop", "trip").status_code == 422
    assert version(deps) == start


# --- ✓ ✕ and pause --------------------------------------------------------------

def test_approve_part_sets_block_state(env):
    client, deps = env
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    assert block_state(deps, "stop:s1") == "pending"
    r = edit(client, v, "approve", "s1")
    assert r.status_code == 200, r.text
    assert block_state(deps, "stop:s1") == "approved"
    card = r.json()["card"]
    assert part(card, "s1")["state"] == "approved"
    assert card["version"] > v                         # a block state change bumps the version


def test_approve_trip_settles_its_pending_parts(env):
    client, deps = env
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    r = edit(client, v, "approve", "trip")
    assert r.status_code == 200, r.text
    assert block_state(deps, "trip") == "approved"
    assert block_state(deps, "stop:s1") == "approved"
    assert deps.records.get(TRIP)["confirmed"] is True


def test_approve_open_trip_refused(open_env):
    client, deps = open_env
    assert trip_of(deps.records.get(TRIP)).back_at is None
    start = version(deps)
    r = edit(client, start, "approve", "trip")
    assert r.status_code == 409
    assert r.json()["toast"] == "✓ waits until the trip is over"
    assert r.json()["card"]["open"] is True
    assert version(deps) == start


def test_approve_finished_stop_of_open_trip_allowed(open_env):
    client, deps = open_env
    v = edit(client, version(deps), "name_stop", "s1", name="Kiosk").json()["card"]["version"]
    r = edit(client, v, "approve", "s1")
    assert r.status_code == 200, r.text
    assert block_state(deps, "stop:s1") == "approved"


def test_dismiss_then_restore_block(env):
    client, deps = env
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    r = edit(client, v, "dismiss", "s1")
    assert r.status_code == 200, r.text
    assert part(r.json()["card"], "s1")["state"] == "dismissed"
    v = r.json()["card"]["version"]
    r = edit(client, v, "restore_block", "s1")
    assert r.status_code == 200, r.text
    assert part(r.json()["card"], "s1")["state"] == "pending"
    assert r.json()["card"]["version"] > v


def test_dismiss_with_nothing_to_dismiss_409(env):
    client, deps = env
    r = edit(client, version(deps), "dismiss", "s1")               # unnamed: no block to strike out
    assert r.status_code == 409 and r.json()["card"]


def test_pause_marks_stop_and_remembers_place(env, tmp_path):
    client, deps = env
    before = [p for p in load_places(tmp_path / "places.json") if p.kind == PAUSE_KIND]
    start = version(deps)
    r = edit(client, start, "pause", "s2")
    assert r.status_code == 200, r.text
    assert part(r.json()["card"], "s2")["state"] == "pause"
    assert r.json()["card"]["version"] > start
    after = [p for p in load_places(tmp_path / "places.json") if p.kind == PAUSE_KIND]
    assert len(after) == len(before) + 1


# --- errors ---------------------------------------------------------------------

def test_edit_trip_refusal_is_409_with_its_message(env):
    client, deps = env
    start = version(deps)
    r = edit(client, start, "set_stop_times", "s1", start="10:30", end="10:20")
    assert r.status_code == 409
    assert "end after it starts" in r.json()["toast"]
    assert version(deps) == start


def _logged(rec) -> str:
    """Everything a log record carries: its message, its structured extras and any traceback."""
    text = repr(rec.__dict__)
    if rec.exc_info:
        text += logging.Formatter().formatException(rec.exc_info)
    return text


def test_error_text_has_no_coordinates(env, monkeypatch, caplog):
    client, deps = env
    stop = trip_of(deps.records.get(TRIP)).stops[0]
    lat, lng = stop.lat, stop.lng

    def assert_clean(r):
        assert not COORD.search(r.text)
        assert f"{lat:.4f}" not in r.text and f"{lng:.4f}" not in r.text
        for rec in caplog.records:
            text = _logged(rec)
            assert f"{lat:.4f}" not in text and f"{lng:.4f}" not in text

    def leaky(*a, **k):
        raise ValueError(f"no stop near {lat:.6f}, {lng:.6f}")

    monkeypatch.setattr(edits_mod, "apply_edit", leaky)
    with caplog.at_level(logging.DEBUG):
        r = edit(client, version(deps), "split_stop", "s1", at="10:25")
    assert r.status_code == 409
    assert_clean(r)

    def raising(*a, **k):
        raise RuntimeError(f"crash at {lat:.6f}, {lng:.6f}")

    monkeypatch.setattr(edits_mod, "apply_edit", raising)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        r = edit(client, version(deps), "split_stop", "s1", at="10:25")
    assert r.status_code == 500
    assert_clean(r)
    assert any("RuntimeError" in rec.getMessage() for rec in caplog.records)   # logged by type


def test_agent_unavailable_503(env, monkeypatch):
    client, deps = env
    monkeypatch.setattr(sys.modules["src.main"], "get_agent", lambda: None)
    assert edit(client, version(deps), "name_stop", "s1", name="Cafe").status_code == 503


def test_awareness_off_404(env, monkeypatch):
    client, deps = env
    monkeypatch.setattr(route, "_runtime", lambda: None)
    r = edit(client, version(deps), "name_stop", "s1", name="Cafe")
    assert r.status_code == 404 and "awareness is off" in r.text


def test_bad_body_422(env):
    client, deps = env
    assert edit(client, version(deps), "fly_away", "s1").status_code == 422
    assert client.post(f"/locations/trips/{TRIP}/edit", json={"version": 0, "op": "approve", "x": 1}).status_code == 422
    assert edit(client, version(deps), "name_stop", "s1", ref="m1", name="X").status_code == 422   # no handles from a card


# --- the version is bumped wherever a part's block state changes ------------------

def test_set_event_state_on_a_trip_block_bumps_the_version(env):
    import asyncio
    import datetime as dt

    client, deps = env
    start = version(deps)
    ref = deps.records.get(TRIP)["blocks"]["trip"]
    frag = fragments(ref)[0]
    asyncio.run(events_route.set_event_state(dt.date.fromisoformat(frag["date"]), frag["event_id"],
                                             events_route.SetStateBody(state="dismissed")))
    assert version(deps) > start


# --- fix round 1: every writer of a trip block bumps the version ------------------

def with_legs(client, deps):
    """Name the trip with a destination, so the writer plans legs; returns the card."""
    r = edit(client, version(deps), "name_trip", "trip", name="Errand", destination="Market")
    assert r.status_code == 200, r.text
    card = r.json()["card"]
    assert any(p["kind"] == "leg" for p in card["parts"]), [p["id"] for p in card["parts"]]
    return card


def leg_event(deps, key):
    ref = deps.records.get(TRIP)["blocks"][key]
    frag = fragments(ref)[0]
    return frag["date"], next(e for e in deps.events.get_events(frag["date"]) if e["id"] == frag["event_id"])


def test_agent_update_event_on_a_leg_bumps_and_old_index_409(env):
    import datetime as dt

    client, deps = env
    card = with_legs(client, deps)
    leg = next(p for p in card["parts"] if p["kind"] == "leg")
    day, ev = leg_event(deps, leg["id"])
    agent = deps.run_tool.__self__
    moved = (dt.datetime.fromisoformat(ev["start_time"]) + dt.timedelta(minutes=1)).isoformat()
    # The model's own path (not run_tool): the hook must fire there too.
    out = agent._execute_tool("update_event", {"event_id": ev["id"], "date": day, "start_time": moved},
                              confidence=1.0, action="auto_execute")
    assert out["ok"], out
    assert version(deps) > card["version"]
    r = edit(client, card["version"], "name_stop", "#0", name="Shop")
    assert r.status_code == 409 and r.json()["toast"] == "That trip changed; here it is now"


def test_agent_delete_event_of_a_leg_bumps(env):
    client, deps = env
    card = with_legs(client, deps)
    leg = next(p for p in card["parts"] if p["kind"] == "leg")
    day, ev = leg_event(deps, leg["id"])
    out = deps.run_tool.__self__._execute_tool("delete_event", {"event_id": ev["id"], "date": day},
                                               confidence=1.0, action="auto_execute")
    assert out["ok"], out
    assert out["data"]["trip"] == {"id": TRIP, "part": leg["id"]}
    assert version(deps) > card["version"]


def test_writer_holding_the_lock_bumps_once(tmp_path, monkeypatch):
    """The writer's own block writes (run_tool inside _handle_on) skip the hook: one bump, none lost."""
    from src.services.location import records as records_mod

    deps, clock = make_deps(tmp_path)
    deps.raw_dir = tmp_path / "loc" / "raw"
    track = Track(t(13, 10, 0)).stay(10).walk_to(700).stay(8).walk_to(0).stay(5)
    record_points(track, tmp_path)
    evs = feed_all(Tracker(HOME, [], new_id=lambda: TRIP), track.fixes)
    for ev in evs[:-1]:
        clock["now"] = ev.ts
        handle_event(ev, deps)
    _setup(tmp_path, monkeypatch, deps)                 # the runtime is on: the hook would act
    hook_bumps = []
    real = records_mod.bump_version
    monkeypatch.setattr(records_mod, "bump_version", lambda r, tid: (hook_bumps.append(tid), real(r, tid)))
    writes = len([x for x in audit_rows(tmp_path) if x["tool"] in ("create_event", "update_event")])
    before = version(deps)
    clock["now"] = evs[-1].ts
    handle_event(evs[-1], deps)                         # BACK_HOME: the writer updates the trip block
    assert len([x for x in audit_rows(tmp_path) if x["tool"] in ("create_event", "update_event")]) > writes
    assert hook_bumps == []
    assert version(deps) == before + 1


def test_tracker_stop_bumps_and_old_index_409(tmp_path, monkeypatch):
    deps, clock = make_deps(tmp_path)
    deps.raw_dir = tmp_path / "loc" / "raw"
    track = Track(t(13, 10, 0)).stay(10).walk_to(700).stay(8).walk_to(1400).stay(8)
    record_points(track, tmp_path)
    evs = feed_all(Tracker(HOME, [], new_id=lambda: TRIP), track.fixes, flush=False)
    last_stop = max(i for i, ev in enumerate(evs) if ev.kind == "STOPPED")
    for ev in evs[:last_stop]:
        clock["now"] = ev.ts
        handle_event(ev, deps)
    client, _ = _setup(tmp_path, monkeypatch, deps)
    old = client.get(f"/locations/trips/{TRIP}/card").json()
    clock["now"] = evs[last_stop].ts
    handle_event(evs[last_stop], deps)                  # a new stop: the parts changed
    assert version(deps) > old["version"]
    r = edit(client, old["version"], "name_stop", "#0", name="Kiosk")
    assert r.status_code == 409


def _day_and_id(deps, key="trip"):
    ref = deps.records.get(TRIP)["blocks"][key]
    frag = fragments(ref)[0]
    import datetime as dt
    return dt.date.fromisoformat(frag["date"]), frag["event_id"]


def test_day_patch_bumps(env):
    import asyncio

    client, deps = env
    start = version(deps)
    day, eid = _day_and_id(deps)
    asyncio.run(events_route.patch_event(day, eid, events_route.PatchEventBody(name="Errand")))
    assert version(deps) == start + 1


def test_day_cancel_bumps(env):
    import asyncio

    class FakeCalendar:
        is_initialized = True

        async def cancel_event(self, calendar_id):
            return True

    client, deps = env
    sys.modules["src.main"].get_calendar = lambda: FakeCalendar()
    day, eid = _day_and_id(deps)
    deps.events.update_event(date=day.isoformat(), event_id=eid, updates={"source_ids": {"calendar_id": "g1"}})
    start = version(deps)
    asyncio.run(events_route.cancel_event(day, eid))
    assert version(deps) == start + 1


def test_day_delete_bumps(env):
    import asyncio

    client, deps = env
    start = version(deps)
    day, eid = _day_and_id(deps)
    asyncio.run(events_route.delete_event(day, eid))
    assert version(deps) == start + 1


TRIP2 = "5e6f7a8b"


def test_join_trips_through_the_card(tmp_path, monkeypatch):
    deps, clock = make_deps(tmp_path)
    deps.raw_dir = tmp_path / "loc" / "raw"
    track = (Track(t(13, 10, 0)).stay(10).walk_to(700).stay(8).walk_to(0).stay(15)
             .walk_to(900).stay(8).walk_to(0).stay(5))
    record_points(track, tmp_path)
    ids = iter([TRIP, TRIP2])
    for ev in feed_all(Tracker(HOME, [], new_id=lambda: next(ids)), track.fixes):
        clock["now"] = ev.ts
        handle_event(ev, deps)
    clock["now"] = t(13, 12, 0)
    assert deps.records.get(TRIP2) is not None and deps.records.get(TRIP2)["closed"]
    client, _ = _setup(tmp_path, monkeypatch, deps)
    before = client.get(f"/locations/trips/{TRIP}/card").json()
    r = edit(client, before["version"], "join_trips", other_trip_id=TRIP2)
    assert r.status_code == 200, r.text
    card = r.json()["card"]
    assert card["id"] == TRIP and card["version"] > before["version"]
    assert len([p for p in card["parts"] if p["kind"] == "stop"]) == 2
    assert deps.records.get(TRIP2)["joined_into"] == TRIP
    # the joined trip's card is the trip it joined now
    assert client.get(f"/locations/trips/{TRIP2}/card").status_code == 200


def test_approve_and_dismiss_a_leg(env):
    client, deps = env
    card = with_legs(client, deps)
    legs = [p["id"] for p in card["parts"] if p["kind"] == "leg"]
    assert len(legs) >= 2
    r = edit(client, card["version"], "approve", legs[0])
    assert r.status_code == 200, r.text
    assert block_state(deps, legs[0]) == "approved"
    assert part(r.json()["card"], legs[0])["state"] == "approved"
    r = edit(client, r.json()["card"]["version"], "dismiss", legs[1])
    assert r.status_code == 200, r.text
    assert block_state(deps, legs[1]) == "dismissed"
    assert part(r.json()["card"], legs[1])["state"] == "dismissed"


# --- a trip with no block of its own: legs and stops, or stops only ---------------

def stops_only(client, deps, monkeypatch):
    """Name the trip with a destination while every leg folds away: only the named stop has a block."""
    from src.services.location import writer as writer_mod

    monkeypatch.setattr(writer_mod, "LEG_FOLD_S", 10**6)
    r = edit(client, version(deps), "name_trip", "trip", name="Errand", destination="Market")
    assert r.status_code == 200, r.text
    card = r.json()["card"]
    assert not any(p["kind"] == "leg" for p in card["parts"])
    return card


def _no_trip_block_round(client, deps, card):
    rec = deps.records.get(TRIP)
    blocks = rec["blocks"]
    assert "trip" not in blocks and blocks
    keys = list(blocks)
    # Naming the trip confirmed it already (an answer); clear that, so only the card's ✓ can set it.
    rec["confirmed"] = False
    deps.records.save(rec)

    r = edit(client, card["version"], "dismiss", "trip")                    # ✕ Not right
    assert r.status_code == 200, r.text
    assert r.json()["card"]["state"] == "dismissed"
    assert all(block_state(deps, k) == "dismissed" for k in keys)

    r = edit(client, r.json()["card"]["version"], "restore_block", "trip")  # ↶ on the dismissed trip
    assert r.status_code == 200, r.text
    assert r.json()["card"]["state"] == "pending"
    assert all(block_state(deps, k) == "pending" for k in keys)
    assert not deps.records.get(TRIP).get("confirmed")

    r = edit(client, r.json()["card"]["version"], "approve", "trip")        # ✓ All right
    assert r.status_code == 200, r.text
    assert r.json()["card"]["state"] == "approved"
    assert all(block_state(deps, k) == "approved" for k in keys)
    assert deps.records.get(TRIP)["confirmed"] is True


def test_trip_with_legs_dismiss_restore_approve(env):
    client, deps = env
    _no_trip_block_round(client, deps, with_legs(client, deps))


def test_trip_with_stop_blocks_only_dismiss_restore_approve(env, monkeypatch):
    client, deps = env
    _no_trip_block_round(client, deps, stops_only(client, deps, monkeypatch))


def test_trip_state_approved_once_every_live_part_is(env):
    """A part ✕'d on its own does not hold the trip at pending once the rest is ✓'d."""
    client, deps = env
    card = with_legs(client, deps)
    legs = [p["id"] for p in card["parts"] if p["kind"] == "leg"]
    r = edit(client, card["version"], "dismiss", legs[0])
    assert r.json()["card"]["state"] == "pending"
    v = r.json()["card"]["version"]
    for pid in [p["id"] for p in card["parts"] if p["id"] != legs[0] and p["state"] == "pending"]:
        r = edit(client, v, "approve", pid)
        assert r.status_code == 200, r.text
        v = r.json()["card"]["version"]
    assert r.json()["card"]["state"] == "approved"


def test_approving_one_part_does_not_confirm_the_trip(env):
    client, deps = env
    card = with_legs(client, deps)
    rec = deps.records.get(TRIP)
    rec["confirmed"] = False
    deps.records.save(rec)
    leg = next(p["id"] for p in card["parts"] if p["kind"] == "leg")
    assert edit(client, card["version"], "approve", leg).status_code == 200
    assert not deps.records.get(TRIP).get("confirmed")


# --- end_trip_at (Task 9) -------------------------------------------------------

def test_end_trip_at_through_the_card(env):
    client, deps = env
    start = version(deps)
    r = edit(client, start, "end_trip_at", "#1")                  # s2, addressed by index
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["toast"] == "Trip ended there"
    card = body["card"]
    assert card["version"] > start and card["version"] == version(deps)
    assert [p["id"] for p in card["parts"] if p["kind"] == "stop"] == ["s1"]
    s2_start = deps.records.get(TRIP)["edits"][-1]["end"]
    assert trip_of(deps.records.get(TRIP)).back_at.isoformat() == s2_start
    assert card["open"] is False


def test_end_trip_at_on_the_trip_needs_a_stop(env):
    client, deps = env
    r = edit(client, version(deps), "end_trip_at", "trip")
    assert r.status_code == 422 and r.json()["toast"] == "That needs a stop"


def test_end_trip_at_the_last_stop_of_an_open_trip_409(open_env):
    client, deps = open_env
    start = version(deps)
    r = edit(client, start, "end_trip_at", "s1")
    assert r.status_code == 409
    assert "moved on from stop s1" in r.json()["toast"] and r.json()["card"]["open"] is True
    assert version(deps) == start and not deps.records.get(TRIP).get("edits")


def test_end_trip_at_the_stop_you_are_at_through_the_card(tmp_path, monkeypatch):
    """R18: "I was home from here" on the open trip's current stop closes it; leaving is a new trip."""
    deps, clock = make_deps(tmp_path)
    client, rt = _setup(tmp_path, monkeypatch, deps)
    head = Track(t(13, 10, 0)).stay(10).walk_to(700).stay(10)
    n = len(head.fixes)
    fixes = head.walk_to(1400).stay(10).fixes

    def feed(points):
        for f in points:
            clock["now"] = f.ts
            rt.feed({"kind": "live", "ts": f.ts.isoformat(), "lat": f.lat, "lng": f.lng, "accuracy_m": f.accuracy_m})

    feed(fixes[:n])
    [rec] = deps.records.all()
    trip_id = rec["id"]
    v = int(rec.get("version") or 0)
    r = client.post(f"/locations/trips/{trip_id}/edit", json={"version": v, "op": "end_trip_at", "part": "s1"})
    assert r.status_code == 200, r.text
    card = r.json()["card"]
    assert card["open"] is False and not [p for p in card["parts"] if p["kind"] == "stop"]
    feed(fixes[n:])
    assert len(deps.records.all()) == 2
    assert trip_of(deps.records.get(trip_id)).back_at.isoformat() == deps.records.get(trip_id)["edits"][-1]["end"]


# --- undo (Task 10) ---------------------------------------------------------------

DAY = "2026-11-13"


class FakeCalendar:
    def __init__(self, ok=True):
        self.ok = ok
        self.cancelled: list[str] = []
        self.restored: list[str] = []

    async def cancel_event(self, event_id):
        self.cancelled.append(event_id)
        return self.ok

    async def uncancel_event(self, event_id):
        self.restored.append(event_id)
        return self.ok


@pytest.fixture
def uenv(tmp_path, monkeypatch):
    deps, clock = closed_trip(tmp_path)
    client, rt = _setup(tmp_path, monkeypatch, deps)
    return client, deps, clock


def named(deps, name):
    return [e for e in deps.events.get_events(DAY) if e.get("name") == name]


def undo(client, deps, trip=TRIP):
    v = int(deps.records.get(trip).get("version") or 0)
    return client.post(f"/locations/trips/{trip}/edit", json={"version": v, "op": "undo"})


def card_of(client, trip=TRIP):
    return client.get(f"/locations/trips/{trip}/card").json()


def stop_parts(card):
    return [p["id"] for p in card["parts"] if p["kind"] == "stop"]


def test_undo_name_stop(uenv):
    client, deps, _ = uenv
    start = version(deps)
    card = edit(client, start, "name_stop", "s1", name="Cafe").json()["card"]
    assert card["can_undo"] is True and named(deps, "Cafe")
    r = undo(client, deps)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["toast"] == "Undone"
    assert part(body["card"], "s1")["name"] is None
    assert body["card"]["version"] > card["version"]                # never back to an old version
    assert body["card"]["can_undo"] is False
    assert named(deps, "Cafe") == [] and "stop:s1" not in deps.records.get(TRIP)["blocks"]


def test_undo_merge_restores_both_stops_and_blocks(uenv):
    client, deps, _ = uenv
    deps.calendar = FakeCalendar()
    v = edit(client, version(deps), "name_stop", "s1", name="Market").json()["card"]["version"]
    v = edit(client, v, "name_stop", "s2", name="Bakery").json()["card"]["version"]
    r = edit(client, v, "approve", "s2")
    assert r.status_code == 200, r.text
    [bakery] = named(deps, "Bakery")
    deps.events.update_event(date=DAY, event_id=bakery["id"], updates={"source_ids": {"calendar_id": "g-bakery"}})
    [market] = named(deps, "Market")
    r = edit(client, version(deps), "merge_stops", "s1", stop_ids=["s2"])
    assert r.status_code == 200, r.text
    assert stop_parts(r.json()["card"]) == ["s1"]
    assert resolve_state(named(deps, "Bakery")[0]) == "dismissed" and deps.calendar.cancelled == ["g-bakery"]
    assert named(deps, "Market")[0]["end_time"] != market["end_time"]

    r = undo(client, deps)
    assert r.status_code == 200, r.text
    card = r.json()["card"]
    assert stop_parts(card) == ["s1", "s2"]
    assert part(card, "s2")["name"] == "Bakery" and part(card, "s2")["state"] == "approved"
    [b] = named(deps, "Bakery")
    assert b["id"] == bakery["id"] and resolve_state(b) == "approved"   # the same block, ✓ as it was
    assert deps.calendar.restored == ["g-bakery"]                      # its Google entry un-cancelled
    [m] = named(deps, "Market")
    assert m["id"] == market["id"] and m["end_time"] == market["end_time"]
    assert not deps.records.get(TRIP)["blocks"]["stop:s2"].get("cancelled")


def test_undo_twice_walks_back(uenv):
    client, deps, _ = uenv
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    edit(client, v, "name_stop", "s2", name="Shop")
    card = undo(client, deps).json()["card"]
    assert part(card, "s2")["name"] is None and part(card, "s1")["name"] == "Cafe"
    assert card["can_undo"] is True
    card = undo(client, deps).json()["card"]
    assert part(card, "s1")["name"] is None and card["can_undo"] is False
    assert named(deps, "Cafe") == [] and named(deps, "Shop") == []


def test_undo_empty_409(uenv):
    client, deps, _ = uenv
    start = version(deps)
    r = undo(client, deps)
    assert r.status_code == 409
    assert r.json()["toast"] == "Nothing to undo" and r.json()["card"]["can_undo"] is False
    assert version(deps) == start


def test_undo_after_24h_gone(uenv):
    import datetime as dt

    client, deps, clock = uenv
    edit(client, version(deps), "name_stop", "s1", name="Cafe")
    clock["now"] += dt.timedelta(hours=25)
    assert card_of(client)["can_undo"] is False
    r = undo(client, deps)
    assert r.status_code == 409 and r.json()["toast"] == "Nothing to undo"
    assert named(deps, "Cafe")


def test_approve_is_not_undoable(uenv):
    from src.services.location.pipeline import apply_answer

    client, deps, _ = uenv
    apply_answer(TRIP, "s1", "Cafe", None, deps)                    # a block, made by no card edit
    r = edit(client, version(deps), "approve", "s1")
    assert r.status_code == 200, r.text
    assert r.json()["card"]["can_undo"] is False
    assert undo(client, deps).status_code == 409
    assert resolve_state(named(deps, "Cafe")[0]) == "approved"


def test_undo_refused_when_a_part_it_made_was_approved(uenv):
    client, deps, _ = uenv
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    card = edit(client, v, "approve", "s1").json()["card"]
    assert card["can_undo"] is False                                # ✓ is one-way: never offered
    r = undo(client, deps)
    assert r.status_code == 409 and "stays" in r.json()["toast"]
    assert resolve_state(named(deps, "Cafe")[0]) == "approved"


def test_undo_refused_after_an_agent_edit(uenv):
    client, deps, _ = uenv
    edit(client, version(deps), "name_stop", "s1", name="Cafe")
    edits_mod.apply_edit(TRIP, "name_stop", {"stop_id": "s2", "name": "Shop"}, deps)   # not the card
    assert card_of(client)["can_undo"] is False
    r = undo(client, deps)
    assert r.status_code == 409 and r.json()["toast"] == "That trip changed since that edit; edit it instead"
    assert named(deps, "Cafe") and named(deps, "Shop")


def test_undo_remove_stop_writes_its_block_again(uenv):
    client, deps, _ = uenv
    v = edit(client, version(deps), "name_stop", "s2", name="Bakery").json()["card"]["version"]
    r = edit(client, v, "remove_stop", "s2")
    assert r.status_code == 200, r.text
    assert named(deps, "Bakery") == []                               # a pending guess: deleted
    card = undo(client, deps).json()["card"]
    assert stop_parts(card) == ["s1", "s2"] and part(card, "s2")["name"] == "Bakery"
    [b] = named(deps, "Bakery")                                      # written afresh, not taken as deleted
    assert resolve_state(b) == "pending"
    assert not deps.records.get(TRIP)["blocks"]["stop:s2"].get("gone")


def test_undo_set_stop_times(uenv):
    client, deps, _ = uenv
    before = card_of(client)
    r = edit(client, before["version"], "set_stop_times", "s1", end="10:30")
    assert r.status_code == 200, r.text
    assert part(r.json()["card"], "s1")["end"] != part(before, "s1")["end"]
    card = undo(client, deps).json()["card"]
    assert part(card, "s1")["end"] == part(before, "s1")["end"]
    assert not deps.records.get(TRIP).get("edits")


def test_undo_split_trip_when_other_unchanged(uenv):
    client, deps, _ = uenv
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    [cafe] = named(deps, "Cafe")
    r = edit(client, v, "split_trip", "s1")
    assert r.status_code == 200, r.text
    other = deps.records.get(TRIP)["split_into"]
    assert stop_parts(r.json()["card"]) == ["s1"] and deps.records.get(other) is not None
    r = undo(client, deps)
    assert r.status_code == 200, r.text
    assert stop_parts(r.json()["card"]) == ["s1", "s2"]
    rec = deps.records.get(TRIP)
    assert not rec.get("split_into") and deps.records.get(other) is None
    assert [x["id"] for x in deps.records.all()] == [TRIP]
    [c] = named(deps, "Cafe")
    assert c["id"] == cafe["id"] and c["trip"] == {"id": TRIP, "part": "stop:s1"}
    assert all((e.get("trip") or {}).get("id") != other for e in deps.events.get_events(DAY))


def test_undo_split_trip_refused_when_other_changed(uenv):
    client, deps, _ = uenv
    edit(client, version(deps), "split_trip", "s1")
    other = deps.records.get(TRIP)["split_into"]
    ov = int(deps.records.get(other).get("version") or 0)
    r = client.post(f"/locations/trips/{other}/edit",
                    json={"version": ov, "op": "name_stop", "part": "s2", "args": {"name": "Shop"}})
    assert r.status_code == 200, r.text
    assert card_of(client)["can_undo"] is False
    r = undo(client, deps)
    assert r.status_code == 409
    assert r.json()["toast"] == "Can't take back a split or join yet; use join or split instead"
    assert deps.records.get(other) is not None


def test_undo_join_trips(tmp_path, monkeypatch):
    deps, clock = make_deps(tmp_path)
    deps.raw_dir = tmp_path / "loc" / "raw"
    track = (Track(t(13, 10, 0)).stay(10).walk_to(700).stay(8).walk_to(0).stay(15)
             .walk_to(900).stay(8).walk_to(0).stay(5))
    record_points(track, tmp_path)
    ids = iter([TRIP, TRIP2])
    for ev in feed_all(Tracker(HOME, [], new_id=lambda: next(ids)), track.fixes):
        clock["now"] = ev.ts
        handle_event(ev, deps)
    clock["now"] = t(13, 12, 0)
    client, _ = _setup(tmp_path, monkeypatch, deps)
    r = client.post(f"/locations/trips/{TRIP2}/edit",
                    json={"version": version_of_rec(deps, TRIP2), "op": "name_stop", "part": "s1",
                          "args": {"name": "Kiosk"}})
    assert r.status_code == 200, r.text
    second_before = card_of(client, TRIP2)
    first_before = card_of(client)
    r = edit(client, first_before["version"], "join_trips", other_trip_id=TRIP2)
    assert r.status_code == 200, r.text
    assert deps.records.get(TRIP2)["joined_into"] == TRIP
    r = undo(client, deps)
    assert r.status_code == 200, r.text
    assert stop_parts(r.json()["card"]) == stop_parts(first_before)
    rec2 = deps.records.get(TRIP2)
    assert not rec2.get("joined_into")
    second = card_of(client, TRIP2)
    assert second["id"] == TRIP2 and stop_parts(second) == stop_parts(second_before)
    assert part(second, "s1")["name"] == "Kiosk"
    [kiosk] = named(deps, "Kiosk")
    assert kiosk["trip"]["id"] == TRIP2
    assert card_of(client)["can_undo"] is False                      # the join was TRIP's only edit
    assert second["can_undo"] is True                                # TRIP2's own rename is in reach again
    r = undo(client, deps, TRIP2)
    assert r.status_code == 200, r.text
    assert part(r.json()["card"], "s1")["name"] is None and named(deps, "Kiosk") == []
    assert not any(e.get("op") == "join" for e in deps.records.get(TRIP).get("edits") or [])


def version_of_rec(deps, trip):
    return int(deps.records.get(trip).get("version") or 0)


def _ended_with_an_approved_stop(client, deps, calendar):
    deps.calendar = calendar
    v = edit(client, version(deps), "name_stop", "s2", name="Bakery").json()["card"]["version"]
    assert edit(client, v, "approve", "s2").status_code == 200
    [bakery] = named(deps, "Bakery")
    deps.events.update_event(date=DAY, event_id=bakery["id"], updates={"source_ids": {"calendar_id": "g-bakery"}})
    r = edit(client, version(deps), "end_trip_at", "s2")
    assert r.status_code == 200, r.text
    assert resolve_state(named(deps, "Bakery")[0]) == "dismissed" and calendar.cancelled == ["g-bakery"]
    return bakery


def test_undo_end_trip_at_on_a_closed_trip_restores_its_blocks(uenv):
    client, deps, _ = uenv
    back = card_of(client)["back"]
    calendar = FakeCalendar()
    bakery = _ended_with_an_approved_stop(client, deps, calendar)
    r = undo(client, deps)
    assert r.status_code == 200, r.text
    assert r.json()["toast"] == "Undone"
    card = r.json()["card"]
    assert stop_parts(card) == ["s1", "s2"] and card["back"] == back
    [b] = named(deps, "Bakery")
    assert b["id"] == bakery["id"] and resolve_state(b) == "approved"
    assert calendar.restored == ["g-bakery"]


def test_undo_end_trip_at_when_google_is_unreachable(uenv):
    client, deps, _ = uenv
    calendar = FakeCalendar()
    _ended_with_an_approved_stop(client, deps, calendar)
    calendar.ok = False
    r = undo(client, deps)
    assert r.status_code == 200, r.text
    assert "Google" in r.json()["toast"]
    assert resolve_state(named(deps, "Bakery")[0]) == "approved"     # restored here all the same


def test_undo_end_on_an_open_trip_refused(tmp_path, monkeypatch):
    deps, clock = make_deps(tmp_path)
    client, rt = _setup(tmp_path, monkeypatch, deps)
    fixes = Track(t(13, 10, 0)).stay(10).walk_to(700).stay(10).fixes
    for f in fixes:
        clock["now"] = f.ts
        rt.feed({"kind": "live", "ts": f.ts.isoformat(), "lat": f.lat, "lng": f.lng, "accuracy_m": f.accuracy_m})
    [rec] = deps.records.all()
    r = client.post(f"/locations/trips/{rec['id']}/edit",
                    json={"version": int(rec.get("version") or 0), "op": "end_trip_at", "part": "s1"})
    assert r.status_code == 200, r.text
    assert r.json()["card"]["can_undo"] is False
    r = undo(client, deps, rec["id"])
    assert r.status_code == 409
    assert "handed to the tracker" in r.json()["toast"]
    assert deps.records.get(rec["id"])["closed"] is True


def pause_spots(tmp_path):
    return [p for p in load_places(tmp_path / "places.json") if p.kind == PAUSE_KIND]


def test_undo_pause_removes_the_spot(uenv, tmp_path):
    client, deps, _ = uenv
    before = pause_spots(tmp_path)
    r = edit(client, version(deps), "pause", "s2")
    assert r.status_code == 200 and len(pause_spots(tmp_path)) == len(before) + 1
    r = undo(client, deps)
    assert r.status_code == 200, r.text
    assert part(r.json()["card"], "s2")["state"] != "pause"
    assert pause_spots(tmp_path) == before


def test_undo_pause_keeps_a_spot_another_trip_uses(uenv, tmp_path):
    client, deps, _ = uenv
    edit(client, version(deps), "pause", "s2")
    [spot] = pause_spots(tmp_path)
    other = json.loads(json.dumps(deps.records.get(TRIP)))
    other.update(id="9f8e7d6c", undo=[], edits=[])
    other["trip"]["stops"][0]["place_id"] = spot.id                  # another trip stopped there since
    deps.records.save(other)
    assert undo(client, deps).status_code == 200
    assert [p.id for p in pause_spots(tmp_path)] == [spot.id]


@pytest.fixture
def cards(tmp_path):
    return attached_cards(tmp_path)          # conftest detaches after every test


def _another_trip_stopped_at(deps, place_id):
    other = json.loads(json.dumps(deps.records.get(TRIP)))
    other.update(id="9f8e7d6c", undo=[], edits=[])
    other["trip"]["stops"][0]["place_id"] = place_id
    deps.records.save(other)


def test_undo_drops_the_created_place_card_only(cards, uenv):
    """Memory cards step 3: the place an edit learned goes with its card; an older place card stays."""
    client, deps, _ = uenv
    cafe, _ = learn_place(deps.places_path, "Corner Café", 31.5, 35.5, 10.0)
    _another_trip_stopped_at(deps, cafe.id)
    r = edit(client, version(deps), "name_stop", "s1", name="Fetch", place="Dog park")
    assert r.status_code == 200, r.text
    [park] = [p for p in load_places(deps.places_path) if p.name == "Dog park"]
    assert "Dog park.md" in place_card_files(cards) and park.id in raw(deps.places_path)

    assert undo(client, deps).status_code == 200
    assert park.id not in raw(deps.places_path) and "Dog park.md" not in place_card_files(cards)
    assert cafe.id in raw(deps.places_path) and "Corner Café.md" in place_card_files(cards)
    assert [p.name for p in load_places(deps.places_path) if p.id == cafe.id] == ["Corner Café"]


def test_an_undo_whose_place_drop_fails_is_still_done(cards, uenv, monkeypatch):
    """The undo is saved before its places are dropped: a card-layer error keeps the place, never fails the tap."""
    from src.services.fast_lane import places as places_mod

    client, deps, _ = uenv
    r = edit(client, version(deps), "name_stop", "s1", name="Fetch", place="Dog park")
    assert r.status_code == 200, r.text
    [park] = [p for p in load_places(deps.places_path) if p.name == "Dog park"]

    def broken(path):
        raise RuntimeError("the card store is down")

    monkeypatch.setattr(places_mod, "places_for_write", broken)
    r = undo(client, deps)
    assert r.status_code == 200, r.text
    assert r.json()["toast"] == "Undone"
    assert part(r.json()["card"], "s1")["name"] is None
    assert park.id in raw(deps.places_path) and "Dog park.md" in place_card_files(cards)


def test_dropping_places_keeps_one_a_stop_uses_and_an_edited_card(cards, uenv):
    _, deps, _ = uenv
    cafe, _ = learn_place(deps.places_path, "Corner Café", 31.5, 35.5, 10.0)
    park, _ = learn_place(deps.places_path, "Dog park", 31.6, 35.6, 10.0)
    club, _ = learn_place(deps.places_path, "Sports club", 31.7, 35.7, 10.0)
    cards.store.update("Sports club", set_fields={"aliases": ["the club"]}, today=TODAY)
    _another_trip_stopped_at(deps, cafe.id)
    card_undo._drop_places([cafe.id, park.id, club.id], deps.records.get(TRIP), deps)
    entries = raw(deps.places_path)
    assert cafe.id in entries and park.id not in entries and club.id not in entries
    files = place_card_files(cards)
    assert "Corner Café.md" in files and "Dog park.md" not in files
    assert "Sports club.md" in files                       # edited since: kept, known by name again
    assert [p.card_only for p in load_places(deps.places_path) if p.name == "Sports club"] == [True]


def test_undo_entries_capped_at_20(uenv):
    client, deps, _ = uenv
    for i in range(22):
        edit(client, version(deps), "name_stop", "s1", name=f"Cafe {i}")
    assert len(deps.records.get(TRIP)["undo"]) == 20


def test_undo_snapshot_and_toast_hold_no_coordinates(uenv, caplog):
    client, deps, _ = uenv
    stop = trip_of(deps.records.get(TRIP)).stops[1]
    edit(client, version(deps), "pause", "s2")
    with caplog.at_level(logging.DEBUG):
        r = undo(client, deps)
    assert not COORD.search(r.text)
    for rec in caplog.records:
        text = _logged(rec)
        assert f"{stop.lat:.4f}" not in text and f"{stop.lng:.4f}" not in text


def test_undo_name_after_dismissing_its_block(uenv):
    client, deps, _ = uenv
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    card = edit(client, v, "dismiss", "s1").json()["card"]
    assert card["can_undo"] is True                                  # ✕ is no ✓: the name can still go
    r = undo(client, deps)
    assert r.status_code == 200, r.text
    assert named(deps, "Cafe") == [] and part(r.json()["card"], "s1")["name"] is None


def test_undo_split_of_an_open_trip_refused(open_env):
    """R20: the continuing part went to a new open record the tracker keeps writing; join is the way back."""
    client, deps = open_env
    assert trip_of(deps.records.get(TRIP)).back_at is None
    r = edit(client, version(deps), "split_trip", "s1")
    assert r.status_code == 200, r.text
    assert card_of(client)["can_undo"] is False
    before = deps.records.get(TRIP)
    r = undo(client, deps)
    assert r.status_code == 409
    assert r.json()["toast"] == "Can't take back splitting a trip still going on"
    after = deps.records.get(TRIP)
    assert after.get("split_into") == before.get("split_into") and after.get("undo") == before.get("undo")


def test_undo_refused_once_the_tracker_moved_on(open_env):
    client, deps = open_env
    card = edit(client, version(deps), "name_stop", "s1", name="Kiosk").json()["card"]
    assert card["can_undo"] is True
    with deps.records.lock_for(TRIP):
        rec = deps.records.get(TRIP)
        rec["last_event_ts"] = "2026-11-13T10:41:00+02:00"           # the tracker's next event
        deps.records.save(rec)
    assert card_of(client)["can_undo"] is False
    r = undo(client, deps)
    assert r.status_code == 409 and named(deps, "Kiosk")


def test_undo_stale_version_409(uenv):
    client, deps, _ = uenv
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    r = client.post(f"/locations/trips/{TRIP}/edit", json={"version": v - 1, "op": "undo"})
    assert r.status_code == 409 and r.json()["toast"] == "That trip changed; here it is now"
    assert named(deps, "Cafe")


def test_undo_join_tapped_on_the_later_trip(tmp_path, monkeypatch):
    deps, clock = make_deps(tmp_path)
    deps.raw_dir = tmp_path / "loc" / "raw"
    track = (Track(t(13, 10, 0)).stay(10).walk_to(700).stay(8).walk_to(0).stay(15)
             .walk_to(900).stay(8).walk_to(0).stay(5))
    record_points(track, tmp_path)
    ids = iter([TRIP, TRIP2])
    for ev in feed_all(Tracker(HOME, [], new_id=lambda: next(ids)), track.fixes):
        clock["now"] = ev.ts
        handle_event(ev, deps)
    clock["now"] = t(13, 12, 0)
    client, _ = _setup(tmp_path, monkeypatch, deps)
    r = client.post(f"/locations/trips/{TRIP2}/edit",
                    json={"version": version_of_rec(deps, TRIP2), "op": "join_trips",
                          "args": {"other_trip_id": TRIP}})
    assert r.status_code == 200, r.text
    assert r.json()["card"]["id"] == TRIP and r.json()["card"]["can_undo"] is True
    assert undo(client, deps).status_code == 200
    assert not deps.records.get(TRIP2).get("joined_into")
    assert len(stop_parts(card_of(client))) == 1 and len(stop_parts(card_of(client, TRIP2))) == 1


# --- ✓ All right stores what the card showed (trip activities, 2026-12-19) ------------------------

def test_all_right_stores_the_built_name(env):
    client, deps = env
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    shown = client.get(f"/locations/trips/{TRIP}/card").json()
    assert shown["name"] == "Cafe"
    r = edit(client, v, "approve", "trip")
    assert r.status_code == 200, r.text
    rec = deps.records.get(TRIP)
    assert (rec["purpose"]["name"], rec["purpose"]["source"]) == ("Cafe", "built")
    from tests.test_location_edits import block as stored
    assert stored(deps, rec, "trip")["name"] == "Cafe"
    assert block_state(deps, "trip") == "approved"
    assert r.json()["card"]["name"] == "Cafe"


def test_all_right_names_a_stop_after_its_default(env, monkeypatch):
    client, deps = env
    from src.services.location import activities as act
    real = act.stop_options
    monkeypatch.setattr(act, "stop_options", lambda d, rec, stop: (["Sauna"], True) if stop.id == "s2" else real(d, rec, stop))
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    s2 = part(client.get(f"/locations/trips/{TRIP}/card").json(), "s2")
    assert (s2["name"], s2["defaulted"]) == ("Sauna", True)
    assert edit(client, v, "approve", "trip").status_code == 200
    rec = deps.records.get(TRIP)
    assert rec["stops"]["s2"]["name"] == "Sauna"
    assert rec["purpose"]["name"] == "Cafe and Sauna"
    assert block_state(deps, "stop:s2") == "approved"


def test_a_name_you_gave_is_kept_by_all_right(env):
    client, deps = env
    v = edit(client, version(deps), "name_stop", "s1", name="Cafe").json()["card"]["version"]
    v = edit(client, v, "name_trip", "trip", name="Night out").json()["card"]["version"]
    assert edit(client, v, "approve", "trip").status_code == 200
    purpose = deps.records.get(TRIP)["purpose"]
    assert (purpose["name"], purpose["source"]) == ("Night out", "answer")


def test_an_activity_at_a_stop_names_the_stop_not_the_trip(env):
    client, deps = env
    r = edit(client, version(deps), "name_stop", "s1", name="Sauna", place="Sports club")
    assert r.status_code == 200, r.text
    rec = deps.records.get(TRIP)
    assert (rec["stops"]["s1"]["name"], rec["stops"]["s1"]["place"]) == ("Sauna", "Sports club")
    assert (rec.get("purpose") or {}).get("source") != "stop_answer"
    s1 = part(r.json()["card"], "s1")
    assert (s1["activity"], s1["place"]) == ("Sauna", "Sports club")


def test_a_movement_at_a_stop_is_still_the_trips(env):
    client, deps = env
    edit(client, version(deps), "name_stop", "s1", name="Dog walk", place="Dog park")
    rec = deps.records.get(TRIP)
    assert (rec["purpose"]["name"], rec["purpose"]["source"]) == ("Dog walk", "stop_answer")
    assert rec["stops"]["s1"]["name"] == "Dog park"
