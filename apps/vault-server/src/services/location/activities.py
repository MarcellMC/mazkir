"""What a stop was, from what you did there before (trip activities spec, "Built from the prototype").

A stop is an activity in a place: its label is what you did, its place a detail. The options at a
stop come from your own history at that place, then from what one usually does at the map's kind
of place. A trip's name is built from its activities. All of it is code reading local files: no
model call (Rename's suggestions, below, are the one exception) and no position leaves here.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections import Counter
from typing import Any
from zoneinfo import ZoneInfo

from src.services.fast_lane.places import load_places
from src.services.geo import haversine_m
from src.services.location.edits import trip_of
from src.services.location.names import _WENT, name_key

logger = logging.getLogger(__name__)

HISTORY_DAYS = 90          # how far back "what you did here before" looks (spec §2, my call)
SAME_PLACE_M = 75          # a past stop this close is the same place
AT_M = 20                  # a map place this close is where you were ("at"), farther it is "near"
MAX_OPTIONS = 3
MAX_IN_NAME = 3            # a built name lists three activities, then "and N more"
PAUSE = {"just a pause", "home", "pause"}
HUMAN = {"manual", "photo"}

# What one usually does at a map kind of place. The model's guesses at a stop name places, not
# activities, so until it is asked for activities this table is the second source of options.
KIND_ACTIVITY = {
    "cafe": ["Coffee"], "bar": ["Drinks"], "pub": ["Drinks"], "restaurant": ["Dinner", "Lunch"],
    "fast_food": ["Food"], "bakery": ["Bakery"], "ice_cream": ["Ice cream"],
    "supermarket": ["Groceries"], "convenience": ["Groceries"], "greengrocer": ["Groceries"],
    "fitness_centre": ["Gym"], "sports_centre": ["Gym", "Swim"], "swimming_pool": ["Swim"],
    "sauna": ["Sauna"], "dog_park": ["Dog walk"], "park": ["Walk"], "pitch": ["Football"],
    "hairdresser": ["Haircut"], "doctors": ["Doctor"], "dentist": ["Dentist"], "pharmacy": ["Pharmacy"],
    "cinema": ["Movie"], "theatre": ["Show"], "marketplace": ["Market"], "veterinary": ["Vet"],
    "pet": ["Pet shop"], "library": ["Reading"], "post_office": ["Post"], "bank": ["Bank"],
}

# An activity that is itself movement: it can be a trip's type, never what you did at a stop.
MOVING = re.compile(r"\b(?:walk|run|ride|bike|cycl\w*|hike|jog)", re.IGNORECASE)
MODE_WORD = {"walk": "Walk", "ride": "Bicycle", "vehicle": "Drive"}
# "Coffee at Lumen": the activity, at its place.
AT = re.compile(r"^(.+?)\s+(?:at|in)\s+(.+)$", re.IGNORECASE)


def trip_activity(purpose: dict | None) -> str | None:
    """The trip's own activity (its type): one you gave, or a guessed one only when it is movement."""
    purpose = purpose or {}
    if purpose.get("activity"):
        return purpose["activity"]           # stored with a built name by ✓ All right
    name, source = purpose.get("name"), purpose.get("source")
    if not name:
        return None
    if source in ("user_block", "stop_answer"):
        return name
    if source in ("guess", "answer", None) and MOVING.search(name):
        return name
    return None


def _aware(value: str | None, zone: ZoneInfo) -> dt.datetime | None:
    if not value:
        return None
    try:
        ts = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts.replace(tzinfo=zone) if ts.tzinfo is None else ts


def _near(deps, stop) -> list:
    """The named map places around a stop, nearest first (the card's lettered list); [] without a map."""
    from src.services.location.card import _named_near

    try:
        return _named_near(deps, stop)
    except Exception as exc:          # no map index, a locked file: no places, never an error
        logger.debug("map lookup failed: %s", type(exc).__name__)
        return []


def _place_names(deps) -> dict[str, str]:
    return {p.id: p.name for p in load_places(deps.places_path)}


