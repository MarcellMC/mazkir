"""↶ on the trip card: take back the last edit (trip card spec §4.3; rulings R8, R19).

Before an undoable op, `snapshot` copies the record keys the op can change
(`KEYS`, read off the writes of `edits.apply_edit`, `pipeline.apply_answer`
and the pause tap) and the stored fields of every block those keys point at
(`state`, `trip`, `proposed`). After it, `push` seals the entry with what the
op left (a fingerprint of the guarded keys, the tracker's last event, the
other record's version for a split or join) and puts it on `rec["undo"]`: at
most 20 entries, none older than 24 h.

`undo` pops the top entry under the trip's lock and puts the record back:
the keys from the snapshot, then the events store made to agree with them,
then the same re-plan `apply_edit` uses (`edits._replan`), then one version
bump. Making the store agree:
- a block the edit made is deleted while it is still only a guess; one you
  ✓'d or corrected since refuses the undo (✓ stays one-way);
- a block the edit cancelled (stored dismissed, its Google entry cancelled)
  gets its stored state back and, when it was approved, its Google entry
  un-cancelled; a Google failure is said in the toast, never fatal;
- a block the edit handed to another part, trip or record gets its own
  `trip` field and `proposed` back;
- a block the edit deleted is dropped from the restored map, so the re-plan
  writes it afresh rather than taking it for one you deleted;
- a block of yours the edit's re-plan merged with gets what location filled
  in it put back, as ✕ does.

What is never taken back: ✓ and ✕ (✕ has `restore_block`), a place an edit
learned or widened in `places.json` other than a place it added (a pause
spot, a newly learned name), which is removed unless another stop uses it.

Refused, with the entry left in place (so `can_undo` is false while it is on
top, and the card offers no ↶): ending an open trip (the tracker was handed
the trip and cannot take it back, R19), splitting an open trip, a split or a
join whose other record changed since, a trip that changed since the edit
(an answer, the agent's edit, the tracker's next event), and a block the edit
made that you ✓'d or corrected since.

Nothing here logs or returns a coordinate: snapshots live in the record on
disk, which holds positions already; toasts are fixed text.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import logging
from contextlib import ExitStack
from typing import Any

from src.services.location.edits import trip_of
from src.services.location.records import next_version

logger = logging.getLogger(__name__)

UNDOABLE = frozenset({"name_trip", "name_stop", "add_stop", "split_stop", "merge_stops", "set_stop_times",
                      "remove_stop", "end_trip_at", "split_trip", "join_trips", "pause"})
# Every record key an undoable op writes. `version` is recorded but never restored: the undo bumps it,
# so a card drawn before the undo is stale. `arrival_item` and `ending` are handled by hand.
KEYS = ("edits", "purpose", "confirmed", "trip_question", "stops", "blocks", "merged", "closed",
        "split_into", "split_from", "joined_into")
# The keys only an edit or an answer changes: one that differs from what the edit left means something
# else (the agent, an answer on the arrival message) changed the trip since, and the snapshot is stale.
# `blocks` and `merged` are reconciled, and `confirmed` follows ✓, so they are not guarded.
GUARDED = ("edits", "purpose", "trip_question", "stops", "closed", "split_into", "split_from", "joined_into")
MAX_ENTRIES = 20
WINDOW = dt.timedelta(hours=24)

NOTHING = "Nothing to undo"
UNDONE = "Undone"
GOOGLE_FAILED = "Undone — Google could not be updated; check the calendar"
ENDED_OPEN = "Can't take back ending a trip that was handed to the tracker; split or join it instead"
SPLIT_OPEN = "Can't take back splitting a trip still going on"
OTHER_CHANGED = "Can't take back a split or join yet; use join or split instead"
CHANGED = "That trip changed since that edit; edit it instead"
KEPT = "A part that edit made was ✓'d or corrected since, so it stays; edit it instead"


# --- reading the stack ------------------------------------------------------------

def _at(entry: dict) -> dt.datetime | None:
    try:
        at = dt.datetime.fromisoformat(entry["at"])
    except (KeyError, TypeError, ValueError):
        return None
    return at if at.tzinfo is not None else None


def live(rec: dict[str, Any], now: dt.datetime) -> list[dict[str, Any]]:
    """The entries still in reach: the last 20, none older than 24 h, oldest first."""
    out = [e for e in rec.get("undo") or [] if (at := _at(e)) is not None and now - at <= WINDOW]
    return out[-MAX_ENTRIES:]


def _fingerprint(rec: dict[str, Any]) -> str:
    body = json.dumps({k: rec.get(k) for k in GUARDED}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(body.encode("utf-8")).hexdigest()


def _events_of(maps: list[dict | None], events) -> dict[str, dict]:
    """The stored fields an undo puts back, by event id, for every block piece the maps point at."""
    from src.services.location.writer import fragments

    out: dict[str, dict] = {}
    for m in maps:
        for ref in (m or {}).values():
            if not isinstance(ref, dict) or ref.get("gone") or not ref.get("event_id") and not ref.get("fragments"):
                continue
            for frag in fragments(ref):
                e = _find(events, frag)
                if e is not None:
                    out[frag["event_id"]] = {"date": frag["date"], "state": e.get("state"),
                                             "trip": e.get("trip"), "proposed": e.get("proposed")}
    return out


def _find(events, frag: dict) -> dict | None:
    return next((e for e in events.get_events(frag["date"]) if e.get("id") == frag["event_id"]), None)


def _record_snapshot(rec: dict[str, Any], deps) -> dict[str, Any]:
    return {"id": rec["id"], "record": {k: copy.deepcopy(rec[k]) for k in KEYS if k in rec},
            "arrival_item": rec.get("arrival_item"), "version": int(rec.get("version") or 0),
            "events": _events_of([rec.get("blocks"), rec.get("merged")], deps.events)}


def _place_ids(deps) -> set[str]:
    from src.services.fast_lane.places import load_places

    return {p.id for p in load_places(deps.places_path)}


# --- taking a snapshot --------------------------------------------------------------

def snapshot(rec: dict[str, Any], deps, op: str, other: dict[str, Any] | None = None) -> dict[str, Any]:
    """The entry for `op`, taken before it runs, under the trip's lock (and the other's, for a join)."""
    entry: dict[str, Any] = {"at": deps.now().isoformat(), "op": op, **_record_snapshot(rec, deps),
                             "places_before": sorted(_place_ids(deps))}
    if rec.get("ending") or (op == "end_trip_at" and not rec.get("closed")):
        entry["refused"] = ENDED_OPEN      # R19: the tracker was handed the trip
    elif op == "split_trip" and not rec.get("closed"):
        entry["refused"] = SPLIT_OPEN
    if other is not None:
        entry["other"] = _record_snapshot(other, deps)
    return entry


def push(entry: dict[str, Any], deps) -> None:
    """Seal the entry with what the op left and put it on the kept record's stack. Called under the lock(s)."""
    records = deps.records
    rec = records.get(entry["id"])
    if rec is None:
        return
    other_id = None
    if entry["op"] == "join_trips" and entry.get("other"):
        # The earlier trip is kept: the entry goes on it, with the joined one as the other.
        if rec.get("joined_into"):
            entry["other"], kept = _swap(entry), records.get(rec["joined_into"])
            if kept is None:
                return
            rec = kept
        other_id = entry["other"]["id"]
    elif entry["op"] == "split_trip" and rec.get("split_into") != entry["record"].get("split_into"):
        other_id = rec["split_into"]
        entry["other"] = {"id": other_id, "new": True}
    if other_id is not None:
        other = records.get(other_id)
        entry["other"].update(version_after=int((other or {}).get("version") or 0),
                              after=_fingerprint(other) if other else None)
    added = _place_ids(deps) - set(entry.pop("places_before"))
    entry.update(places_added=sorted(added), after=_fingerprint(rec), confirmed_after=bool(rec.get("confirmed")),
                 last_event_ts=rec.get("last_event_ts"))
    rec["undo"] = (live(rec, deps.now()) + [entry])[-MAX_ENTRIES:]
    records.save(rec)


