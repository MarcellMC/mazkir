"""One tracker event, handled end to end (trips spec §5, §6).

The worker thread calls `handle_event` for each event, in order:
- **LEFT**: an ongoing "Trip" block appears in /day.
- **STOPPED**: a place you named names the stop silently; any other stop is
  asked about once, with the model's guesses about the place as buttons and
  "Later" to answer at home. A pause spot is skipped with no model call. The
  trip's own activity never names a stop (2026-11-14).
- **LEFT_STOP**: an unsent question is withdrawn. A stop you left unanswered
  stays unnamed, with no block of its own.
- **BACK_HOME**: the trip gets a purpose (or one question), its blocks are
  finalised, and the arrival message is queued.

`apply_answer` takes your answer, from a button or from the agent's
`set_trip_purpose`, and re-plans the blocks.

Every decision writes one line to the decision log. It holds names,
distances and ids only, never coordinates.
"""

from __future__ import annotations

import datetime as dt
import logging
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from opentelemetry.trace import Status, StatusCode

from src.services.cards.index import CardIndex
from src.services.fast_lane.places import (PAUSE_KIND, add_pause_spot, learn_place, load_places, match_place,
                                           nearest)
from src.services.geo import haversine_m
from src.services.location.context import gather_context, place_card_lines
from src.services.location.decide import Decision, Option, decide
from src.services.location.edits import _settle_legs, absorb_added, ended_at, trip_of, window_end
from src.services.location.guess import Guess, describe_trip, guess
from src.services.location.history import load_confirmed, score_history
from src.services.location.map_lookup import map_area, map_near, street_named
from src.services.location.messages import arrival_receipt, question_receipt
from src.services.location.model import TrackerEvent, Trip, safe_error
from src.services.location.names import canonical, known_names, name_key, title_for
from src.services.location.activities import MOVING
from src.services.location.records import new_record, next_version
from src.services.location.visits import earlier_visits
from src.services.location.writer import apply_blocks, name_stops_from_yours, plan_blocks
from src.tracing_setup import get_tracer

logger = logging.getLogger(__name__)

STALE_QUESTION = dt.timedelta(minutes=10)
MAP_CLOSE_M = 15.0                     # a map place this close is "what is here" (map spec §5.2, §5.4)


@dataclass
class TripDeps:
    records: Any
    outbox: Any
    places_path: Path
    labels_dir: Path
    run_tool: Callable[[str, dict], dict]
    events: Any
    vault: Any
    claude: Any
    conversations_dir: Path
    tz: str
    model: str
    timeout_s: float
    boundary_hour: int
    chat_id: Callable[[], int | None]
    now: Callable[[], dt.datetime]
    log: Callable[[dict], None]
    derived_dir: Path | None = None
    map_index: Path | None = None      # the local map copy (map spec); None: no map, stops asked as before
    raw_dir: Path | None = None        # data/locations/raw: the points an edit's stop centre comes from
    calendar: Any = None               # CalendarService: an edit cancels the Google entry of a block it drops
    cards: CardIndex | None = None     # memory cards: a plan of the trip's card is the trip (writer `_match`)
    # The runtime's tracker letting its open trip go at a stop (end_trip_at at the stop you are at):
    # (tracker trip id, tracker stop id, record id) -> done. None: no tracker.
    end_trip_in_stay: Callable[[str, str, str], bool] | None = None


def _places(deps: TripDeps):
    return load_places(deps.places_path)


def _known(deps: TripDeps, confirmed) -> dict:
    """The names you already use: your confirmed purposes, then your habits and their aliases."""
    try:
        habits = deps.vault.list_active_habits() if deps.vault is not None else []
    except Exception:
        logger.warning("location names: habits unavailable")
        habits = []
    return known_names([c.purpose for c in sorted(confirmed, key=lambda c: c.start, reverse=True)], habits)


