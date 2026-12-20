"""Trips become proposed blocks, merged with yours (trips spec §4.2, §4.3, §6.5).

Two steps. `plan_blocks` is pure: from a trip record it says which blocks the
trip should be. `apply_blocks` makes the events store say that, through
`AgentService.run_tool` like the fast lane, so every write lands in the audit
log and approval later goes through the usual path.

The rules that matter most:
- **One rule for every trip.** A named stop is its own block; an unnamed stop
  has none and stays inside whatever block covers it. Which blocks the trip
  itself gets depends only on whether its purpose has a destination — moving
  as the activity (one block) or moving to get somewhere (legs and stops).
  Nothing here names an activity.
- **Never a duplicate, and what you said wins.** A block of yours that is
  the same activity is completed instead of adding one: location fills only
  what you left out, or a time the fast lane merely inferred. A time you
  stated that location disagrees with by more than 15 minutes is reported,
  never overwritten. Your later block absorbs a trip block already written.
- **Your edits stand.** A field you pinned with ✎ is never written again, and
  a block you dismissed or deleted is left alone.
- **A shared card is the same activity** (memory cards). A plan or proposal of
  the trip's card on its day is the trip even when the names differ, the
  times barely overlap, or it has no time at all (a booked day).
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, replace
from typing import Any, Callable
from zoneinfo import ZoneInfo

from src.services.approval import resolve_state
from src.services.cards.facts import block_card, card_ref
from src.services.cards.index import CardIndex
from src.services.fast_lane.actions import STATED
from src.services.fast_lane.matching import SAME_PLAN_WINDOW
from src.services.fast_lane.places import Place, match_place
from src.services.location.guess import _metres
from src.services.photo_notes import embed_photos_in_note
from src.services.location.edits import trip_of
from src.services.location.model import Stop, Trip
from src.services.location.names import name_key

logger = logging.getLogger(__name__)

LEG_FOLD_S = 120
LEG_BREAK_STOP_S = 600
REKEY_WINDOW_S = 60
MERGE_WINDOW = dt.timedelta(minutes=15)
DISAGREE = dt.timedelta(minutes=15)
MERGE_OVERLAP = 0.5
CARD_PLAN_SCORE = 0.75                  # a plan of the same card: below an overlap that is also near
STOP_SHARE = 0.25      # a block of yours must cover this much of a stop to be what the stop was
_MODE_WORDS = {"walk": "Walk", "ride": "Ride", "vehicle": "Drive"}
_HUMAN = ("manual", "photo")
GUESSED = ("guess", "stop_answer", "built")      # purpose sources that are not your words about the whole trip
PLAN_LEAD = dt.timedelta(minutes=5)     # a block written this long before it began was a plan


@dataclass(frozen=True)
class BlockSpec:
    part: str
    name: str
    start: dt.datetime
    end: dt.datetime | None
    start_precision: str
    end_precision: str | None
    place_id: str | None = None
    place_text: str | None = None
    card: str | None = None             # `[[Name]]` of the card its name resolves to; set by apply_blocks


# --- planning -----------------------------------------------------------------

def _place(name: str | None, stop: Stop | None, places: list[Place]) -> tuple[str | None, str | None, str | None]:
    """(place_id, place_text, display name) for a stop's place."""
    if name:
        known = match_place(name, places)
        return (known.id, None, known.name) if known else (None, name, name)
    if stop is not None and stop.place_id:
        known = next((p for p in places if p.id == stop.place_id), None)
        if known is not None and known.kind != "pause":
            return known.id, None, known.name
    return None, None, None


def _mode(trip: Trip, start: dt.datetime, end: dt.datetime | None) -> str:
    end = end or dt.datetime.max.replace(tzinfo=start.tzinfo)
    overlapping = [leg for leg in trip.legs if leg.mode and leg.start < end and (leg.end or end) > start]
    if not overlapping:
        return "Travel"
    return _MODE_WORDS.get(max(overlapping, key=lambda leg: leg.distance_m).mode, "Travel")


def _stop_spec(stop: Stop, name: str, place: str | None, places: list[Place]) -> BlockSpec:
    place_id, place_text, _ = _place(place, stop, places)
    return BlockSpec(f"stop:{stop.id}", name, stop.start, stop.end, "location",
                     "location" if stop.end else None, place_id, place_text)


def plan_blocks(rec: dict[str, Any], places: list[Place]) -> list[BlockSpec]:
    trip = trip_of(rec)
    info = rec.get("stops") or {}
    purpose = rec.get("purpose") or None
    named = [(s, info[s.id]) for s in trip.stops if (info.get(s.id) or {}).get("status") == "named"]
    # A name Mazkir guessed is one trip with its stops inside it (2026-12-02):
    # only your own words split a trip into legs.
    if purpose and purpose.get("destination") and purpose.get("source") not in GUESSED:
        return _travel(trip, purpose, named, places)
    return _activity(trip, purpose, named, places)


