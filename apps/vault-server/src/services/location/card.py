"""The trip card: data for a stop's lettered places (trip card spec §5.3, §6)."""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from src.services.approval import resolve_state
from src.services.geo import haversine_m
from src.services.location import activities as act
from src.services.location.edits import trip_of
from src.services.location.map_lookup import map_near
from src.services.location.records import version_of
from src.services.location.writer import fragments

LETTERS = "ABCDE"


def near_places(deps, stop) -> list[tuple[str, str, float, float]]:
    """(letter, label, lat, lng) for the named map places around a stop, at most five, in map order.

    The same list lettered the map's pins and the card's name buttons, so the two agree.
    """
    return [(LETTERS[i], p.name, p.lat, p.lng) for i, p in enumerate(_named_near(deps, stop))]


def _named_near(deps, stop) -> list:
    mapped = map_near(deps.map_index, stop.lat, stop.lng, 20, radius_m=90)
    named = [p for p in mapped if getattr(p, "group", None) == "place" and p.name
             and p.lat is not None and p.lng is not None]
    return named[:5]


def near_place(deps, stop, letter: str):
    """The map place lettered `letter` (A–E, either case) at this stop, as `near_places` letters it; None if there is none."""
    i = LETTERS.find(letter.upper()) if len(letter) == 1 else -1
    named = _named_near(deps, stop) if i >= 0 else []
    return named[i] if i < len(named) else None


def _iso(ts: dt.datetime | None, zone: ZoneInfo) -> str | None:
    return ts.astimezone(zone).isoformat(timespec="seconds") if ts else None


def _aware(value: str, zone: ZoneInfo) -> dt.datetime:
    """An event time as an instant: one stored without an offset is read in the vault's zone."""
    ts = dt.datetime.fromisoformat(value)
    return ts.replace(tzinfo=zone) if ts.tzinfo is None else ts


def _round10(metres: float) -> int:
    return int(round(metres / 10) * 10)


def _block_state(deps, ref: dict[str, Any] | None, cache: dict | None = None) -> tuple[str | None, dict[str, Any]]:
    """(state, event) of a part's block; (None, {}) when it has none or it is gone."""
    if not ref:
        return None, {}
    states, first = [], {}
    for frag in fragments(ref):
        day = frag["date"]
        if cache is None:
            day_events = deps.events.get_events(day)
        else:
            if day not in cache:
                cache[day] = deps.events.get_events(day)
            day_events = cache[day]
        ev = next((e for e in day_events if e.get("id") == frag["event_id"]), None)
        if ev is None:
            continue
        first = first or ev
        states.append(resolve_state(ev))
    if not states:
        return None, {}
    if "dismissed" in states:
        return "dismissed", first
    return ("approved" if set(states) == {"approved"} else "pending"), first


def _part_state(deps, rec: dict[str, Any], key: str, cache: dict) -> tuple[str | None, dict[str, Any]]:
    """(state, event) of a part: its own block, or the block of yours it merged with.

    A stop that is a block of yours (trip activities spec §3) has no block of its
    own: it takes your block's state, pending while location filled something
    into it that waits for ✓, and dismissed once you said ✕ (your block is put back).
    """
    ref = (rec.get("blocks") or {}).get(key)
    if ref is not None and not ref.get("gone"):
        return _block_state(deps, ref, cache)
    m = (rec.get("merged") or {}).get(key)
    if not m:
        return _block_state(deps, ref, cache)
    state, event = _block_state(deps, m, cache)
    if state is None:
        return None, {}
    if m.get("rejected"):
        return "dismissed", event
    if state == "approved" and not m.get("confirmed") and (m.get("filled") or m.get("disagree")):
        return "pending", event
    return state, event


MAP_MIN_POINTS = 2
MAP_MAX_ACCURACY_M = 30


def day_span(trip, zone: ZoneInfo, now: dt.datetime) -> tuple[dt.date, dt.date]:
    return (trip.left_at.astimezone(zone).date(), (trip.back_at or now).astimezone(zone).date())


def map_points(fixes, trip) -> list[tuple]:
    """The trip's usable points, (ts, lat, lng, accuracy): the one rule the map image and `has_map` share.

    Fewer than MAP_MIN_POINTS means the map route answers 404 "No map yet".
    """
    end = trip.back_at
    return [(f.ts, f.lat, f.lng, f.accuracy_m) for f in fixes
            if f.ts >= trip.left_at and (end is None or f.ts <= end)
            and (f.accuracy_m is None or f.accuracy_m <= MAP_MAX_ACCURACY_M)]