def _place_lines(deps: TripDeps, trip: Trip, stop) -> list[tuple[str, str]]:
    """Cards of the places the trip has stopped at so far (and this stop), home left out."""
    if deps.cards is None:
        return []
    ids = [s.place_id for s in trip.stops if s.place_id and (stop is None or s.start <= stop.start)]
    if stop is not None and stop.place_id:
        ids.append(stop.place_id)
    try:
        return place_card_lines(deps.cards, ids)
    except Exception as exc:                  # a card trouble must never cost the guess
        logger.warning("place cards unavailable for the guess: %s", type(exc).__name__)
        return []


def _guess(subject: str, trip: Trip, stop, deps: TripDeps, places, *, trip_purpose: str | None = None,
           visits: int = 0, map_places=None) -> tuple[list[Guess], list[dict], list]:
    now = deps.now()
    confirmed = load_confirmed(deps.labels_dir, deps.records, deps.events, deps.tz, now)
    history = score_history(trip, confirmed, now, deps.tz, stop=stop)
    if subject == "stop":
        # What a stop is, is a place you went to. A purpose that is the moving
        # itself (a walk) is the trip's, and would name the stop after the trip.
        history = [h for h in history if h.destination]
    if deps.claude is None:
        return [], [{"purpose": None, "reason": "no model configured"}], history
    lines = gather_context(now, vault=deps.vault, events=deps.events, conversations_dir=deps.conversations_dir,
                           chat_id=deps.chat_id(), tz=deps.tz, place_lines=_place_lines(deps, trip, stop))
    kept, dropped = guess(subject, describe_trip(trip, stop, places, now, deps.tz, visits=visits), history, lines,
                          deps.claude, model=deps.model, timeout_s=deps.timeout_s, map_places=map_places)
    known = _known(deps, confirmed)
    kept = [replace(g, purpose=canonical(g.purpose, known)) for g in kept]
    if subject == "stop":
        # In code, not only in the prompt: on 14 Nov the model named both stops
        # of a dog walk "Dog walking", from the message saying so.
        trip_key = name_key(trip_purpose) if trip_purpose else None
        about_place = []
        for g in kept:
            if not g.destination:
                dropped.append({"purpose": g.purpose, "reason": "about the trip, not the place"})
            elif trip_key is not None and name_key(g.purpose) == trip_key:
                dropped.append({"purpose": g.purpose, "reason": "the trip's own purpose"})
            else:
                about_place.append(g)
        kept = about_place
    return kept, dropped, history


def _log(deps: TripDeps, event: str, rec: dict, stop_id: str | None = None, history=(), guesses=(),
         dropped=(), decision: Decision | None = None, extra: dict | None = None) -> None:
    line = {
        "event": event, "trip_id": rec["id"], "stop_id": stop_id,
        "history": [{"id": h.id, "purpose": h.purpose, "score": h.score} for h in history],
        "guesses": [{"purpose": g.purpose, "likelihood": g.likelihood, "history_id": g.history_id,
                     "cites": list(g.cites), "destination": g.destination} for g in guesses],
        "dropped": list(dropped),
        "decision": ({"action": decision.action, "name": decision.name, "destination": decision.destination,
                      "options": [o.name for o in decision.options], "reason": decision.reason}
                     if decision else None),
        "blocks": {part: ref.get("event_id") for part, ref in (rec.get("blocks") or {}).items()},
        "merged": {part: m.get("event_id") for part, m in (rec.get("merged") or {}).items()},
        **(extra or {}),
    }
    try:
        deps.log(line)
    except Exception:
        logger.exception("location decision log failed")


def _stop_info(rec: dict, stop_id: str) -> dict:
    return rec["stops"].setdefault(stop_id, {"status": "unnamed", "name": None, "place": None,
                                             "options": [], "asked_at": None})


