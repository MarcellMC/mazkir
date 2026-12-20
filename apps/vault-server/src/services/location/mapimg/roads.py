"""The roads table: drawable ways for map images, in a store beside the map index.

One pass over the kept `.osm.pbf` fills two R*Tree tables of ways (tags, points,
closed): `street` holds everything drawable for the whole country, `region`
only main roads, rail, big water and big parks, for long drives. Nothing here
takes a position as input, so the build can run inside the monthly map update
and a map works anywhere. A query is read-only: the map folder is hard-linked
into the sandbox, so nothing may write these files in place.

Boxes are in the projection of `merc`: x = longitude and y = the Mercator
ordinate, both in radians on the unit sphere (multiply by 6378137 for metres).
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from pathlib import Path

log = logging.getLogger(__name__)

ROADS = {"motorway": 9, "trunk": 9, "primary": 8, "secondary": 7, "tertiary": 6, "residential": 4.5,
         "unclassified": 4.5, "living_street": 4, "pedestrian": 4, "service": 2.5,
         "footway": 1.4, "path": 1.4, "cycleway": 1.4, "steps": 1.4,
         "motorway_link": 5, "trunk_link": 5, "primary_link": 5}
MAJOR = {"motorway", "trunk", "primary", "secondary", "motorway_link", "trunk_link", "primary_link"}
DETAIL = {
    "street": None,
    "city": {"motorway", "trunk", "primary", "secondary", "tertiary", "residential", "unclassified",
             "living_street", "pedestrian", "motorway_link", "trunk_link", "primary_link"},
    "region": {"motorway", "trunk", "primary", "secondary", "motorway_link", "trunk_link", "primary_link"},
}
REGION_HW = DETAIL["region"]
_KEYS = ("highway", "building", "landuse", "leisure", "natural", "waterway", "railway", "water")
_DECIMALS = 5          # about 1 m
_BATCH = 20000


def merc(lat: float, lng: float) -> tuple[float, float]:
    return math.radians(lng), math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def inv_merc(x: float, y: float) -> tuple[float, float]:
    return math.degrees(2 * math.atan(math.exp(y)) - math.pi / 2), math.degrees(x)


def box_metres(box) -> float:
    lat_c = inv_merc((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)[0]
    return (box[2] - box[0]) * 6378137 * math.cos(math.radians(lat_c))


def detail_for(box) -> str:
    m = box_metres(box)
    return "street" if m < 4000 else "city" if m < 15000 else "region"


def kind(t: dict, closed: bool) -> str | None:
    if "building" in t and closed:
        return "building"
    if closed and (t.get("leisure") in ("park", "garden", "dog_park", "playground", "pitch", "nature_reserve")
                   or t.get("landuse") in ("grass", "recreation_ground", "forest", "meadow", "village_green", "orchard")
                   or t.get("natural") in ("wood", "scrub", "grassland")):
        return "park"
    if t.get("natural") in ("water", "coastline") or "water" in t or t.get("landuse") == "reservoir" or t.get("waterway"):
        return "water"
    if t.get("highway") in ROADS:
        return "road"
    if t.get("railway") in ("rail", "light_rail", "tram", "subway"):
        return "rail"
    return None


def roads_path(map_dir: Path) -> Path:
    return Path(map_dir) / "ways.sqlite"


def build_roads(pbf: Path, dest: Path) -> dict[str, int]:
    """Build the store at `dest` (replacing a file there) from `pbf`; returns row counts by table."""
    import osmium

    dest = Path(dest)
    dest.unlink(missing_ok=True)
    con = sqlite3.connect(dest)
    try:
        con.execute("PRAGMA journal_mode=OFF")
        con.execute("PRAGMA synchronous=OFF")
        for t in ("street", "region"):
            con.execute(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY, tags TEXT, pts TEXT, closed INT)")
            con.execute(f"CREATE VIRTUAL TABLE {t}_rt USING rtree(id, s, n, w, e)")
        pending: dict[str, tuple[list, list]] = {t: ([], []) for t in ("street", "region")}
        counts = {"street": 0, "region": 0}

        def flush(t: str) -> None:
            rows, boxes = pending[t]
            if rows:
                con.executemany(f"INSERT INTO {t} VALUES (?,?,?,?)", rows)
                con.executemany(f"INSERT INTO {t}_rt VALUES (?,?,?,?,?)", boxes)
                rows.clear(); boxes.clear()

        def add(t: str, nid: int, row: tuple, box: tuple) -> None:
            rows, boxes = pending[t]
            rows.append((nid, *row)); boxes.append((nid, *box))
            counts[t] += 1
            if len(rows) >= _BATCH:
                flush(t)

        fp = (osmium.FileProcessor(str(pbf)).with_locations()
              .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
              .with_filter(osmium.filter.KeyFilter(*_KEYS)))
        nid = 0
        for o in fp:
            try:
                p = [(round(nd.lat, _DECIMALS), round(nd.lon, _DECIMALS)) for nd in o.nodes]
            except osmium.InvalidLocationError:
                continue
            if not p:
                continue
            t = dict(o.tags)
            closed = o.is_closed()
            k = kind(t, closed)
            if k is None:
                continue
            la = [a for a, _ in p]; lo = [b for _, b in p]
            s, n, w, e = min(la), max(la), min(lo), max(lo)
            row = (json.dumps(t, ensure_ascii=False, separators=(",", ":")),
                   json.dumps(p, separators=(",", ":")), int(closed))
            nid += 1
            add("street", nid, row, (s, n, w, e))
            big_water = k == "water" and (n - s) * (e - w) > 1e-5
            if t.get("highway") in REGION_HW or k == "rail" or big_water or (k == "park" and (n - s) * (e - w) > 4e-5):
                nid += 1
                add("region", nid, row, (s, n, w, e))
        flush("street"); flush("region")
        con.commit()
        return counts
    finally:
        con.close()


def query(db: Path, box: tuple[float, float, float, float]) -> list[tuple[dict, list[tuple[float, float]], bool]]:
    """Ways for a Mercator box, at the detail its size calls for; `[]` when there is no store."""
    db = Path(db)
    if not db.exists():
        return []
    det = detail_for(box)
    s, w = inv_merc(box[0], box[1])
    n, e = inv_merc(box[2], box[3])
    table = "region" if det == "region" else "street"
    keep = DETAIL[det]
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute(f"SELECT t.tags, t.pts, t.closed FROM {table} t JOIN {table}_rt r ON r.id=t.id "
                           "WHERE r.n >= ? AND r.s <= ? AND r.e >= ? AND r.w <= ?", (s, n, w, e)).fetchall()
    except sqlite3.Error as exc:
        # The type only: a message could name a path, and the map renders without roads.
        log.warning("roads query failed: %s", type(exc).__name__)
        return []
    finally:
        con.close()
    out = []
    for tags, pts, closed in rows:
        t = json.loads(tags)
        if det != "street" and "building" in t:
            continue
        if "highway" in t and keep is not None and t["highway"] not in keep:
            continue
        out.append((t, [tuple(x) for x in json.loads(pts)], bool(closed)))
    return out