def _activity(trip: Trip, purpose: dict | None, named, places: list[Place]) -> list[BlockSpec]:
    if purpose and purpose.get("name"):
        name = purpose["name"]
    else:
        name = "Trip" if trip.back_at is None else f"Trip {_metres(trip.distance_m)}"
    specs = [BlockSpec("trip", name, trip.left_at, trip.back_at, trip.start_precision, trip.end_precision)]
    specs += [_stop_spec(s, i.get("name") or "Stop", i.get("place"), places) for s, i in named]
    return specs


def _travel(trip: Trip, purpose: dict, named, places: list[Place]) -> list[BlockSpec]:
    if not named:
        if not trip.stops:
            place_id, place_text, _ = _place(purpose.get("destination"), None, places)
            return [BlockSpec("trip", purpose["name"], trip.left_at, trip.back_at, trip.start_precision,
                              trip.end_precision, place_id, place_text)]
        # The trip went somewhere, but no stop was named: the longest one is where it went.
        def length(s: Stop) -> float:
            return ((s.end or trip.back_at or s.start) - s.start).total_seconds()
        longest = max(trip.stops, key=length)
        named = [(longest, {"name": purpose["name"], "place": purpose.get("destination")})]

    # What ends a leg: a stop you named, or any stop long enough that you were
    # not moving through it (spec §6). Only named ones get a block of their own.
    info_by_id = {stop.id: info for stop, info in named}
    breakers = [s for s in trip.stops
                if s.id in info_by_id or s.end is None
                or (s.end - s.start).total_seconds() >= LEG_BREAK_STOP_S]
    specs: list[BlockSpec] = []
    prev_end, prev_precision, prev_id = trip.left_at, trip.start_precision, "start"
    for stop in breakers:
        info = info_by_id.get(stop.id)
        stop_spec = None
        target = None
        if info is not None:
            place_id, place_text, shown = _place(info.get("place"), stop, places)
            target = shown or info.get("name") or "stop"
            stop_spec = _stop_spec(stop, info.get("name") or target, info.get("place"), places)
        leg_s = (stop.start - prev_end).total_seconds()
        if leg_s < LEG_FOLD_S:
            if stop_spec is not None:
                stop_spec = BlockSpec(stop_spec.part, stop_spec.name, prev_end, stop_spec.end, prev_precision,
                                      stop_spec.end_precision, stop_spec.place_id, stop_spec.place_text)
        else:
            mode = _mode(trip, prev_end, stop.start)
            specs.append(BlockSpec(f"leg:{prev_id}-{stop.id}", f"{mode} to {target}" if target else mode,
                                   prev_end, stop.start, prev_precision, "location"))
        if stop_spec is not None:
            specs.append(stop_spec)
        if stop.end is None:
            return specs
        prev_end, prev_precision, prev_id = stop.end, "location", stop.id

    if trip.back_at is not None and (trip.back_at - prev_end).total_seconds() < LEG_FOLD_S:
        if specs and specs[-1].part.startswith("stop:") and specs[-1].end == prev_end:
            last = specs[-1]
            specs[-1] = BlockSpec(last.part, last.name, last.start, trip.back_at, last.start_precision,
                                  trip.end_precision, last.place_id, last.place_text)
        return specs
    mode = _mode(trip, prev_end, trip.back_at)
    name = f"{mode} home" if trip.back_at is not None else mode
    specs.append(BlockSpec(f"leg:{prev_id}-home", name, prev_end, trip.back_at, prev_precision, trip.end_precision))
    return specs


# --- applying -----------------------------------------------------------------

def _local(ts: dt.datetime, zone: ZoneInfo) -> str:
    return ts.astimezone(zone).strftime("%Y-%m-%dT%H:%M:%S")


def _parse(value: str | None, zone: ZoneInfo) -> dt.datetime | None:
    if not value:
        return None
    ts = dt.datetime.fromisoformat(value)
    return ts if ts.tzinfo else ts.replace(tzinfo=zone)


def _interval(start: dt.datetime | None, end: dt.datetime | None) -> tuple[dt.datetime, dt.datetime] | None:
    start = start or end
    if start is None:
        return None
    # An open end counts as a minute: enough to overlap, not enough to swallow a day.
    return start, end if end is not None and end > start else start + dt.timedelta(minutes=1)


def _overlap_ratio(a: tuple[dt.datetime, dt.datetime], b: tuple[dt.datetime, dt.datetime]) -> float:
    overlap = (min(a[1], b[1]) - max(a[0], b[0])).total_seconds()
    longest = max((a[1] - a[0]).total_seconds(), (b[1] - b[0]).total_seconds(), 1.0)
    return max(0.0, overlap) / longest