def _on_stopped(rec: dict, ev: TrackerEvent, deps: TripDeps, places) -> None:
    sid = ev.stop_id
    if sid in rec["stops"]:
        return                                     # handled already: never ask twice
    # The place id is written on the tracker's own trip, never on the overlay:
    # writing trip_of's result back would apply every edit twice.
    base = Trip.from_dict(rec["trip"])
    base_stop = base.stop(sid)
    info = _stop_info(rec, sid)
    # From places.json as it is now, not the tracker's start-up copy: a pause
    # spot or a place learned an hour ago counts at once.
    known = nearest(base_stop.lat, base_stop.lng, [p for p in places if p.id != "home"]) if base_stop else None
    if known is not None and base_stop.place_id != known.id:
        base_stop.place_id = known.id
        rec["trip"] = base.to_dict()
    trip = trip_of(rec)
    stop = trip.stop(sid)
    if known is not None and known.kind == PAUSE_KIND:
        _log(deps, ev.kind, rec, sid, decision=Decision("quiet", reason="pause spot"))
        return
    visits = earlier_visits(stop, rec["id"], trip.left_at, deps.records, deps.derived_dir, deps.now())
    info["visits"] = visits
    mapped, area = [], None
    if known is not None:
        # Your place names it (decide below): nothing to look up or guess.
        guesses, dropped, history = [], [], []
    else:
        mapped, area = _map(stop, deps)
        info["map"] = [m.to_dict() for m in mapped]
        info["area"] = area
        guesses, dropped, history = _guess("stop", trip, stop, deps, places,
                                           trip_purpose=(rec.get("purpose") or {}).get("name"), visits=visits,
                                           map_places=mapped if deps.map_index is not None else None)
    # A street is context for the model, never a button: "what's this?" [Yesod HaMa'ala] answers nothing.
    places_only = [m for m in mapped if m.group == "place"]
    close = [m for m in places_only if m.distance_m <= MAP_CLOSE_M][:3] or places_only[:1]
    map_options = [Option(m.label, m.label, m.osm) for m in close]
    # A STOPPED handled long after it happened (the server was down, or the
    # inbox is replaying) is about a stop you have likely left: never ask it
    # live then. It waits for the arrival message as a ? line with the same
    # options (spec §5): the same question, asked once, at home.
    fresh = (deps.now() - ev.ts) <= STALE_QUESTION
    if base_stop is not None:
        guesses = _here_only(guesses, base_stop, places, dropped)
    # History is what you did on other trips: context for the model, never a
    # button at a stop (2026-12-02: "Dog walk" offered at 4 am, 22 km away).
    d = decide(guesses, [], known_place=known, may_ask=True,
               at_stop=True, map_options=map_options)
    if d.action == "name":
        info.update(status="named", name=d.name, place=d.destination or (known.name if known else None))
    elif d.action == "ask" and not fresh:
        info.update(status="later", options=[o.to_dict() for o in d.options])
        d = Decision("later", options=d.options, reason="handled late: asked at home")
    elif d.action == "ask":
        info.update(status="asked", options=[o.to_dict() for o in d.options], asked_at=deps.now().isoformat())
        receipt = question_receipt(rec, sid, list(d.options), deps.now(), deps.tz,
                                   place_name=known.name if known else None, visits=visits,
                                   map_label=mapped[0].label if mapped and mapped[0].distance_m <= MAP_CLOSE_M
                                   else None, area=area)
        # Saved before queueing, and queued by key: a crash in between can
        # replay this event, but never send the question twice.
        deps.records.save(rec)
        deps.outbox.add("question", receipt, rec["id"], key=question_key(rec["id"], sid), stop=sid)
    _log(deps, ev.kind, rec, sid, history, guesses, dropped, d, extra={"map": info.get("map") or []})


ELSEWHERE_SLACK_M = 50.0


def _here_only(guesses: list[Guess], stop, places, dropped: list) -> list[Guess]:
    """Drop a guess naming a place of yours that is somewhere else: this stop is not there."""
    kept = []
    for g in guesses:
        place = match_place(g.destination, places) if g.destination else None
        if (place is not None and place.lat is not None and place.lng is not None
                and haversine_m(stop.lat, stop.lng, place.lat, place.lng)
                > (place.radius_m or 0.0) + ELSEWHERE_SLACK_M):
            dropped.append({"purpose": g.purpose, "reason": f"{place.name} is elsewhere"})
            continue
        kept.append(g)
    return kept


