"""Where the user is now, for the agent (2026-12-13).

The owner's rule: he is at home unless a trip is in progress. On 12 Dec the agent said
it could not see his location while his live share was feeding an open trip, because
nothing it read said a trip was going on. `context_line` puts one line in every turn's
prompt; `where_now` is also what `get_trip` returns as `now`.

Words only: times, stop ids, place names and areas. The last position is registered
under the handle `location:now`, so `find_place(near="location:now")` searches around it.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from src.services.fast_lane.places import load_places
from src.services.location.edits import trip_of
from src.services.location.map_lookup import map_area
from src.services.location.where import describe_where

NOW_HANDLE = "location:now"
STALE_AFTER = dt.timedelta(minutes=30)     # the clock closes a stay after as long without points
PREFIX = "Location (live share): "


def _hm(ts: dt.datetime | None, zone: ZoneInfo) -> str | None:
    return ts.astimezone(zone).isoformat(timespec="minutes") if ts else None


def _back_home_at(deps) -> dt.datetime | None:
    backs = [trip_of(r).back_at for r in deps.records.all() if not r.get("joined_into")]
    return max((b for b in backs if b is not None), default=None)


def where_now(rt, chat_id: int) -> dict[str, Any]:
    """{"where": "home", "since", ...} unless a trip is open, then {"where": "trip", ...}."""
    deps = rt.deps
    zone = ZoneInfo(deps.tz)
    trip_id, fix, last_seen = rt.position()
    rec = deps.records.get(trip_id) if trip_id else None
    if rec is None:
        return {"where": "home", "since": _hm(_back_home_at(deps), zone), "trip_id": None,
                "last_point": _hm(last_seen, zone)}

    trip = trip_of(rec)
    out: dict[str, Any] = {"where": "trip", "trip_id": trip_id,
                           "trip_name": (rec.get("purpose") or {}).get("name"),
                           "left": _hm(trip.left_at, zone), "last_point": _hm(last_seen, zone)}
    stop = trip.stops[-1] if trip.stops and trip.stops[-1].end is None else None
    if stop is not None:
        info = (rec.get("stops") or {}).get(stop.id) or {}
        out["at_stop"] = {"id": stop.id, "since": _hm(stop.start, zone), "name": info.get("name"),
                          "place": info.get("place"), "area": map_area(deps.map_index, stop.lat, stop.lng)}
        return out
    since = trip.stops[-1].end if trip.stops else trip.left_at
    near = None
    if fix is not None:
        words = describe_where(fix.lat, fix.lng, accuracy_m=fix.accuracy_m, at=None, chat_id=chat_id,
                               places=load_places(deps.places_path), map_index=deps.map_index,
                               handles=rt.handles, anchor_key=NOW_HANDLE)
        near = words.removeprefix("where: ")
    out["moving"] = {"since": _hm(since, zone), "near": near, "handle": NOW_HANDLE if fix else None}
    return out


def _clock(iso: str, today: dt.date) -> str:
    ts = dt.datetime.fromisoformat(iso)
    return ts.strftime("%H:%M") if ts.date() == today else ts.strftime("%a %H:%M")


def context_line(rt, chat_id: int) -> str:
    """One line for the prompt: at home (since when), or out on which trip and where in it."""
    deps = rt.deps
    zone = ZoneInfo(deps.tz)
    now_ts = deps.now().astimezone(zone)
    today = now_ts.date()
    now = where_now(rt, chat_id)
    if now["where"] == "home":
        if not now["since"]:
            return PREFIX + "the user is at home."
        return PREFIX + f"the user is at home since {_clock(now['since'], today)} (not on a trip)."

    named = f' ("{now["trip_name"]}")' if now.get("trip_name") else ""
    line = f"the user is out on trip {now['trip_id']}{named}, left home {_clock(now['left'], today)}; "
    if "at_stop" in now:
        s = now["at_stop"]
        what = [w for w in (s.get("place") or s.get("name"), f"in {s['area']}" if s.get("area") else None) if w]
        line += f"now at stop {s['id']} since {_clock(s['since'], today)}" + (f" ({', '.join(what)})" if what else "")
    else:
        m = now["moving"]
        line += f"now moving since {_clock(m['since'], today)}"
        if m.get("near"):
            line += f", last seen {m['near']} (handle {m['handle']})"
    last = now.get("last_point")
    if last and now_ts - dt.datetime.fromisoformat(last) > STALE_AFTER:
        line += f"; live location last seen {_clock(last, today)}"
    return PREFIX + line + ". get_trip has the stops, legs and places."
