"""The trip and stop map renderer (trip card spec §5.1, §5.3a), on a synthetic street grid."""

from __future__ import annotations

import io
import json
import logging
import re
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from src.services.location.mapimg import canvas as canvas_mod
from src.services.location.mapimg.route import _leg_colors, render_stop, render_trip
from tests.location_fixtures import Track, at, t


def make_db(path: Path, ways) -> Path:
    con = sqlite3.connect(path)
    for tb in ("street", "region"):
        con.execute(f"CREATE TABLE {tb} (id INTEGER PRIMARY KEY, tags TEXT, pts TEXT, closed INT)")
        con.execute(f"CREATE VIRTUAL TABLE {tb}_rt USING rtree(id, s, n, w, e)")
    for i, (tags, pts, closed) in enumerate(ways, 1):
        la = [a for a, _ in pts]; lo = [b for _, b in pts]
        con.execute("INSERT INTO street VALUES (?,?,?,?)", (i, json.dumps(tags), json.dumps(pts), int(closed)))
        con.execute("INSERT INTO street_rt VALUES (?,?,?,?,?)", (i, min(la), max(la), min(lo), max(lo)))
    con.commit(); con.close()
    return path


def grid(n_ns=3, n_ew=3, names=True):
    """Named streets: n_ns run north-south, n_ew east-west, 120 m apart, 700 m long."""
    ways = []
    for i in range(n_ns):
        pts = [at(n, i * 120) for n in range(-350, 351, 70)]
        ways.append(({"highway": "residential", **({"name": f"Nord {i} Street"} if names else {})}, pts, False))
    for j in range(n_ew):
        pts = [at(j * 120 - 120, e) for e in range(-350, 351, 70)]
        ways.append(({"highway": "residential", **({"name": f"Ost {j} Avenue"} if names else {})}, pts, False))
    return ways


def walk():
    tr = Track(t(1, 9, 0), 0, 0).walk_to(240, 0).stay(6).walk_to(240, 120)
    return [(f.ts, f.lat, f.lng) if hasattr(f, "ts") else tuple(f) for f in tr.fixes]


def stop_of(points):
    mid = points[len(points) // 2]
    return {"id": "s1", "n": 1, "lat": mid[1], "lng": mid[2],
            "start": mid[0].isoformat(), "end": points[len(points) // 2 + 4][0].isoformat()}


@pytest.fixture
def db(tmp_path):
    return make_db(tmp_path / "ways.sqlite", grid())


def png(b):
    return Image.open(io.BytesIO(b)).convert("RGB")


def test_trip_png_is_1280_square(db):
    pts = walk()
    im = png(render_trip(db, pts, [stop_of(pts)], title="Walk", theme="light"))
    assert im.size == (1280, 1280)


def test_route_pixels_present(db):
    pts = walk()
    im = png(render_trip(db, pts, [], title="Walk", theme="light"))
    c0, c1 = _leg_colors(False)
    lo = [min(a, b) - 12 for a, b in zip(c0, c1)]; hi = [max(a, b) + 12 for a, b in zip(c0, c1)]
    hits = sum(1 for p in im.getdata() if all(lo[k] <= p[k] <= hi[k] for k in range(3)))
    assert hits > 300


def test_trip_map_labels_streets(db):
    pts = walk(); info = {}
    render_trip(db, pts, [], title="Walk", theme="light", info=info)
    assert info["labels"] >= 2


def test_labels_avoid_furniture(db):
    pts = walk(); info = {}
    render_trip(db, pts, [stop_of(pts)], title="A trip", theme="light", info=info)
    assert info["boxes"]
    for name in ("legend", "title"):
        f = info["furniture"][name]
        for b in info["boxes"]:
            assert not (b[0] < f[2] and f[0] < b[2] and b[1] < f[3] and f[1] < b[3])


def test_trip_map_caps_at_14(tmp_path):
    ways = [({"highway": "residential", "name": f"Street {i:02d}"},
             [at(n, i * 25) for n in range(-300, 301, 50)], False) for i in range(30)]
    d = make_db(tmp_path / "w.sqlite", ways)
    tr = Track(t(1, 9, 0), -300, 360).walk_to(300, 360)
    pts = [(f.ts, f.lat, f.lng) if hasattr(f, "ts") else tuple(f) for f in tr.fixes]
    info = {}
    render_trip(d, pts, [], title="Walk", theme="light", info=info)
    assert info["labels"] == 14


def test_stop_map_pins_drawn(db):
    pts = walk(); s = stop_of(pts)
    base = png(render_stop(db, pts, [s], "s1", [], theme="light"))
    lat, lng = at(250, 30)
    pinned = png(render_stop(db, pts, [s], "s1", [("a", "Cafe", lat, lng)], theme="light"))
    teal = lambda im: sum(1 for p in im.getdata() if abs(p[0] - 20) < 6 and abs(p[1] - 110) < 6 and abs(p[2] - 120) < 6)
    assert teal(pinned) > teal(base) + 200


def test_dark_theme_background(db):
    pts = walk()
    im = png(render_trip(db, pts, [], title="Walk", theme="dark"))
    assert sum(im.getpixel((1270, y)) == (24, 27, 33) for y in range(100, 1200, 100)) >= 8


def test_no_coordinates_in_logs(db, monkeypatch, caplog):
    def boom(*a, **k):
        raise ValueError("at 32.00000, 34.00000")
    monkeypatch.setattr(canvas_mod.Canvas, "_street_names", boom)
    pts = walk()
    with caplog.at_level(logging.DEBUG):
        out = render_trip(db, pts, [], title="Walk", theme="light")
    assert out[:4] == b"\x89PNG"
    assert not re.search(r"\d{5,}", caplog.text)