def _map(stop, deps: TripDeps):
    """The map places at this stop and its area name: a local file read, never a network call."""
    if deps.map_index is None or stop is None:
        return [], None
    with get_tracer().start_as_current_span("location.map.lookup", record_exception=False,
                                            set_status_on_exception=False) as span:
        mapped = map_near(deps.map_index, stop.lat, stop.lng, stop.spread_m)
        area = map_area(deps.map_index, stop.lat, stop.lng)
        span.set_attribute("count", len(mapped))
        if mapped:
            span.set_attribute("top_distance_m", mapped[0].distance_m)
    return mapped, area


def question_key(trip_id: str, stop_id: str) -> str:
    return f"q:{trip_id}:{stop_id}"


def _on_left_stop(rec: dict, ev: TrackerEvent, deps: TripDeps, places) -> None:
    sid = ev.stop_id
    # A question no point carried to you before you left is not asked any more.
    # Unanswered, it stays unnamed and gets no block (the user's rule): no
    # second guess once you have left.
    deps.outbox.withdraw(question_key(rec["id"], sid))
    _later_if_asked(rec, sid)
    _log(deps, ev.kind, rec, sid)


def _later_if_asked(rec: dict, sid: str) -> None:
    """An asked stop nobody answered waits for the arrival message as a ? line."""
    info = (rec.get("stops") or {}).get(sid)
    if info and info.get("status") == "asked" and not info.get("answered"):
        info["status"] = "later"


def _name_from_your_block(rec: dict, deps: TripDeps) -> None:
    """A block of yours that the trip merged with names the trip: your words win."""
    merged = (rec.get("merged") or {}).get("trip")
    if not merged or (rec.get("purpose") or {}).get("source") == "answer":
        return
    e = next((x for x in deps.events.get_events(merged["date"]) if x.get("id") == merged["event_id"]), None)
    if e and e.get("name"):
        rec["purpose"] = {"name": e["name"], "destination": None, "source": "user_block"}
        rec["confirmed"] = True


def _on_back_home(rec: dict, ev: TrackerEvent, deps: TripDeps, places) -> None:
    close_trip(rec, deps, places, ev.kind)


def close_trip(rec: dict, deps: TripDeps, places, event: str = "BACK_HOME") -> None:
    """The trip is over (home, or an edit cut it): questions wait for the arrival message, and it asks why."""
    rec["closed"] = True
    for sid in rec.get("stops") or {}:
        deps.outbox.withdraw(question_key(rec["id"], sid))
        _later_if_asked(rec, sid)
    _apply(rec, deps, places)
    _name_from_your_block(rec, deps)
    if (rec.get("purpose") or {}).get("name") or rec.get("trip_question"):
        _log(deps, event, rec, decision=Decision("name", (rec.get("purpose") or {}).get("name"),
                                                 reason="already named"))
        return
    trip = trip_of(rec)
    guesses, dropped, history = _guess("trip", trip, None, deps, places)
    d = decide(guesses, history, known_place=None, may_ask=True)
    best = _best_guess(guesses, history)
    if best is not None:
        # Named from the best guess, never approved (2026-12-02, the user's
        # rule: "don't approve automatically", not "don't name"). The other
        # options stay as buttons; ✓ approves, ✎ or a reply corrects.
        rec["purpose"] = {"name": best.name, "destination": best.destination, "source": "guess"}
        rest = [o for o in d.options if name_key(o.name) != name_key(best.name)]
        rec["trip_question"] = {"options": [o.to_dict() for o in rest], "asked_at": deps.now().isoformat(),
                                "guessed": True}
        _apply(rec, deps, places)
        d = Decision("name", best.name, best.destination, tuple(rest), reason="best guess, pending")
    elif d.action == "ask":
        rec["trip_question"] = {"options": [o.to_dict() for o in d.options], "asked_at": deps.now().isoformat()}
    _log(deps, event, rec, None, history, guesses, dropped, d)