def place_label(deps, rec: dict[str, Any], stop) -> tuple[str | None, str]:
    """(label, how): the place you named or know is "at"; else the nearest map place, "at" or "by"."""
    info = (rec.get("stops") or {}).get(stop.id) or {}
    if info.get("place") and info["place"].casefold() not in PAUSE:
        return info["place"], "at"
    if stop.place_id:
        name = _place_names(deps).get(stop.place_id)
        if name and name.casefold() not in PAUSE:
            return name, "at"
    near = _near(deps, stop)
    if near:
        return near[0].name, ("at" if near[0].distance_m <= AT_M else "by")
    return None, "at"


def activity_of(info: dict[str, Any], place: str | None, places: set[tuple],
                own: str | None = None) -> str | None:
    """The activity an old answer names; None when it names only a place, or the trip's own activity."""
    name = (info.get("name") or "").strip()
    if not name or name.casefold() in PAUSE or _WENT.match(name):
        return None
    if own and name_key(name) == name_key(own):
        return None
    wheres = [w for w in (place, info.get("place")) if w]
    if "(" in name or any(name.casefold().startswith(w.casefold()) for w in wheres):
        return None
    m = AT.match(name)
    if m:
        return m.group(1).strip()
    if any(name_key(name) == name_key(w) for w in wheres) or name_key(name) in places:
        return None
    # A bare name is an activity only when the stop also had a place (or was your block):
    # otherwise it may be the place itself, typed.
    return name if info.get("place") or info.get("from_block") else None


def _stops_here(deps, stop, rec_id: str):
    since = deps.now() - dt.timedelta(days=HISTORY_DAYS)
    for r in deps.records.all():
        if r.get("joined_into"):
            continue
        for s in trip_of(r).stops:
            if s.end is None or s.start < since or (r["id"] == rec_id and s.id == stop.id):
                continue
            if haversine_m(stop.lat, stop.lng, s.lat, s.lng) <= SAME_PLACE_M:
                yield r, s


def _your_block_over(deps, s, zone: ZoneInfo, cache: dict[str, list]) -> str | None:
    """The name of a block of yours covering a past stop by half of the block or more."""
    found = None
    for day in sorted({s.start.astimezone(zone).date().isoformat(), s.end.astimezone(zone).date().isoformat()}):
        if day not in cache:
            cache[day] = deps.events.get_events(day)
        for e in cache[day]:
            if (e.get("trip") or e.get("proposed") or e.get("state") == "dismissed"
                    or e.get("source") not in HUMAN or not e.get("name")):
                continue
            es, ee = _aware(e.get("start_time"), zone), _aware(e.get("end_time"), zone)
            if not es or not ee or ee <= es:
                continue
            if (min(ee, s.end) - max(es, s.start)).total_seconds() >= (ee - es).total_seconds() / 2:
                found = e["name"]
    return found


def history_here(deps, rec: dict[str, Any], stop) -> list[str]:
    """What you did at this place before, by how often, then how recently: your blocks, then answers."""
    zone = ZoneInfo(deps.tz)
    place, _ = place_label(deps, rec, stop)
    places = {name_key(n) for n in _place_names(deps).values()}
    count: Counter = Counter()
    last: dict[tuple, dt.datetime] = {}
    shown: dict[tuple, str] = {}
    cache: dict[str, list] = {}
    for r, s in _stops_here(deps, stop, rec["id"]):
        found = _your_block_over(deps, s, zone, cache)
        if found is None:
            found = activity_of((r.get("stops") or {}).get(s.id) or {}, place, places,
                                trip_activity(r.get("purpose")))
        if found:
            k = name_key(found)
            shown.setdefault(k, found)
            count[k] += 1
            last[k] = max(last.get(k, s.start), s.start)
    return [shown[k] for k in sorted(count, key=lambda k: (-count[k], -last[k].timestamp()))]


def map_guesses(deps, stop) -> list[str]:
    out: list[str] = []
    for p in _near(deps, stop)[:2]:
        out += KIND_ACTIVITY.get(getattr(p, "kind", None) or "", [])
    return out


def stop_options(deps, rec: dict[str, Any], stop) -> tuple[list[str], bool]:
    """(options, has_default): at most three, likeliest first; a default only from your history here."""
    own = trip_activity(rec.get("purpose"))
    here = [h for h in history_here(deps, rec, stop)
            if not (own and name_key(h) == name_key(own)) and not MOVING.search(h)]
    out, seen = [], set()
    for name in [*here, *map_guesses(deps, stop)]:
        k = name_key(name)
        if k not in seen:
            seen.add(k)
            out.append(name)
    return out[:MAX_OPTIONS], bool(here)