def _swap(entry: dict[str, Any]) -> dict[str, Any]:
    """A join tapped on the later trip: the entry's own snapshot becomes the other's, and the other's its own."""
    mine = {k: entry[k] for k in ("id", "record", "arrival_item", "version", "events")}
    theirs = entry["other"]
    entry.update({k: theirs[k] for k in ("id", "record", "arrival_item", "version", "events")})
    return mine


# --- checking -------------------------------------------------------------------------

def refusal(rec: dict[str, Any], deps, now: dt.datetime | None = None) -> tuple[int, str] | None:
    """Why ↶ cannot take back the top entry now, as (status, toast); None when it can.

    The card's `can_undo` is exactly `refusal(...) is None`, so the card never
    offers a ↶ that only answers with a refusal.
    """
    entries = live(rec, now or deps.now())
    if not entries:
        return 409, NOTHING
    entry = entries[-1]
    if entry.get("refused"):
        return 409, entry["refused"]
    if "after" not in entry or _fingerprint(rec) != entry["after"] \
            or rec.get("last_event_ts") != entry.get("last_event_ts"):
        return 409, CHANGED
    other = entry.get("other")
    others: list[dict] = []
    if other:
        o = deps.records.get(other["id"])
        if o is None or int(o.get("version") or 0) != other.get("version_after") or _fingerprint(o) != other.get("after"):
            return 409, OTHER_CHANGED
        others.append(o)
    if _kept_new(entry, [rec, *others], deps):
        return 409, KEPT
    return None