def _has_map(deps, trip, fixes=None) -> bool:
    from src.config import settings
    from src.services.location.mapimg.roads import roads_path
    from src.services.location.raw import load_fixes

    if not roads_path(settings.location_map_path).exists():
        return False
    if fixes is None:
        first, last = day_span(trip, ZoneInfo(deps.tz), deps.now())
        fixes = load_fixes(deps.raw_dir.parent, first, last)
    return len(map_points(fixes, trip)) >= MAP_MIN_POINTS


def _can_undo(rec: dict[str, Any], deps, now: dt.datetime) -> bool:
    """Whether ↶ would take back the top edit now: the very check the undo makes, so a refused one is never offered."""
    from src.services.location.card_undo import can_undo

    return can_undo(rec, deps, now)


def _trip_state(deps, rec: dict[str, Any], cache: dict, name: str | None, open_: bool) -> str:
    """The trip's state over ALL its part blocks (its own, legs, stops): a trip with legs has no block of its own.

    Dismissed when every block is (or its own block is); approved when every
    block not dismissed is approved, and the trip is over; otherwise pending
    once it has a name. A trip still out is at most pending: what is left of it
    has no block yet.
    """
    keys = {*(rec.get("blocks") or {}), *(rec.get("merged") or {})}
    states = [_part_state(deps, rec, key, cache)[0] for key in keys]
    states = [s for s in states if s is not None]
    if states and (all(s == "dismissed" for s in states)
                   or _part_state(deps, rec, "trip", cache)[0] == "dismissed"):
        return "dismissed"
    live = [s for s in states if s != "dismissed"]
    if live and all(s == "approved" for s in live) and not open_:
        return "approved"
    return "pending" if name else "asked"


def card(rec: dict[str, Any], deps, fixes=None) -> dict[str, Any]:
    """The trip as the card draws it. No position of any kind: places carry a letter, a label and a distance."""
    zone = ZoneInfo(deps.tz)
    trip = trip_of(rec)
    now = deps.now()
    cache: dict = {}
    horizon = trip.back_at or now
    blocks = rec.get("blocks") or {}
    purpose = rec.get("purpose") or {}
    stops_info = rec.get("stops") or {}
    own = act.trip_activity(purpose)
    parts: list[tuple[dt.datetime, dict[str, Any]]] = []

    for stop in trip.stops:
        info = stops_info.get(stop.id) or {}
        bstate, event = _part_state(deps, rec, f"stop:{stop.id}", cache)
        name = info.get("name") or event.get("name")
        pause = bool(info.get("answered")) and not name and info.get("status") == "unnamed"
        if bstate == "dismissed":
            state = "dismissed"
        elif pause:
            state = "pause"
        elif not name:
            state = "asked"
        else:
            state = bstate or "pending"
        places = [{"letter": letter, "label": label,
                   "distance_m": _round10(haversine_m(stop.lat, stop.lng, lat, lng))}
                  for letter, label, lat, lng in near_places(deps, stop)] if state != "dismissed" else []
        # What you did is the stop's name; where is its detail (trip activities, 2026-12-19).
        place, how = act.place_label(deps, rec, stop)
        options, has_default = (act.stop_options(deps, rec, stop)
                                if state not in ("dismissed", "pause") else ([], False))
        default = options[0] if has_default and options else None
        defaulted = False
        if state == "asked" and default:
            # Your history here names it, pending your ✓; ✓ All right stores it.
            name, state, defaulted = default, "pending", True
        activity = name
        if name and ((place and act.name_key(name) == act.name_key(place)) or act._WENT.match(name)):
            activity = None                      # an answer that named only the place
        elif name and own and act.name_key(name) == act.name_key(own):
            name = activity = None               # the trip's own activity: a place on its route
            if state != "dismissed":
                state = "route"
        elif name and (m := act.AT.match(name)):
            activity = m.group(1).strip()        # "Coffee at Lumen"
        parts.append((stop.start, {
            "id": stop.id, "kind": "stop", "name": name, "state": state,
            "start": _iso(stop.start, zone), "end": _iso(stop.end or horizon, zone),
            "depth": 1, "guesses": options, "places": places, "open": stop.end is None,
            "activity": activity, "place": place, "place_how": how, "default": default, "defaulted": defaulted}))

    for key, ref in blocks.items():
        if not key.startswith("leg:"):
            continue
        bstate, event = _block_state(deps, ref, cache)
        if bstate is None or not event.get("start_time"):
            continue
        start = _aware(event["start_time"], zone)
        end = _aware(event["end_time"], zone) if event.get("end_time") else horizon
        parts.append((start, {
            "id": key, "kind": "leg", "name": event.get("name"), "state": bstate,
            "start": _iso(start, zone), "end": _iso(end, zone), "depth": 1, "guesses": [], "places": [], "open": False}))

    parts += _yours_inside(deps, rec, trip, blocks, stops_info, horizon, zone, {p["name"] for _, p in parts})
    parts.sort(key=lambda p: p[0])
    name = purpose.get("name")
    source = purpose.get("source")
    state = _trip_state(deps, rec, cache, name, trip.back_at is None)
    mode = act.mode_word(rec)
    acts = [p["activity"] for _, p in parts
            if p["kind"] in ("stop", "yours") and p.get("activity") and p["state"] not in ("dismissed", "pause")]
    built = act.sentence(([own] if own else []) + acts) or mode
    if built and source != "answer" and state in ("pending", "asked"):
        # Built from what you did, until you name it yourself or ✓ it (✓ All right stores it).
        name, state = built, "pending"
    distance = trip.distance_m or 0.0
    names = rec.get("name_suggestions") or {}
    return {"id": rec["id"], "version": version_of(rec), "name": name, "state": state,
            "left": _iso(trip.left_at, zone), "back": _iso(trip.back_at, zone),
            "open": trip.back_at is None,
            "km": round(distance / 1000, 1) if distance else None,
            "built": built, "source": source, "mode": mode,
            "suggested": list(names.get("names") or []) if names.get("version") == version_of(rec) else [],
            "parts": [p for _, p in parts], "can_undo": _can_undo(rec, deps, now), "has_map": _has_map(deps, trip, fixes)}


