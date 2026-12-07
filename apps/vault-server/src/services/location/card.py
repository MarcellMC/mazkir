"""The trip card: data for a stop's lettered places (trip card spec §5.3, §6)."""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from src.services.approval import resolve_state
from src.services.geo import haversine_m
from src.services.location.edits import trip_of
from src.services.location.map_lookup import map_near
from src.services.location.records import version_of
from src.services.location.writer import fragments

LETTERS = "ABCDE"


def near_places(deps, stop) -> list[tuple[str, str, float, float]]:
    """(letter, label, lat, lng) for the named map places around a stop, at most five, in map order.

    The same list lettered the map's pins and the card's name buttons, so the two agree.
    """
    mapped = map_near(deps.map_index, stop.lat, stop.lng, 20, radius_m=90)
    named = [p for p in mapped if getattr(p, "group", None) == "place" and p.name
             and p.lat is not None and p.lng is not None]
    return [(LETTERS[i], p.name, p.lat, p.lng) for i, p in enumerate(named[:5])]


UNDO_WINDOW = dt.timedelta(hours=24)


def _iso(ts: dt.datetime | None, zone: ZoneInfo) -> str | None:
    return ts.astimezone(zone).isoformat(timespec="seconds") if ts else None


def _round10(metres: float) -> int:
    return int(round(metres / 10) * 10)


def _block_state(deps, ref: dict[str, Any] | None) -> tuple[str | None, dict[str, Any]]:
    """(state, event) of a part's block; (None, {}) when it has none or it is gone."""
    if not ref:
        return None, {}
    states, first = [], {}
    for frag in fragments(ref):
        ev = next((e for e in deps.events.get_events(frag["date"]) if e.get("id") == frag["event_id"]), None)
        if ev is None:
            continue
        first = first or ev
        states.append(resolve_state(ev))
    if not states:
        return None, {}
    if "dismissed" in states:
        return "dismissed", first
    return ("approved" if set(states) == {"approved"} else "pending"), first


def _has_map(deps, trip) -> bool:
    from src.config import settings
    from src.services.location.mapimg.roads import roads_path
    from src.services.location.raw import load_fixes

    if not roads_path(settings.location_map_path).exists():
        return False
    zone = ZoneInfo(deps.tz)
    last = (trip.back_at or deps.now()).astimezone(zone).date()
    fixes = load_fixes(deps.raw_dir.parent, trip.left_at.astimezone(zone).date(), last)
    end = trip.back_at
    n = sum(1 for f in fixes if f.ts >= trip.left_at and (end is None or f.ts <= end)
            and (f.accuracy_m is None or f.accuracy_m <= 30))
    return n >= 2


def _can_undo(rec: dict[str, Any], now: dt.datetime) -> bool:
    for entry in rec.get("undo") or []:
        try:
            at = dt.datetime.fromisoformat(entry["at"])
        except (KeyError, TypeError, ValueError):
            continue
        if at.tzinfo is not None and now - at <= UNDO_WINDOW:
            return True
    return False


def card(rec: dict[str, Any], deps) -> dict[str, Any]:
    """The trip as the card draws it. No position of any kind: places carry a letter, a label and a distance."""
    zone = ZoneInfo(deps.tz)
    trip = trip_of(rec)
    now = deps.now()
    horizon = trip.back_at or now
    blocks = rec.get("blocks") or {}
    purpose = rec.get("purpose") or {}
    stops_info = rec.get("stops") or {}
    parts: list[tuple[dt.datetime, dict[str, Any]]] = []

    for stop in trip.stops:
        info = stops_info.get(stop.id) or {}
        bstate, event = _block_state(deps, blocks.get(f"stop:{stop.id}"))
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
                  for letter, label, lat, lng in near_places(deps, stop)] if state == "asked" else []
        guesses = [o["name"] for o in info.get("options") or [] if isinstance(o, dict) and o.get("name")]
        parts.append((stop.start, {
            "id": stop.id, "kind": "stop", "name": name, "state": state,
            "start": _iso(stop.start, zone), "end": _iso(stop.end or horizon, zone),
            "depth": 1, "guesses": guesses, "places": places}))

    for key, ref in blocks.items():
        if not key.startswith("leg:"):
            continue
        bstate, event = _block_state(deps, ref)
        if bstate is None or not event.get("start_time"):
            continue
        start = dt.datetime.fromisoformat(event["start_time"])
        end = dt.datetime.fromisoformat(event["end_time"]) if event.get("end_time") else horizon
        parts.append((start, {
            "id": key, "kind": "leg", "name": event.get("name"), "state": bstate,
            "start": _iso(start, zone), "end": _iso(end, zone), "depth": 1, "guesses": [], "places": []}))

    parts.sort(key=lambda p: p[0])
    trip_states = {_block_state(deps, ref)[0] for key, ref in blocks.items()
                   if key == "trip" or key.startswith("leg:")} - {None}
    name = purpose.get("name")
    state = "approved" if trip_states == {"approved"} else ("pending" if name else "asked")
    distance = trip.distance_m or 0.0
    return {"id": rec["id"], "version": version_of(rec), "name": name, "state": state,
            "left": _iso(trip.left_at, zone), "back": _iso(trip.back_at, zone),
            "open": trip.back_at is None,
            "km": round(distance / 1000, 1) if distance else None,
            "parts": [p for _, p in parts], "can_undo": _can_undo(rec, now), "has_map": _has_map(deps, trip)}


def day_cards(deps, date: dt.date) -> list[dict[str, Any]]:
    """The cards of one logical day (it starts at the boundary hour), in the order the trips began."""
    from src.services.location.view import logical_day

    recs = [r for r in deps.records.all()
            if logical_day(trip_of(r).left_at, deps.tz, deps.boundary_hour) == date]
    recs.sort(key=lambda r: trip_of(r).left_at)
    return [card(r, deps) for r in recs]