def _snap_ids(entry: dict[str, Any]) -> set[str]:
    ids = set(entry.get("events") or {})
    ids |= set((entry.get("other") or {}).get("events") or {})
    return ids


def _new_refs(entry: dict[str, Any], recs: list[dict], deps) -> list[tuple[str, dict]]:
    """(part, ref) of each block the edit (or its re-plan) made: none of its pieces were in a snapshot."""
    from src.services.location.writer import fragments

    known = _snap_ids(entry)
    out = []
    for r in recs:
        for part, ref in (r.get("blocks") or {}).items():
            if ref.get("gone"):
                continue
            if all(f["event_id"] not in known for f in fragments(ref)):
                out.append((part, ref))
    return out


def _new_merges(entry: dict[str, Any], recs: list[dict]) -> list[dict]:
    known = _snap_ids(entry)
    return [m for r in recs for m in (r.get("merged") or {}).values() if m.get("event_id") not in known]


def _droppable(e: dict) -> bool:
    """A block the edit made that the undo may delete: still a guess, or one you ✕'d that never reached Google."""
    from src.services.approval import resolve_state

    if e.get("user_set"):
        return False
    state = resolve_state(e)
    return state == "pending" or (state == "dismissed" and not (e.get("source_ids") or {}).get("calendar_id"))


def _kept_new(entry: dict[str, Any], recs: list[dict], deps) -> bool:
    from src.services.location.writer import fragments

    for _, ref in _new_refs(entry, recs, deps):
        for frag in fragments(ref):
            e = _find(deps.events, frag)
            if e is not None and not _droppable(e):
                return True
    return any(m.get("confirmed") and not m.get("rejected") for m in _new_merges(entry, recs))


# --- taking it back -----------------------------------------------------------------

def undo(trip_id: str, deps) -> str:
    """Take back the top entry of `trip_id`'s stack. Returns the toast; raises Refusal. Holds the lock(s)."""
    with ExitStack() as held:
        held.enter_context(deps.records.lock_for(trip_id))
        rec = deps.records.get(trip_id)
        if rec is None:
            raise KeyError(trip_id)
        entries = live(rec, deps.now())
        other_id = (entries[-1].get("other") or {}).get("id") if entries else None
        if other_id:
            # The other record is the later one, for a split and a join alike: trip order, as edits locks.
            held.enter_context(deps.records.lock_for(other_id))
            rec = deps.records.get(trip_id)
        why = refusal(rec, deps)
        if why is not None:
            raise Refusal(*why)
        entry = live(rec, deps.now())[-1]
        other = deps.records.get(other_id) if other_id else None
        after_id = None
        if entry["op"] == "split_trip" and other is not None and other.get("split_into"):
            after_id = other["split_into"]             # a split of a split: the record after the two
            held.enter_context(deps.records.lock_for(after_id))
        failed = _take_back(rec, entry, other, deps)
        if after_id:
            after = deps.records.get(after_id)
            if after is not None:
                after["split_from"] = rec["id"]
                next_version(after)
                deps.records.save(after)
        return GOOGLE_FAILED if failed else UNDONE


class Refusal(Exception):
    def __init__(self, status: int, toast: str):
        super().__init__(toast)
        self.status = status
        self.toast = toast