HISTORY_NAMES = 0.75                   # a history candidate this good names a trip with no live guess


def _best_guess(guesses: list[Guess], history) -> Option | None:
    """What the trip most likely was: a strong guess, then a plausible one, then history that fits well."""
    for level in ("strong", "plausible"):
        g = next((g for g in guesses if g.likelihood == level), None)
        if g is not None:
            return Option(g.purpose, g.destination)
    top = next(iter(history), None)
    if top is not None and top.score >= HISTORY_NAMES:
        return Option(top.purpose, top.destination)
    return None


def _apply(rec: dict, deps: TripDeps, places) -> None:
    # A block of yours that is what a stop was names it (trip activities spec §3):
    # that stop is answered, so its question is withdrawn.
    for sid in name_stops_from_yours(rec, deps.events, deps.tz):
        deps.outbox.withdraw(question_key(rec["id"], sid))
    apply_blocks(rec, plan_blocks(rec, places), run_tool=deps.run_tool, events=deps.events, tz=deps.tz,
                 vault=deps.vault, cards=deps.cards)


def _refresh_arrival(rec: dict, deps: TripDeps) -> None:
    """Queue the arrival message once; while unsent, keep it up to date."""
    if not rec.get("closed"):
        return
    receipt = arrival_receipt(rec, deps.events, deps.tz)
    item = rec.get("arrival_item")
    if item is None:
        rec["arrival_item"] = deps.outbox.add("arrival", receipt, rec["id"])
    else:
        deps.outbox.update(item, receipt)


def handle_event(ev: TrackerEvent, deps: TripDeps) -> None:
    if ev.trip is None:
        return
    # Not recorded by OTel itself: its exception event carries the message,
    # and a message could quote a coordinate.
    with get_tracer().start_as_current_span("location.trip.decide", record_exception=False,
                                            set_status_on_exception=False) as span:
        span.set_attribute("location.event", ev.kind)
        try:
            with deps.records.lock_for(ev.trip.id):
                _handle(ev, deps)
        except Exception as exc:
            # The type and where, never the message: it could quote a coordinate.
            span.set_status(Status(StatusCode.ERROR, safe_error(exc)))
            raise


def _handle(ev: TrackerEvent, deps: TripDeps) -> None:
    # The records a split made of this trip are locked in trip order, as
    # `edits` takes them, so the two can never wait on each other.
    with ExitStack() as held:
        rec = _route(ev, deps, held)
        if rec is not None and rec.get("joined_into"):
            rec["trip"] = ev.trip.to_dict()
            deps.records.save(rec)
            _log(deps, ev.kind, rec, ev.stop_id, extra={"skipped": "joined into another trip"})
            return
        end = ended_at(rec) if rec is not None else None
        if end is not None and ev.ts >= end:
            # You ended the trip at a stop (end_trip_at): what the tracker saw from
            # there on is a stay, not this trip. Its trip is kept current; the
            # overlay keeps the record to its part, and nothing is asked or written.
            last = rec.get("last_event_ts")
            if not last or ev.ts >= dt.datetime.fromisoformat(last):
                rec["trip"] = ev.trip.to_dict()
                rec["last_event_ts"] = ev.ts.isoformat()
                deps.records.save(rec)
            _log(deps, ev.kind, rec, ev.stop_id, extra={"skipped": "after the trip's end"})
            return
        _handle_on(rec, ev, deps)