def _inside_ratio(inner: tuple[dt.datetime, dt.datetime], outer: tuple[dt.datetime, dt.datetime]) -> float:
    """How much of `inner` lies inside `outer`, as a share of `inner`."""
    overlap = (min(inner[1], outer[1]) - max(inner[0], outer[0])).total_seconds()
    return max(0.0, overlap) / max((inner[1] - inner[0]).total_seconds(), 1.0)


def _trip_fit(ui: tuple[dt.datetime, dt.datetime], si: tuple[dt.datetime, dt.datetime], open_: bool) -> float | None:
    """How plausibly a block of yours is the same activity as a trip or a leg; None when it is not.

    A block with no end ("Dog walk", said as you leave) is when it starts within
    15 minutes of it. One with both times is only when the two overlap by half or
    more: a "Phone call 10:00–10:10" must not swallow a 40-minute walk that began then.
    """
    ratio = _overlap_ratio(si, ui)
    near = open_ and abs(ui[0] - si[0]) <= MERGE_WINDOW
    if ratio >= MERGE_OVERLAP or near:
        return ratio + (1.0 if near else 0.0)
    return None


def _stop_fit(ui: tuple[dt.datetime, dt.datetime], si: tuple[dt.datetime, dt.datetime]) -> float | None:
    """How plausibly a block of yours is what a stop was; None when it is not.

    A stop is where you were, so it runs longer than what you did there: Sauna
    21:53–22:23 was the 21:37–22:57 stop at the sports club (6 Dec). The block
    must lie mostly inside the stop and fill a real share of it, so a ten-minute
    phone call does not name an hour-long stop.
    """
    overlap = max(0.0, (min(ui[1], si[1]) - max(ui[0], si[0])).total_seconds())
    if _inside_ratio(ui, si) < MERGE_OVERLAP or overlap < STOP_SHARE * (si[1] - si[0]).total_seconds():
        return None
    return _overlap_ratio(ui, si)


def _days(specs: list[BlockSpec], rec: dict, zone: ZoneInfo) -> list[str]:
    days = set()
    for s in specs:
        days.add(s.start.astimezone(zone).date().isoformat())
        if s.end is not None:
            days.add(s.end.astimezone(zone).date().isoformat())
    for ref in [*(rec.get("blocks") or {}).values(), *(rec.get("merged") or {}).values()]:
        for frag in fragments(ref):
            days.add(frag["date"])
    return sorted(days)


def fragments(ref: dict) -> list[dict]:
    """A block's pieces as {date, event_id}: one, or one per day for a block split at midnight."""
    return ref.get("fragments") or [{"date": ref["date"], "event_id": ref["event_id"]}]


def _card_path(cards: CardIndex | None, block: dict) -> str | None:
    """The file of the card a block (or spec) links to, so an alias or an old name is the same card."""
    found = block_card(cards, block)
    return found.path if found is not None else None


def _before_fill(e: dict, merged: dict | None) -> dict:
    """The block as it was before this trip filled its times in; a time you pinned since is yours."""
    if not merged:
        return e
    pinned = e.get("user_set") or {}
    view = dict(e)
    for field, value in (merged.get("filled") or {}).items():
        if field not in pinned:
            view[field] = value
            key = field.replace("_time", "_precision")
            if key in (merged.get("filled_precision") or {}):
                view[key] = merged["filled_precision"][key]
    return view


def _user_blocks(events, days: list[str], trip_id: str, owned: set[str], zone: ZoneInfo,
                 cards: CardIndex | None = None, card_paths: frozenset[str] = frozenset(),
                 merged: dict[str, dict] | None = None) -> list[tuple[str, dict]]:
    """Your blocks on the trip's days, plus proposals of a card one of the trip's blocks has.

    A block the trip already merged with stays in while it still shares a
    card with the trip, or else by its own times as you left them: the times
    the trip filled in would keep it attached to whatever the trip became
    (final review #1, a corrected "Shopping" glued to a booked job). That holds
    for every proposal, and for a block of yours with a card whatever it is
    (ruling R10: a fast-lane plan is not a proposal). One with no card is
    left alone: location replaced a plan's times, and they are what keep it.
    """
    merged = merged or {}
    out = []
    for day in days:
        for e in events.get_events(day):
            trip = e.get("trip") or {}
            if (e.get("id") in owned or e.get("state") == "dismissed"
                    or e.get("source") not in _HUMAN or (trip and trip.get("id") != trip_id)):
                continue
            if e.get("proposed") and trip and e.get("id") not in merged:
                continue                        # the trip's own block the record lost: never yours
            if (e.get("proposed") or e.get("card")) and _card_path(cards, e) not in card_paths:
                if e.get("id") in merged:
                    e = _before_fill(e, merged[e["id"]])
                    if not (e.get("start_time") or e.get("end_time")):
                        continue
                elif e.get("proposed"):
                    continue
            out.append((day, e))
    return out