def _take_back(rec: dict[str, Any], entry: dict[str, Any], other: dict[str, Any] | None, deps) -> bool:
    from src.services.location import edits, pipeline
    from src.services.location.writer import _delete_if_pending

    recs = [rec] + ([other] if other is not None else [])
    # 1. What the edit made: deleted while still a guess (refusal() checked none is kept).
    homeless: list[tuple[str, str, list[dict]]] = []
    for r in recs:
        for part, ref in _new_refs(entry, [r], deps):
            head = _find(deps.events, _frags(ref)[0])
            photos = _delete_if_pending(deps.events, ref)
            if photos is None:
                # One you ✕'d (refusal() let through only that): gone with the edit that made it.
                photos = []
                for frag in _frags(ref):
                    e = _find(deps.events, frag)
                    if e is not None:
                        photos += e.get("photos") or []
                        deps.events.delete_event(frag["date"], frag["event_id"])
            if photos:
                homeless.append((part, (head or {}).get("start_time") or _frags(ref)[0]["date"], photos))
    for m in _new_merges(entry, recs):
        _unmerge(m, deps)
    current = {f["event_id"]: ref for r in recs for ref in (r.get("blocks") or {}).values() for f in _frags(ref)}

    # 2. The records' own keys.
    confirmed = bool(rec.get("confirmed"))
    _restore_keys(rec, entry)
    if confirmed != entry.get("confirmed_after"):
        rec["confirmed"] = confirmed                  # a ✓ since: one-way
    second = entry.get("other") or {}
    if other is not None and not second.get("new"):
        _restore_keys(other, second)
        other["arrival_item"] = second.get("arrival_item")

    # 3. The store made to agree with the restored maps.
    failed = False
    for r, snap in [(rec, entry)] + ([(other, second)] if other is not None and not second.get("new") else []):
        failed |= _reconcile(r, snap.get("events") or {}, current, deps)

    # 4. A record the split made goes; the re-plans put everything else back.
    if other is not None and second.get("new"):
        for sid in other.get("stops") or {}:
            deps.outbox.withdraw(pipeline.question_key(other["id"], sid))
        deps.outbox.remove(other.get("arrival_item"))
        deps.records.delete(other["id"])
    edits._replan(rec, deps)
    if other is not None and not second.get("new"):
        edits._replan(other, deps)
        next_version(other)
        deps.records.save(other)
    _rehome(rec, homeless, deps)
    rec["undo"] = live(rec, deps.now())[:-1]
    pipeline._log(deps, "UNDO", rec, extra={"op": entry["op"]})
    next_version(rec)
    deps.records.save(rec)
    # 5. Places the edit added (a pause spot, a newly learned name), unless a stop still uses them.
    # Best effort: the undo is saved already, and a place kept is the safe way to fail.
    try:
        _drop_places(entry.get("places_added") or [], rec, deps)
    except Exception as exc:
        logger.warning("undo: kept the places the edit added: %s", type(exc).__name__)
    return failed


def _frags(ref: dict) -> list[dict]:
    from src.services.location.writer import fragments

    return fragments(ref)


def _restore_keys(rec: dict[str, Any], snap: dict[str, Any]) -> None:
    saved = snap["record"]
    for key in KEYS:
        if key in saved:
            rec[key] = copy.deepcopy(saved[key])
        else:
            rec.pop(key, None)
    rec.pop("ending", None)


def _reconcile(rec: dict[str, Any], saved: dict[str, dict], current: dict[str, dict], deps) -> bool:
    """Put each restored block's stored fields back; drop refs to blocks the edit deleted. True: Google failed."""
    failed = False
    blocks = rec.get("blocks") or {}
    for part in list(blocks):
        ref = blocks[part]
        if ref.get("gone"):
            continue
        frags = _frags(ref)
        loaded = [(f, _find(deps.events, f)) for f in frags]
        if any(e is None for _, e in loaded):
            if not any(f["event_id"] in current for f in frags):
                # Mazkir deleted it (a guess the edit's re-plan dropped): written afresh by the re-plan.
                blocks.pop(part)
            continue                                  # you deleted it since: the writer keeps it deleted
        was_cancelled = any(current.get(f["event_id"], {}).get("cancelled") for f in frags)
        if was_cancelled and not ref.get("cancelled"):
            failed |= _uncancel(loaded, saved, deps)
        for frag, e in loaded:
            snap = saved.get(frag["event_id"])
            if snap is None:
                continue
            updates = {k: snap[k] for k in ("trip", "proposed") if e.get(k) != snap[k]}
            if updates:
                deps.events.update_event(date=frag["date"], event_id=frag["event_id"], updates=updates)
    for m in (rec.get("merged") or {}).values():
        e = _find(deps.events, m) if m.get("event_id") else None
        snap = saved.get(m.get("event_id"))
        if e is not None and snap is not None and e.get("trip") != snap["trip"]:
            deps.events.update_event(date=m["date"], event_id=m["event_id"], updates={"trip": snap["trip"]})
    return failed