def _route(ev: TrackerEvent, deps: TripDeps, held: ExitStack) -> dict | None:
    """The record an event belongs to: a trip you split goes on in the record it was split into.

    Follows `split_into` while the event is at or after a record's cut, and
    gives every record of the chain the tracker's trip as it is now: each
    one's window edit keeps it to its own part.
    """
    rec = deps.records.get(ev.trip.id)
    chain: list[dict] = []
    while rec is not None and all(r["id"] != rec["id"] for r in chain):
        chain.append(rec)
        nxt = rec.get("split_into")
        if not nxt:
            break
        held.enter_context(deps.records.lock_for(nxt))
        rec = deps.records.get(nxt)
    if not chain:
        return None
    target = next((r for r in chain
                   if not (r.get("split_into") and (cut := window_end(r)) is not None and ev.ts >= cut)), chain[-1])
    for r in chain:
        if r is target or (r.get("last_event_ts") and ev.ts < dt.datetime.fromisoformat(r["last_event_ts"])):
            continue
        r["trip"] = ev.trip.to_dict()
        r["last_event_ts"] = ev.ts.isoformat()
        deps.records.save(r)
    return target


def _handle_on(rec: dict | None, ev: TrackerEvent, deps: TripDeps) -> None:
    places = _places(deps)
    if rec is not None and rec.get("last_event_ts") and ev.ts < dt.datetime.fromisoformat(rec["last_event_ts"]):
        # An older event replayed after newer ones (a failed one, from the
        # inbox) would rewind the trip: reopen stops, drop later parts.
        _log(deps, ev.kind, rec, ev.stop_id, extra={"skipped": "older than the record"})
        return
    rec = rec or new_record(ev.trip)
    rec["trip"] = ev.trip.to_dict()
    rec["last_event_ts"] = ev.ts.isoformat()
    for absorbed in absorb_added(rec, deps):
        _log(deps, "ABSORB", rec, absorbed["stop_ids"][1], extra=absorbed)
    if ev.kind == "STOPPED":
        _on_stopped(rec, ev, deps, places)
    elif ev.kind == "LEFT_STOP":
        _on_left_stop(rec, ev, deps, places)
    elif ev.kind == "BACK_HOME":
        _on_back_home(rec, ev, deps, places)
    elif ev.kind == "LEFT":
        _log(deps, ev.kind, rec)
    _apply(rec, deps, places)
    if ev.kind != "BACK_HOME":
        _name_from_your_block(rec, deps)
    _refresh_arrival(rec, deps)
    # A stop begun or ended, the trip home: its parts (and their order) changed,
    # so a card drawn before must not address them by index (ruling R17).
    next_version(rec)
    deps.records.save(rec)


def defer_stop(trip_id: str, stop_id: str, deps: TripDeps) -> dict[str, Any]:
    """"Later": the stop's question waits for the arrival message. Raises KeyError for an unknown trip or stop."""
    with deps.records.lock_for(trip_id):
        rec = deps.records.get(trip_id)
        if rec is None or trip_of(rec).stop(stop_id) is None:
            raise KeyError(stop_id if rec else trip_id)
        info = _stop_info(rec, stop_id)
        if info["status"] in ("asked", "unnamed") and not info.get("answered"):
            info["status"] = "later"
        _refresh_arrival(rec, deps)
        deps.records.save(rec)
        _log(deps, "LATER", rec, stop_id)
        return rec


def apply_answer(trip_id: str, stop_id: str | None, purpose: str | None, place: str | None, deps: TripDeps,
                 *, pause: bool = False, osm: str | None = None, source: str = "answer",
                 activity: str | None = None) -> dict[str, Any]:
    """Your answer to a question about a stop or the whole trip. Raises KeyError for an unknown trip or stop.

    An answer about a trip since joined into another goes to that one, its
    stop by the id the join gave it.
    """
    trip_id, stop_id = joined_target(trip_id, stop_id, deps)
    with deps.records.lock_for(trip_id):
        return _answer(trip_id, stop_id, purpose, place, deps, pause, osm, source, activity)


def joined_target(trip_id: str, stop_id: str | None, deps: TripDeps) -> tuple[str, str | None]:
    """The trip (and stop id) a trip joined into another now is: itself when never joined."""
    seen = set()
    rec = deps.records.get(trip_id)
    while rec is not None and rec.get("joined_into") and trip_id not in seen:
        seen.add(trip_id)
        into = deps.records.get(rec["joined_into"])
        if into is None:
            break
        join = next((e for e in reversed(into.get("edits") or [])
                     if e.get("op") == "join" and e.get("other_id") == trip_id), None)
        if stop_id is not None:
            stop_id = f"{(join or {}).get('prefix') or 'j'}{stop_id}"
        trip_id, rec = into["id"], into
    return trip_id, stop_id