def _yours_inside(deps, rec, trip, blocks, stops_info, horizon, zone, taken) -> list[tuple[dt.datetime, dict[str, Any]]]:
    """Blocks of yours lying at least half inside the trip and matched to nothing: they nest in it."""
    from src.services.location.writer import _user_blocks

    claimed = {f["event_id"] for ref in (rec.get("merged") or {}).values() for f in fragments(ref)}
    claimed |= {f["event_id"] for ref in blocks.values() for f in fragments(ref)}
    claimed |= {i.get("from_block") for i in stops_info.values() if i.get("from_block")}
    lo, hi = trip.left_at, horizon
    out = []
    days = sorted({lo.astimezone(zone).date().isoformat(), hi.astimezone(zone).date().isoformat()})
    for _, e in _user_blocks(deps.events, days, rec["id"], claimed, zone):
        if e.get("id") in claimed or not e.get("start_time") or not e.get("end_time") or e.get("name") in taken:
            continue
        es, ee = _aware(e["start_time"], zone), _aware(e["end_time"], zone)
        span = (ee - es).total_seconds()
        overlap = (min(ee, hi) - max(es, lo)).total_seconds()
        if span <= 0 or overlap < span / 2 or overlap >= max(span, (hi - lo).total_seconds()) / 2:
            continue                             # outside the trip, or it is the trip itself
        out.append((es, {
            "id": f"yours:{e['id']}"[:40], "kind": "yours", "name": e.get("name"), "state": resolve_state(e),
            "start": _iso(es, zone), "end": _iso(ee, zone), "depth": 1, "guesses": [], "places": [],
            "open": False, "activity": e.get("name"), "place": None, "place_how": "at",
            "default": None, "defaulted": False}))
    return out


def day_cards(deps, date: dt.date) -> list[dict[str, Any]]:
    """The cards of one logical day (it starts at the boundary hour), in the order the trips began.

    A trip joined into another is part of that one now, not a trip of its own, so it is left out.
    """
    from src.services.location.view import logical_day

    recs = [r for r in deps.records.all()
            if not r.get("joined_into")
            and logical_day(trip_of(r).left_at, deps.tz, deps.boundary_hour) == date]
    recs.sort(key=lambda r: trip_of(r).left_at)
    fixes = None
    if recs:
        from src.services.location.raw import load_fixes
        zone = ZoneInfo(deps.tz)
        spans = [day_span(trip_of(r), zone, deps.now()) for r in recs]
        fixes = load_fixes(deps.raw_dir.parent, min(a for a, _ in spans), max(b for _, b in spans))
    return [card(r, deps, fixes) for r in recs]