def _uncancel(loaded: list[tuple[dict, dict]], saved: dict[str, dict], deps) -> bool:
    """A block the edit cancelled: its stored state back and, when it had been ✓'d, its Google entry restored."""
    from src.services.async_bridge import maybe_await

    failed = False
    for frag, e in loaded:
        snap = saved.get(frag["event_id"]) or {}
        state = snap.get("state")
        if e.get("state") == state:
            continue
        google = (e.get("source_ids") or {}).get("calendar_id")
        if google and state != "dismissed" and e.get("calendar") in (None, "Mazkir"):
            calendar = getattr(deps, "calendar", None)
            try:
                ok = bool(calendar is not None and maybe_await(calendar.uncancel_event(google)))
            except Exception:
                ok = False
            failed = failed or not ok
        deps.events.update_event(date=frag["date"], event_id=frag["event_id"], updates={"state": state})
    return failed


def _unmerge(m: dict[str, Any], deps) -> None:
    """A block of yours the edit's re-plan merged with: what location filled is put back, as ✕ does."""
    if m.get("rejected") or _find(deps.events, m) is None:
        return
    restore = {**(m.get("filled") or {}), **(m.get("filled_precision") or {}), "trip": None}
    deps.events.update_event(date=m["date"], event_id=m["event_id"], updates=restore)


def _drop_places(ids: list[str], rec: dict[str, Any], deps) -> None:
    """Drop the places the edit added, unless a stop still uses them; then the cards Mazkir made for them.

    Under the places write lock, so a place learned meanwhile is never lost.
    The JSON goes first: a crash before the card is deleted leaves a card
    pointing at nothing, never an entry with no name. A card edited since, or
    a hand-made one the place was linked to, is kept (`delete_created`).
    """
    from src.services.cards import place_cards
    from src.services.fast_lane.places import match_place, places_for_write, save_places

    if not ids:
        return
    with places_for_write(deps.places_path) as places:
        used: set[str] = set()
        named: list[str] = []
        for r in deps.records.all():
            for s in (r.get("trip") or {}).get("stops") or []:
                if s.get("place_id"):
                    used.add(s["place_id"])
            named += [i.get("place") for i in (r.get("stops") or {}).values()
                      if isinstance(i, dict) and i.get("place")]
        for name in named:
            hit = match_place(name, places)
            if hit is not None:
                used.add(hit.id)
        present = {p.id for p in places if not p.card_only}
        dropped = {i for i in ids if i in present and i not in used}
        if not dropped:
            return
        save_places(deps.places_path, [p for p in places if p.id not in dropped], drop=dropped)
        for pid in sorted(dropped):
            place_cards.delete_created(pid)


def _rehome(rec: dict[str, Any], homeless: list[tuple[str, str, list[dict]]], deps) -> None:
    """Photos of a guess the undo deleted: onto the restored block of the same part, else the trip's, else the note."""
    from src.services.location.writer import _carry_photos
    from src.services.photo_notes import embed_photos_in_note

    blocks = rec.get("blocks") or {}
    for part, when, photos in homeless:
        ref = next((blocks[p] for p in (part, "trip") if p in blocks and not blocks[p].get("gone")), None)
        if ref is not None:
            head = _frags(ref)[0]
            _carry_photos(deps.events, head["date"], head["event_id"], photos)
        elif deps.vault is not None:
            embed_photos_in_note(deps.vault, dt.date.fromisoformat(str(when)[:10]), photos)


def can_undo(rec: dict[str, Any], deps, now: dt.datetime) -> bool:
    return refusal(rec, deps, now) is None


def first_of_join(deps, trip_id: str, other_id: str | None) -> list[str]:
    """The two trips of a join in the order `edits._join_trips` locks them (when each left); [trip_id] alone
    when the other is unknown (the join then refuses on its own)."""
    if not other_id or other_id == trip_id:
        return [trip_id]
    pair = [deps.records.get(trip_id), deps.records.get(other_id)]
    if any(r is None for r in pair):
        return [trip_id]
    return [r["id"] for r in sorted(pair, key=lambda r: trip_of(r).left_at)]