def sentence(names: list[str]) -> str | None:
    """"Coffee and Sauna", "Meetings, lunch and dinner", "A, B, C and 2 more"; names kept as written."""
    seen, out = set(), []
    for n in names:
        k = name_key(n) if n else ()
        if n and k not in seen and n.casefold() not in PAUSE:
            seen.add(k)
            out.append(n)
    if not out:
        return None
    if len(out) > MAX_IN_NAME:
        return f"{', '.join(out[:MAX_IN_NAME])} and {len(out) - MAX_IN_NAME} more"
    return out[0] if len(out) == 1 else f"{', '.join(out[:-1])} and {out[-1]}"


def mode_word(rec: dict[str, Any]) -> str | None:
    """How the trip moved, from its legs: "Walk", "Walk and bicycle"; None when no leg says."""
    words: list[str] = []
    for leg in trip_of(rec).legs:
        w = MODE_WORD.get(leg.mode or "")
        if w and w not in words:
            words.append(w)
    return " and ".join([words[0], *[w.lower() for w in words[1:]]]) if words else None


# --- Rename's suggestions: one model call when you open Rename -----------------------------------

NAMES_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["names"],
    "properties": {"names": {"type": "array", "items": {"type": "string"}}},
}

NAMES_PROMPT = """You suggest short names for an outing from home, for a personal day log.
A good name says what the outing was for, the way the person would say it: "Coffee and sauna",
"Evening with friends", "Errands in town", "Football and drinks". Up to 3 names, at most 5 words
each, the likeliest first. Use the person's own words where you can (their past names below).
Never name a street, an address or coordinates. Never repeat the current name."""

PAST_NAMES = 25


def _hm(iso: str | None) -> str:
    return iso[11:16] if iso and len(iso) >= 16 else "not yet"


def suggest_names(deps, view: dict[str, Any], rec: dict[str, Any]) -> list[str]:
    """Up to three names for the Rename screen, kept on the record for this card version.

    The model sees what you did, when and where by name, and your past trip names; never a
    position. [] when there is no model or the call fails: the screen still offers the built name.
    """
    cached = rec.get("name_suggestions") or {}
    if cached.get("version") == view.get("version"):
        return list(cached.get("names") or [])
    if deps.claude is None:
        return []
    past: list[str] = []
    for r in sorted(deps.records.all(), key=lambda r: trip_of(r).left_at, reverse=True):
        n = (r.get("purpose") or {}).get("name")
        if n and n not in past and r["id"] != rec["id"]:
            past.append(n)
        if len(past) >= PAST_NAMES:
            break
    left = dt.datetime.fromisoformat(view["left"]).astimezone(ZoneInfo(deps.tz))
    lines = [f"Current name: {view.get('name') or 'none'}",
             f"Left home {left:%a %H:%M}, back {_hm(view.get('back'))}, {view.get('km') or 0} km, "
             f"moved by: {view.get('mode') or 'unknown'}",
             "What happened, in order:"]
    for p in view.get("parts") or []:
        if p.get("kind") == "leg" or p.get("state") == "dismissed":
            continue
        what = p.get("activity") or "(not named)"
        where = f" at {p['place']}" if p.get("place") else ""
        lines.append(f"- {_hm(p.get('start'))}–{_hm(p.get('end'))} {what}{where}")
    lines.append("Their past outing names: " + ("; ".join(past) or "none"))
    from src.services.location.guess import _decode

    try:
        response = deps.claude.create_fast_parse(system=NAMES_PROMPT, content="\n".join(lines),
                                                 schema=NAMES_SCHEMA, model=deps.model, timeout_s=deps.timeout_s)
        names = [str(n).strip() for n in (_decode(response).get("names") or []) if str(n).strip()]
    except Exception as exc:
        logger.warning("trip name suggestions failed: %s", type(exc).__name__)
        return []
    current = name_key(view.get("name") or "")
    out: list[str] = []
    for n in names:
        if name_key(n) != current and n[:60] not in out:
            out.append(n[:60])
    rec["name_suggestions"] = {"version": view.get("version"), "names": out[:MAX_OPTIONS]}
    deps.records.save(rec)
    return out[:MAX_OPTIONS]
