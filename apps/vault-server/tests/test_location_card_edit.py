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
from src.services.fast_lane.places import PAUSE_KIND, load_places
from src.services.location import card as card_mod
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


def test_error_text_has_no_coordinates(env, monkeypatch, caplog):
    client, deps = env
    lat, lng = trip_of(deps.records.get(TRIP)).stops[0].lat, trip_of(deps.records.get(TRIP)).stops[0].lng

    def leaky(*a, **k):
        raise ValueError(f"no stop near {lat:.6f}, {lng:.6f}")

    monkeypatch.setattr(edits_mod, "apply_edit", leaky)
    with caplog.at_level(logging.DEBUG):
        r = edit(client, version(deps), "split_stop", "s1", at="10:25")
    assert r.status_code == 409
    assert not COORD.search(r.text)
    assert f"{lat:.4f}" not in r.text and f"{lng:.4f}" not in r.text
    for rec in caplog.records:
        line = rec.getMessage()
        assert f"{lat:.4f}" not in line and f"{lng:.4f}" not in line

    def raising(*a, **k):
        raise RuntimeError(f"crash at {lat:.6f}, {lng:.6f}")

    monkeypatch.setattr(edits_mod, "apply_edit", raising)
    r = edit(client, version(deps), "split_stop", "s1", at="10:25")
    assert r.status_code >= 400 and not COORD.search(r.text)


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
