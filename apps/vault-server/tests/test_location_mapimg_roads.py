"""The roads table: ways for map images, built beside the map index (trip card spec §5.1-5.2)."""

from __future__ import annotations

import datetime as dt
import hashlib
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.services.location import map_update
from src.services.location.map_index import INDEX_VERSION
from src.services.location.map_update import update_map
from src.services.location.mapimg.roads import build_roads, merc, query, roads_path

URL = "https://example.test/region-latest.osm"
NOW = dt.datetime(2026, 11, 14, 12, 0, tzinfo=dt.timezone.utc)

OSM = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6" generator="mazkir-test">
  <node id="1" version="1" lat="10.0000000" lon="20.0000000"/>
  <node id="2" version="1" lat="10.0010000" lon="20.0000000"/>
  <node id="3" version="1" lat="10.0020000" lon="20.0000000"/>
  <node id="4" version="1" lat="10.0030000" lon="20.0000000"/>
  <node id="5" version="1" lat="10.0010000" lon="20.0010000"/>
  <node id="6" version="1" lat="10.0020000" lon="20.0010000"/>
  <node id="7" version="1" lat="10.0000000" lon="20.0010000"/>
  <node id="8" version="1" lat="40.0000000" lon="60.0000000"/>
  <node id="9" version="1" lat="40.0010000" lon="60.0000000"/>
  <way id="11" version="1"><nd ref="1"/><nd ref="2"/>
    <tag k="highway" v="residential"/><tag k="name" v="Alpha Street"/></way>
  <way id="12" version="1"><nd ref="2"/><nd ref="3"/>
    <tag k="highway" v="residential"/><tag k="name" v="Alpha Street"/></way>
  <way id="13" version="1"><nd ref="3"/><nd ref="4"/>
    <tag k="highway" v="residential"/><tag k="name" v="Alpha Street"/></way>
  <way id="14" version="1"><nd ref="2"/><nd ref="5"/>
    <tag k="highway" v="footway"/></way>
  <way id="15" version="1"><nd ref="1"/><nd ref="7"/><nd ref="5"/><nd ref="2"/><nd ref="1"/>
    <tag k="building" v="yes"/></way>
  <way id="16" version="1"><nd ref="8"/><nd ref="9"/>
    <tag k="highway" v="primary"/></way>
  <way id="17" version="1"><nd ref="5"/><nd ref="6"/>
    <tag k="shop" v="kiosk"/></way>