def _let_go(events, m: dict, trip_id: str) -> None:
    """A block of yours the trip no longer merges with goes back as you left it.

    What location filled is put back and the trip's stamp comes off, so a
    later run can neither adopt it as the trip's own block (and delete it)
    nor keep it attached by times that were the trip's. Straight to the
    store, as ✕ does (`LocationRuntime._settle_merged`): the value to put
    back is often "no time yet". A field you pinned since stays yours, and a
    merge you already settled with ✓ or ✕ is left as you settled it.
    """
    if m.get("confirmed"):
        return
    day = events.resolve_event_date(m["event_id"], m["date"])
    e = _find(events, day, m["event_id"]) if day else None
    if e is None:
        return                                  # you deleted it
    before = _before_fill(e, m)
    restore = {k: v for k, v in before.items() if k not in e or e[k] != v}
    if (e.get("trip") or {}).get("id") == trip_id:
        restore["trip"] = None
    if restore:
        events.update_event(date=day, event_id=m["event_id"], updates=restore)


def _owned_in_store(events, days: list[str], trip_id: str) -> dict[str, dict]:
    """This trip's own blocks as the store has them, by part — so a write the record missed is adopted."""
    found: dict[str, list[tuple[str, dict]]] = {}
    for day in days:
        for e in events.get_events(day):
            trip = e.get("trip") or {}
            if trip.get("id") == trip_id and e.get("proposed") and not trip.get("merged"):
                found.setdefault(trip.get("part"), []).append((day, e))
    out = {}
    for part, items in found.items():
        items.sort(key=lambda item: item[1].get("start_time") or "")
        refs = [{"date": day, "event_id": e["id"]} for day, e in items]
        out[part] = {**refs[0], **({"fragments": refs} if len(refs) > 1 else {})}
    return out


def _same_card_plan(s: BlockSpec, path: str | None, day: str, e: dict, cards: CardIndex | None,
                    zone: ZoneInfo) -> bool:
    """A plan or proposal of the spec's card, on its day, untimed or starting within 2 h of it."""
    if path is None or not (_is_plan(e, zone) or e.get("proposed")) or _card_path(cards, e) != path:
        return False
    if day != s.start.astimezone(zone).date().isoformat():
        return False
    start = _parse(e.get("start_time"), zone)
    return start is None or abs(start - s.start) <= SAME_PLAN_WINDOW


def _match(specs: list[BlockSpec], users: list[tuple[str, dict]], zone: ZoneInfo,
           claimed: dict[str, str] | None = None,
           cards: CardIndex | None = None) -> dict[str, tuple[str, dict]]:
    """Each user block to the one spec it most plausibly is; each spec gets at most one.

    `_trip_fit` decides, plus `claimed`: a stop that a block of yours named
    (`name_stops_from_yours`, part -> event id) is that block. A plan of the
    spec's card (memory cards), timed or not, scores 0.75, so a real overlap
    that is also near still wins a tie.
    """
    claimed = claimed or {}
    pairs = []
    for s in specs:
        si = _interval(s.start, s.end)
        path = _card_path(cards, {"card": s.card}) if s.card else None
        for day, e in users:
            score = CARD_PLAN_SCORE if _same_card_plan(s, path, day, e, cards, zone) else None
            ui = _interval(_parse(e.get("start_time"), zone), _parse(e.get("end_time"), zone))
            if ui is not None:
                fit = _trip_fit(ui, si, not e.get("end_time"))
                if fit is not None:
                    score = max(score or 0.0, fit)
                if claimed.get(s.part) == e.get("id"):
                    score = max(score or 0.0, _overlap_ratio(ui, si))
            if score is not None:
                pairs.append((score, s.part, day, e))
    pairs.sort(key=lambda p: -p[0])
    taken_specs, taken_users, out = set(), set(), {}
    for _, part, day, e in pairs:
        if part in taken_specs or e["id"] in taken_users:
            continue
        taken_specs.add(part)
        taken_users.add(e["id"])
        out[part] = (day, e)
    return out


def _find(events, day: str, event_id: str) -> dict | None:
    return next((e for e in events.get_events(day) if e.get("id") == event_id), None)


def _load(events, ref: dict) -> list[tuple[dict, dict | None]]:
    return [(frag, _find(events, frag["date"], frag["event_id"])) for frag in fragments(ref)]


