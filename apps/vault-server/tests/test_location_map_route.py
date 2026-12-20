"""GET /locations/trips/{id}/map.png and its per-version cache (trip card spec §5.3-5.4), on synthetic tracks."""

from __future__ import annotations

import datetime as dt

import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routes import locations as route
from src.auth import verify_api_key
from src.services.location import card
from src.services.location.mapimg import roads as roads_mod
from src.services.location.model import Stop, Trip
from src.services.location.records import TripRecords, new_record
from src.services.location_store import append_point
from tests.location_fixtures import TZ, Track, at, t
from tests.test_location_mapimg_render import grid, make_db

TRIP = "ab12cd34"


def seed(tmp_path, version=0):
    tr = Track(t(1, 9, 0), 0, 0).walk_to(240, 0).stay(6).walk_to(240, 120)
    fixes = tr.fixes
    for f in fixes:
        append_point(tmp_path, {"source": "telegram", "kind": "live", "ts": f.ts, "lat": f.lat,
                                "lng": f.lng, "accuracy_m": 10.0}, TZ)
    mid = fixes[len(fixes) // 2]
    stop = Stop("s1", mid.ts, fixes[len(fixes) // 2 + 4].ts, mid.lat, mid.lng, 5.0, 100.0)
    trip = Trip(TRIP, "home", fixes[0].ts, "location", [stop], [], fixes[-1].ts, "location")
    rec = new_record(trip)
    rec["version"] = version
    records = TripRecords(tmp_path)
    records.save(rec)
    return records


@pytest.fixture
def env(monkeypatch, tmp_path):
    maps = tmp_path / "mapdir"
    maps.mkdir()
    make_db(roads_mod.roads_path(maps), grid())
    monkeypatch.setattr(route.settings, "location_data_path", tmp_path)
    monkeypatch.setattr(route.settings, "location_map_path", maps)
    monkeypatch.setattr(route.settings, "location_awareness", "on")
    monkeypatch.setattr(route.settings, "vault_timezone", TZ)
    records = seed(tmp_path)
    from src.services.events_service import EventsService
    deps = SimpleNamespace(records=records, raw_dir=tmp_path / "raw", map_index=None, tz=TZ,
                           places_path=tmp_path / "places.json", events=EventsService(events_path=tmp_path / "events"),
                           now=lambda: dt.datetime(2026, 11, 2, tzinfo=dt.timezone.utc))
    monkeypatch.setattr(route, "_runtime", lambda: SimpleNamespace(deps=deps))
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[verify_api_key] = lambda: None
    return SimpleNamespace(client=TestClient(app), tmp=tmp_path, records=records, maps=maps)


def count_renders(monkeypatch):
    from src.services.location.mapimg import route as mr
    calls = []
    real = mr.render_trip

    def spy(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(mr, "render_trip", spy)
    return calls


def test_map_png_served_and_cached(env, monkeypatch):
    calls = count_renders(monkeypatch)
    r = env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    r2 = env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert r2.content == r.content and len(calls) == 1
    [f] = list((env.tmp / "maps").glob(f"{TRIP}-0-*-trip-all-light.png"))
    assert len(f.name.split("-")[2]) == 8


def test_stop_view_renders(env):
    r = env.client.get(f"/locations/trips/{TRIP}/map.png?view=stop&stop=s1&theme=dark")
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    assert len(list((env.tmp / "maps").glob(f"{TRIP}-0-*-stop-s1-dark.png"))) == 1


def test_new_version_renders_again_and_drops_old_file(env, monkeypatch):
    calls = count_renders(monkeypatch)
    env.client.get(f"/locations/trips/{TRIP}/map.png")
    rec = env.records.get(TRIP)
    rec["version"] = 1
    env.records.save(rec)
    env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert len(calls) == 2
    names = sorted(p.name for p in (env.tmp / "maps").glob("*.png"))
    assert len(names) == 1 and names[0].startswith(f"{TRIP}-1-")


def test_open_trip_gaining_points_renders_again(env, monkeypatch):
    calls = count_renders(monkeypatch)
    rec = env.records.get(TRIP)
    rec["trip"]["back_at"] = None
    env.records.save(rec)
    env.client.get(f"/locations/trips/{TRIP}/map.png")
    env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert len(calls) == 1
    fx = Track(t(1, 9, 20), 240, 120).stay(1).fixes
    for f in fx:
        append_point(env.tmp, {"source": "telegram", "kind": "live", "ts": f.ts, "lat": f.lat,
                               "lng": f.lng, "accuracy_m": 10.0}, TZ)
    env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert len(calls) == 2
    assert len(list((env.tmp / "maps").glob("*.png"))) == 1


def test_renamed_trip_renders_again_same_content_once(env, monkeypatch):
    calls = count_renders(monkeypatch)
    env.client.get(f"/locations/trips/{TRIP}/map.png")
    env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert len(calls) == 1
    rec = env.records.get(TRIP)
    rec["purpose"] = {"name": "Errand"}
    env.records.save(rec)
    env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert len(calls) == 2
    assert len(list((env.tmp / "maps").glob("*.png"))) == 1


def test_cache_one_file_per_key_and_stale_tmp_cleaned(tmp_path):
    from src.services.location.mapimg.cache import cached
    stale = tmp_path / f".{TRIP}-0-a-trip-all-light.png.1.1.tmp"
    stale.write_bytes(b"x")
    import os, time
    os.utime(stale, (time.time() - 7200,) * 2)
    cached(tmp_path, TRIP, 0, "trip", None, "light", lambda: b"a", fp="aaaaaaaa")
    cached(tmp_path, TRIP, 0, "trip", None, "dark", lambda: b"d", fp="aaaaaaaa")
    cached(tmp_path, TRIP, 0, "trip", None, "light", lambda: b"b", fp="bbbbbbbb")
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        f"{TRIP}-0-aaaaaaaa-trip-all-dark.png", f"{TRIP}-0-bbbbbbbb-trip-all-light.png"]


def test_other_value_error_is_a_500_not_a_404(env, monkeypatch):
    from src.services.location.mapimg import route as mr
    monkeypatch.setattr(mr, "render_trip", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    assert env.client.get(f"/locations/trips/{TRIP}/map.png").status_code == 500


def test_unknown_stop_404(env):
    r = env.client.get(f"/locations/trips/{TRIP}/map.png?view=stop&stop=nope")
    assert r.status_code == 404 and r.json()["detail"] == "No such stop"
    assert env.client.get(f"/locations/trips/{TRIP}/map.png?view=stop").status_code == 404
    assert env.client.get("/locations/trips/00000000/map.png").status_code == 404


def test_bad_view_or_theme_422(env):
    assert env.client.get(f"/locations/trips/{TRIP}/map.png?view=x").status_code == 422
    assert env.client.get(f"/locations/trips/{TRIP}/map.png?theme=x").status_code == 422


def test_no_roads_table_404(env):
    roads_mod.roads_path(env.maps).unlink()
    r = env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert r.status_code == 404 and r.json()["detail"] == "No map yet"


def test_awareness_off_404(env, monkeypatch):
    monkeypatch.setattr(route.settings, "location_awareness", "off")
    monkeypatch.setattr(route, "_runtime", lambda: None)
    r = env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert r.status_code == 404 and "off" in r.json()["detail"]


def test_response_and_logs_carry_no_coordinates(env, monkeypatch, caplog):
    from src.services.location.mapimg import route as mr

    def boom(*a, **k):
        raise RuntimeError("at 32.0123, 34.0456")
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(mr, "render_trip", boom)
    r = env.client.get(f"/locations/trips/{TRIP}/map.png")
    assert r.status_code == 500
    lat, lng = at(0, 0)
    for text in (r.text, caplog.text):
        assert "32.0" not in text and "34.0" not in text and str(round(lat, 2)) not in text


def test_near_places_letters_named_places_only(monkeypatch):
    def mk(name, group="place", lat=32.1, lng=34.1):
        return SimpleNamespace(name=name, group=group, lat=lat, lng=lng)
    found = [mk("One"), mk(None), mk("Addr", group="address"), mk("Two"), mk("Nolat", lat=None),
             mk("Three"), mk("Four"), mk("Five"), mk("Six")]
    seen = {}

    def fake(index, lat, lng, spread, radius_m=None):
        seen.update(spread=spread, radius=radius_m)
        return found
    monkeypatch.setattr(card, "map_near", fake)
    out = card.near_places(SimpleNamespace(map_index="x"), SimpleNamespace(lat=1.0, lng=2.0))
    assert [(a, b) for a, b, *_ in out] == [("A", "One"), ("B", "Two"), ("C", "Three"), ("D", "Four"), ("E", "Five")]
    assert seen == {"spread": 20, "radius": 90}


def test_stop_image_rerenders_when_the_pins_change(env, monkeypatch):
    from src.services.location.mapimg import route as mr
    calls = []
    real = mr.render_stop

    def spy(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(mr, "render_stop", spy)
    pins = [[("A", "One", 32.0, 34.0)]]
    monkeypatch.setattr(card, "near_places", lambda d, s: pins[0])
    url = f"/locations/trips/{TRIP}/map.png?view=stop&stop=s1"
    env.client.get(url)
    env.client.get(url)
    assert len(calls) == 1
    pins[0] = [("A", "Other", 32.0, 34.0)]
    env.client.get(url)
    assert len(calls) == 2


def test_has_map_agrees_with_the_route_on_one_good_point(env, monkeypatch):
    from src.services.location.card import card
    rt = route._runtime()
    import datetime as dt
    from src import config
    monkeypatch.setattr(config.settings, "location_map_path", env.maps)
    rt.deps.now = lambda: dt.datetime(2026, 11, 2, tzinfo=dt.timezone.utc)
    rec = env.records.get(TRIP)
    assert card(rec, rt.deps)["has_map"] is True
    assert env.client.get(f"/locations/trips/{TRIP}/map.png").status_code == 200
    # keep exactly one good point: the rest are made inaccurate
    import json
    for f in (env.tmp / "raw").glob("*.jsonl"):
        rows = [json.loads(x) for x in f.read_text().splitlines()]
        for i, r in enumerate(rows):
            if i:
                r["accuracy_m"] = 80.0
        f.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert card(rec, rt.deps)["has_map"] is False
    assert env.client.get(f"/locations/trips/{TRIP}/map.png").status_code == 404