</osm>
"""


@pytest.fixture
def osm(tmp_path) -> Path:
    p = tmp_path / "small.osm"
    p.write_text(OSM, encoding="utf-8")
    return p


def box_around(lat, lng, half_m):
    x, y = merc(lat, lng)
    d = half_m / 6378137.0
    return (x - d, y - d, x + d, y + d)


def test_roads_path(tmp_path):
    assert roads_path(tmp_path) == tmp_path / "ways.sqlite"


def test_build_counts_by_table(tmp_path, osm):
    counts = build_roads(osm, tmp_path / "ways.sqlite")
    assert counts == {"street": 6, "region": 1}      # 3 streets, footway, building, primary; only the primary is also region
    con = sqlite3.connect(tmp_path / "ways.sqlite")
    assert con.execute("SELECT count(*) FROM street_rt").fetchone()[0] == 6


def test_query_returns_ways_in_box(tmp_path, osm):
    db = tmp_path / "ways.sqlite"
    build_roads(osm, db)
    got = query(db, box_around(10.0015, 20.0, 300))
    names = [t.get("name") for t, _, _ in got]
    assert names.count("Alpha Street") == 3
    assert any(t.get("highway") == "footway" for t, _, _ in got)
    assert any("building" in t for t, _, closed in got if closed)
    assert not any(t.get("highway") == "primary" for t, _, _ in got)    # far away
    assert not any("shop" in t for t, _, _ in got)
    t, pts, closed = got[0]
    assert all(isinstance(a, float) and isinstance(b, float) for a, b in pts)


def test_whole_country_not_limited_to_a_box(tmp_path, osm):
    db = tmp_path / "ways.sqlite"
    build_roads(osm, db)
    got = query(db, box_around(40.0005, 60.0, 300))
    assert [t["highway"] for t, _, _ in got] == ["primary"]


def test_query_missing_db_is_empty(tmp_path):
    assert query(tmp_path / "nope.sqlite", (0.0, 0.0, 0.1, 0.1)) == []


def test_detail_drops_minor_roads_on_wide_boxes(tmp_path, osm):
    db = tmp_path / "ways.sqlite"
    build_roads(osm, db)
    city = query(db, box_around(10.0015, 20.0, 4000))       # 8 km wide: "city"
    kinds = {t.get("highway") for t, _, _ in city}
    assert "residential" in kinds and "footway" not in kinds
    assert not any("building" in t for t, _, _ in city)
    region = query(db, box_around(40.0005, 60.0, 20000))    # 40 km wide: "region"
    assert {t.get("highway") for t, _, _ in region} == {"primary"}
    assert query(db, box_around(10.0015, 20.0, 20000)) == []   # no main road there


def test_query_never_writes(tmp_path, osm):
    db = tmp_path / "ways.sqlite"
    build_roads(osm, db)
    db.chmod(0o444)
    try:
        assert query(db, box_around(10.0015, 20.0, 300))
    finally:
        db.chmod(0o644)


def _fetch(url: str, dest: Path):
    data = OSM.encode()
    dest.write_text(f"{hashlib.md5(data).hexdigest()}  x\n") if url.endswith(".md5") else dest.write_bytes(data)
    return "Fri, 13 Nov 2026 23:59:38 GMT"


def test_update_builds_roads_with_index(tmp_path):
    update_map(tmp_path, URL, now=NOW, fetch=_fetch)
    assert (tmp_path / "index.sqlite").exists() and roads_path(tmp_path).exists()
    assert not [p for p in tmp_path.iterdir() if "part" in p.name]
    assert query(roads_path(tmp_path), box_around(10.0015, 20.0, 300))


def test_failed_roads_build_keeps_old_pair(tmp_path, monkeypatch):
    update_map(tmp_path, URL, now=NOW, fetch=_fetch)
    index_before, roads_before = (tmp_path / "index.sqlite").read_bytes(), roads_path(tmp_path).read_bytes()
    monkeypatch.setattr(map_update, "build_roads", MagicMock(side_effect=RuntimeError("disk full")))
    with pytest.raises(RuntimeError):
        update_map(tmp_path, URL, now=NOW, force=True, fetch=_fetch)
    assert (tmp_path / "index.sqlite").read_bytes() == index_before
    assert roads_path(tmp_path).read_bytes() == roads_before
    assert not [p for p in tmp_path.iterdir() if "part" in p.name]


def test_index_version_bump_rebuilds_without_download(tmp_path):
    update_map(tmp_path, URL, now=NOW, fetch=_fetch)
    roads_path(tmp_path).unlink()
    meta = map_update.read_meta(tmp_path)
    (tmp_path / "meta.json").write_text(
        __import__("json").dumps({**meta, "index_version": INDEX_VERSION - 1}))
    calls: list = []
    out = update_map(tmp_path, URL, now=NOW, fetch=lambda u, d: calls.append(u) or _fetch(u, d))
    assert out["action"] == "rebuild" and calls == []
    assert roads_path(tmp_path).exists()


def test_query_on_a_broken_store_logs_the_error_type_only(tmp_path, caplog):
    import logging

    db = tmp_path / "ways.sqlite"
    db.write_bytes(b"not a database at all " * 64)
    box = (*merc(10.0, 20.0), *merc(10.003, 20.001))
    with caplog.at_level(logging.WARNING, logger="src.services.location.mapimg.roads"):
        assert query(db, box) == []
    [rec] = [r for r in caplog.records if r.name == "src.services.location.mapimg.roads"]
    assert rec.levelno == logging.WARNING
    assert "DatabaseError" in rec.getMessage()
    assert "not a database" not in rec.getMessage() and rec.exc_info is None