def _pinned(loaded) -> set[str]:
    return {k for _, e in loaded if e for k in (e.get("user_set") or {})}


def _delete_if_pending(events, ref: dict) -> list[dict] | None:
    """Delete a trip-owned block that is still only Mazkir's guess.

    Returns the photos it held (an empty list when none), or None when the
    block was kept: never one you approved or corrected, a pinned field is
    your word.
    """
    loaded = [(f, e) for f, e in _load(events, ref) if e is not None]
    if any(resolve_state(e) != "pending" for _, e in loaded) or _pinned(loaded):
        return None
    photos = [p for _, e in loaded for p in e.get("photos") or []]
    for frag, e in loaded:
        events.delete_event(frag["date"], e["id"])
    return photos


def _carry_photos(events, day: str, event_id: str | None, photos: list[dict]) -> None:
    for photo in photos:
        if event_id and photo.get("path"):
            events.attach_photo(day, event_id, photo["path"], photo.get("caption"), photo.get("wikilinks") or None)


def _replacement(part: str, start, end, specs: list[BlockSpec]) -> str | None:
    """The planned part that takes over a dropped block's photos: a leg from the same
    stop first, otherwise whichever planned block overlaps it most in time."""
    if start is None:
        return None
    if part.startswith("leg:"):
        origin = part[4:].split("-")[0]
        same = [s for s in specs if s.part.startswith(f"leg:{origin}-")]
        if same:
            return same[0].part
    best, best_ratio = None, 0.0
    for s in specs:
        ratio = _overlap_ratio((start, end), _interval(s.start, s.end))
        if ratio > best_ratio:
            best, best_ratio = s.part, ratio
    return best


def _rekey_legs(rec: dict, specs: list[BlockSpec], events, zone: ZoneInfo) -> None:
    """Rename old positional `leg:<n>` keys to the planned `leg:<a>-<b>` key that starts where they do."""
    blocks = rec.get("blocks") or {}
    planned = [s for s in specs if s.part.startswith("leg:") and not s.part[4:].isdigit()]
    for key in [k for k in blocks if k.startswith("leg:") and k[4:].isdigit()]:
        ref = blocks[key]
        first = _find(events, fragments(ref)[0]["date"], fragments(ref)[0]["event_id"])
        start = _parse(first.get("start_time"), zone) if first else None
        if start is None:
            continue
        for spec in planned:
            if spec.part not in blocks and abs((spec.start - start).total_seconds()) <= REKEY_WINDOW_S:
                blocks[spec.part] = blocks.pop(key)
                break


def _trip_field(rec: dict, part: str, *, merged: bool = False) -> dict:
    """The `trip` stamp of a block: the trip's own, or (`merged`) a block of yours it merged with.

    The marker is what tells the two apart wherever only the store is read:
    ✕ on the trip's own block dismisses its parts, never yours (ruling R11).
    """
    return {"id": rec["id"], "part": part, **({"merged": True} if merged else {})}


def name_stops_from_yours(rec: dict[str, Any], events, tz: str) -> list[str]:
    """A block of yours that is what a stop was names that stop; the ids of the stops it renamed.

    Every block is an activity, and a stop is where one happened (trip
    activities spec §3): Sauna logged 21:53–22:23 inside the 21:37–22:57 stop at
    the sports club is that stop, named Sauna, the place kept as its detail. A
    block fits the stop it lies mostly inside (`_stop_fit`) unless it fits the
    whole trip better (`_trip_fit`): a Dog walk the length of the trip is the
    trip. Each stop takes its best-fitting block. A stop you answered with an
    activity keeps your answer. `_match` then pairs the stop with that block.
    """
    zone = ZoneInfo(tz)
    trip = trip_of(rec)
    done = [s for s in trip.stops if s.end is not None]
    if not done:
        return []
    ti = _interval(trip.left_at, trip.back_at)
    days = sorted({d.astimezone(zone).date().isoformat()
                   for d in (trip.left_at, trip.back_at or done[-1].end)})
    owned = {f["event_id"] for ref in (rec.get("blocks") or {}).values() for f in fragments(ref)}
    best: dict[str, tuple[float, dict]] = {}
    for _, e in _user_blocks(events, days, rec["id"], owned, zone):
        if not e.get("name") or not e.get("end_time"):
            continue
        ui = _interval(_parse(e.get("start_time"), zone), _parse(e.get("end_time"), zone))
        if ui is None:
            continue
        fits = [(score, s.id) for s in done if (score := _stop_fit(ui, (s.start, s.end))) is not None]
        if not fits:
            continue
        score, sid = max(fits)
        whole = _trip_fit(ui, ti, False)
        if whole is not None and whole >= score:
            continue
        if sid not in best or score > best[sid][0]:
            best[sid] = (score, e)
    infos = rec.setdefault("stops", {})
    renamed = []
    for sid, (_, e) in best.items():
        info = infos.setdefault(sid, {"status": "unnamed", "name": None, "place": None, "options": [],
                                      "asked_at": None})
        if info.get("from_block") == e["id"] and info.get("name") == e["name"]:
            continue
        name, place = info.get("name"), info.get("place")
        if (info.get("answered") and not info.get("from_block") and name
                and name_key(name) != name_key(place or "")):
            continue                               # you answered with an activity: your answer stands
        info.update(status="named", name=e["name"], place=place, answered=True, from_block=e["id"])
        renamed.append(sid)
    return renamed