def _map_osm(info: dict, *names: str | None) -> str | None:
    """The map place an answer names, by the same words, among those seen at the stop."""
    keys = {name_key(n) for n in names if n}
    return next((m.get("osm") for m in info.get("map") or [] if name_key(m.get("label") or "") in keys), None)


def _answer(trip_id: str, stop_id: str | None, purpose: str | None, place: str | None, deps: TripDeps,
            pause: bool, osm: str | None = None, source: str = "answer",
            activity: str | None = None) -> dict[str, Any]:
    rec = deps.records.get(trip_id)
    if rec is None:
        raise KeyError(trip_id)
    trip = trip_of(rec)
    conflict = None
    street = False
    if purpose:
        # Your words, unless they are a name you already use spelled another way.
        confirmed = load_confirmed(deps.labels_dir, deps.records, deps.events, deps.tz, deps.now())
        purpose = canonical(title_for(purpose.strip(), place), _known(deps, confirmed))
    if stop_id is not None:
        stop = trip.stop(stop_id)
        if stop is None:
            raise KeyError(stop_id)
        info = _stop_info(rec, stop_id)
        info["answered"] = True
        if pause:
            add_pause_spot(deps.places_path, stop.lat, stop.lng, stop.spread_m)
            info.update(status="unnamed", name=None, place=None)
        else:
            own = rec.get("purpose") or {}
            if (place and purpose and name_key(purpose) != name_key(place) and own.get("source") in (None, "guess")
                    and MOVING.search(purpose)):
                # "Dog walk" at Dog park Electra: a movement is the trip's, the
                # place is the stop's (2026-12-02). Anything else you did there
                # names the stop, its place a detail (trip activities, 2026-12-19).
                rec["purpose"] = {"name": purpose, "destination": None, "source": "stop_answer"}
                rec["confirmed"] = True
                rec.pop("trip_question", None)
                purpose = place
            info.update(status="named", name=purpose, place=place)
            info.pop("street", None)
            if place and street_named(deps.map_index, place, stop.lat, stop.lng):
                # A street or an address is where the stop was, never a place of yours (spec §7.5).
                info["street"] = True
                street = True
            elif place:
                _, clash = learn_place(deps.places_path, place, stop.lat, stop.lng, stop.spread_m,
                                       osm=osm or _map_osm(info, place, purpose))
                conflict = place if clash else None
    else:
        rec["purpose"] = {"name": purpose, "destination": place, "source": source,
                          **({"activity": activity} if activity else {})}
        # Only a trip-level answer confirms why the trip happened (spec §5.2);
        # naming a stop, or calling it a pause, does not. A name Mazkir built
        # is confirmed by the ✓ that stored it, not here.
        if source == "answer":
            rec["confirmed"] = True
    places = _places(deps)
    # A name can make a stop a leg break (a short named stop, a destination):
    # a leg you approved follows the stop it joins, never left beside its
    # replacement (spec §7.4).
    _settle_legs(rec, deps, places)
    _apply(rec, deps, places)
    _refresh_arrival(rec, deps)
    next_version(rec)                  # a name, a pause: the trip card changed
    deps.records.save(rec)
    _log(deps, "ANSWER", rec, stop_id, extra={"answer": purpose, "pause": pause, "place": place})
    out = {"record": rec, "conflict": conflict}
    if street:
        out["street"] = True
    return out


def options_for(rec: dict, line: str) -> list[Option]:
    if line == "trip":
        return [Option.from_dict(o) for o in (rec.get("trip_question") or {}).get("options") or []]
    return [Option.from_dict(o) for o in ((rec.get("stops") or {}).get(line) or {}).get("options") or []]