def _is_plan(e: dict, zone: ZoneInfo) -> bool:
    """A block you wrote before it began: scheduled, not reported."""
    if e.get("intent") == "plan":
        return True
    created, start = _parse(e.get("created_at"), zone), _parse(e.get("start_time"), zone)
    return created is not None and start is not None and created < start - PLAN_LEAD


def _merge(rec: dict, spec: BlockSpec, day: str, e: dict, previous: dict | None, run_tool, zone) -> dict:
    if previous and previous.get("rejected"):
        return previous                        # you said ✕: location fills nothing here again
    if previous and previous.get("confirmed"):
        # You said ✓: the times it kept are yours now, so location fills
        # nothing again and nothing waits on a ✓ to reach Google. The record
        # keeps the ✓, or ✕ on the trip in /day would put the block back.
        stamp = _trip_field(rec, spec.part, merged=True)
        if e.get("trip") != stamp:
            # The stamp only: no time changes, so there is nothing to push.
            result = run_tool("update_event", {"event_id": e["id"], "date": day,
                                               "_fast": {"inferred": True, "defer_calendar_sync": True,
                                                         "fields": {"trip": stamp}}})
            if not result.get("ok"):
                logger.warning("location writer: restamping a block failed: %s",
                               (result.get("error") or {}).get("code"))
        return {**previous, "date": day, "event_id": e["id"]}
    filled = dict((previous or {}).get("filled") or {})
    filled_precision = dict((previous or {}).get("filled_precision") or {})
    pinned = e.get("user_set") or {}
    updates: dict[str, Any] = {}
    fields: dict[str, Any] = {"trip": _trip_field(rec, spec.part, merged=True)}
    disagree = None
    for field, value, key, precision in (("start_time", spec.start, "start_precision", spec.start_precision),
                                         ("end_time", spec.end, "end_precision", spec.end_precision)):
        if value is None:
            continue
        current = _parse(e.get(field), zone)
        # A plan's times were a forecast: what location saw replaces them, as a
        # proposal until ✓ like anything else location fills (2026-12-02: band
        # practice planned 10:00–14:00 stayed so while it ran 10:52–15:01).
        stated = (current is not None and not _is_plan(e, zone) and field not in pinned
                  and (e.get(key) is None or e.get(key) in STATED)) or (current is not None and field in pinned)
        if stated:
            # A stop is where you were, so it runs longer than what you did there:
            # a stop's times never disagree with yours.
            if abs(current - value) > DISAGREE and not spec.part.startswith("stop:"):
                disagree = {"field": field, "location_value": value.astimezone(zone).strftime("%H:%M")}
            continue
        if current is None or current != value:
            filled.setdefault(field, e.get(field))
            filled_precision.setdefault(key, e.get(key))
            updates[field] = _local(value, zone)
            fields[key] = precision or "location"
    if updates or e.get("trip") != fields["trip"]:
        # Deferred: what location filled is a proposal until ✓, so it must not
        # reach your Google entry yet (spec §1.3, §6.5); ✓ pushes it.
        result = run_tool("update_event", {"event_id": e["id"], "date": day, **updates,
                                           "_fast": {"inferred": True, "defer_calendar_sync": True,
                                                     "fields": fields}})
        if not result.get("ok"):
            logger.warning("location writer: completing a block failed: %s", (result.get("error") or {}).get("code"))
    return {"date": day, "event_id": e["id"], "filled": filled, "filled_precision": filled_precision,
            "disagree": disagree}


def _create(rec: dict, spec: BlockSpec, run_tool, events, zone, photos: list[dict] | None = None) -> dict | None:
    fields: dict[str, Any] = {"trip": _trip_field(rec, spec.part), "start_precision": spec.start_precision}
    if spec.end is not None:
        fields["end_precision"] = spec.end_precision or "location"
    if spec.place_id:
        fields["place_id"] = spec.place_id
    if spec.place_text:
        fields["place_text"] = spec.place_text
    if spec.card:
        fields["card"] = spec.card
    params: dict[str, Any] = {"name": spec.name, "date": spec.start.astimezone(zone).date().isoformat(),
                              "start_time": _local(spec.start, zone), "proposed": True,
                              "_fast": {"fields": fields}}
    if spec.end is not None:
        params["end_time"] = _local(spec.end, zone)
    if spec.place_text:
        params["location"] = {"name": spec.place_text}
    result = run_tool("create_event", params)
    if not result.get("ok"):
        logger.warning("location writer: creating a block failed: %s", (result.get("error") or {}).get("code"))
        return None
    data = result.get("data") or {}
    ref = {"date": params["date"], "event_id": data.get("event_id")}
    if data.get("fragments"):
        ref["fragments"] = [{"date": events.resolve_event_date(i, params["date"]) or params["date"], "event_id": i}
                            for i in data["fragments"]]
    if spec.card:
        ref["card"] = spec.card                # what the trip linked, so a later rename can change only that
    first = (ref.get("fragments") or [ref])[0]
    _carry_photos(events, first["date"], first["event_id"], photos or [])
    return ref


def _card_update(spec: BlockSpec, ref: dict, e: dict) -> tuple[bool, str | None]:
    """(change it?, the card) for a trip block whose name now resolves to another card, or to none.

    Only a card the trip itself wrote (or none) is replaced: one you linked
    or pinned stays.
    """
    current = e.get("card")
    if current == spec.card or "card" in (e.get("user_set") or {}):
        return False, None
    if current is not None and current != ref.get("card"):
        return False, None
    return True, spec.card


def _update_owned(rec: dict, spec: BlockSpec, ref: dict, events, run_tool, zone,
                  carry: list[dict] | None = None, cards_known: bool = False) -> dict | None:
    """Bring a trip-owned block up to date. Returns the ref to keep, or None to recreate it.

    A block still wholly Mazkir's guess is recreated when its shape changes
    (it now crosses midnight, or its split pieces move or are renamed), so
    `create_event` splits it as it should. One you approved or corrected is
    edited in place, piece by piece, and your pinned fields are never written.
    """
    if ref.get("gone"):
        return ref
    loaded = _load(events, ref)
    if any(e is None for _, e in loaded):
        return {**ref, "gone": True}           # you deleted it: it stays deleted
    if any(e.get("state") == "dismissed" for _, e in loaded):
        return ref
    pinned = _pinned(loaded)
    guessed = all(resolve_state(e) == "pending" for _, e in loaded) and not pinned
    split = len(loaded) > 1
    crosses = spec.end is not None and spec.start.astimezone(zone).date() != spec.end.astimezone(zone).date()
    first, last = loaded[0][1], loaded[-1][1]
    differs = (any(e.get("name") != spec.name for _, e in loaded)
               or _parse(first.get("start_time"), zone) != spec.start
               or (spec.end is not None and _parse(last.get("end_time"), zone) != spec.end))
    if guessed and (crosses != split or (split and differs)):
        photos = _delete_if_pending(events, ref)
        if photos is None:
            return ref
        if carry is not None:
            carry.extend(photos)
        return None

    relinked = False
    for i, (frag, e) in enumerate(loaded):
        own_pins = e.get("user_set") or {}
        updates: dict[str, Any] = {}
        fields: dict[str, Any] = {}
        if e.get("name") != spec.name and "name" not in own_pins:
            updates["name"] = spec.name
        if i == 0 and "start_time" not in own_pins and _parse(e.get("start_time"), zone) != spec.start:
            updates["start_time"] = _local(spec.start, zone)
            fields["start_precision"] = spec.start_precision
        if (i == len(loaded) - 1 and spec.end is not None and "end_time" not in own_pins
                and _parse(e.get("end_time"), zone) != spec.end
                and (not split or spec.end.astimezone(zone).date().isoformat() == frag["date"])):
            updates["end_time"] = _local(spec.end, zone)
            fields["end_precision"] = spec.end_precision or "location"
        relink, card = _card_update(spec, ref, e) if cards_known else (False, None)
        if relink:
            fields["card"] = card
            relinked = True
        if updates or relink:
            params = {"event_id": e["id"], "date": frag["date"], **updates,
                      "_fast": {"inferred": True, "fields": fields}}
            result = run_tool("update_event", params)
            if not result.get("ok"):
                logger.warning("location writer: updating a block failed: %s",
                               (result.get("error") or {}).get("code"))
    if relinked:
        ref = {k: v for k, v in ref.items() if k != "card"}
        if spec.card:
            ref["card"] = spec.card
    return ref


def apply_blocks(rec: dict[str, Any], specs: list[BlockSpec], *, run_tool: Callable[[str, dict], dict],
                 events, tz: str, vault=None, cards: CardIndex | None = None) -> dict[str, Any]:
    zone = ZoneInfo(tz)
    specs = [replace(s, card=card_ref(cards, s.name)) for s in specs]
    blocks: dict[str, dict] = dict(rec.get("blocks") or {})
    previous_merged: dict[str, dict] = dict(rec.get("merged") or {})
    days = _days(specs, rec, zone)
    # Blocks this trip wrote that its record does not know (a crash between
    # the write and the save) are adopted rather than written twice. A
    # proposal of yours it merged with carries its `trip` too: it stays yours.
    held = {f["event_id"] for ref in blocks.values() for f in fragments(ref)}
    # Every block of yours this trip ever merged with, not only last run's: a
    # merge that dropped must never come back as the trip's own (final review #1).
    ever_merged = set(rec.get("ever_merged") or []) | {m["event_id"] for m in previous_merged.values()}
    held |= ever_merged
    for part, ref in _owned_in_store(events, days, rec["id"]).items():
        if part not in blocks and not any(f["event_id"] in held for f in fragments(ref)):
            blocks[part] = ref
    _rekey_legs({"blocks": blocks}, specs, events, zone)
    owned = {f["event_id"] for ref in blocks.values() for f in fragments(ref)}
    card_paths = frozenset(p for s in specs if s.card and (p := _card_path(cards, {"card": s.card})))
    claimed = {f"stop:{sid}": info["from_block"] for sid, info in (rec.get("stops") or {}).items()
               if info.get("from_block")}
    by_event = {m["event_id"]: m for m in previous_merged.values()}
    users = _user_blocks(events, days, rec["id"], owned, zone, cards, card_paths, by_event)
    matches = _match(specs, users, zone, claimed, cards)

    # A pending part that left the plan goes before the new blocks are made; its
    # photos go to the planned block that replaces it (spec §9), else to the note.
    planned = {s.part for s in specs}
    homeless: list[tuple[str, dt.datetime, dt.datetime, list[dict]]] = []
    for part in [p for p in blocks if p not in planned]:
        ref = blocks[part]
        if ref.get("gone"):
            continue
        loaded = [e for _, e in _load(events, ref) if e is not None]
        span = _interval(_parse(loaded[0].get("start_time"), zone) if loaded else None,
                         _parse(loaded[-1].get("end_time"), zone) if loaded else None)
        photos = _delete_if_pending(events, ref)
        if photos is not None:
            blocks.pop(part)
            if photos and span is not None:
                homeless.append((part, span[0], span[1], photos))
            elif photos:
                homeless.append((part, None, None, photos))
    rehomed: dict[str, list[dict]] = {}
    for part, start, end, photos in homeless:
        target = _replacement(part, start, end, specs)
        if target is not None:
            rehomed.setdefault(target, []).extend(photos)
        elif start is not None and vault is not None:
            embed_photos_in_note(vault, start.astimezone(zone).date(), photos)

    merged: dict[str, dict] = {}
    for spec in specs:
        carried: list[dict] = []
        if spec.part in matches:
            day, e = matches[spec.part]
            if e["id"] in by_event:             # matched as it was before the fill: merge into it as stored
                e = _find(events, day, e["id"]) or e
            if spec.part in blocks and not blocks[spec.part].get("gone"):
                photos = _delete_if_pending(events, blocks[spec.part])
                if photos is not None:
                    blocks.pop(spec.part)
                    _carry_photos(events, day, e["id"], photos)
            merged[spec.part] = _merge(rec, spec, day, e, by_event.get(e["id"]), run_tool, zone)
            continue
        ref = blocks.get(spec.part)
        if ref is not None:
            kept = _update_owned(rec, spec, ref, events, run_tool, zone, carried, cards_known=cards is not None)
            if kept is not None:
                blocks[spec.part] = kept
                continue
            blocks.pop(spec.part)
        created = _create(rec, spec, run_tool, events, zone, carried)
        if created is not None:
            blocks[spec.part] = created

    for part, photos in rehomed.items():
        if part in merged:
            _carry_photos(events, merged[part]["date"], merged[part]["event_id"], photos)
        elif part in blocks and not blocks[part].get("gone"):
            first = fragments(blocks[part])[0]
            _carry_photos(events, first["date"], first["event_id"], photos)
    for part in list(blocks):
        if part not in planned or part in merged:
            ref = blocks[part]
            if ref.get("gone") or _delete_if_pending(events, ref) is not None:
                blocks.pop(part)
    still = {m["event_id"] for m in merged.values()}
    for m in previous_merged.values():
        if m["event_id"] not in still and m["event_id"] not in owned:
            _let_go(events, m, rec["id"])
    rec["blocks"] = blocks
    rec["merged"] = merged
    rec["ever_merged"] = sorted(ever_merged | still)
    return rec
