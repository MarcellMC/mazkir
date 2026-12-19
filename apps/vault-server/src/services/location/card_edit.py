"""Trip card edits, made by code (trip card spec §4.2-4.3; rulings R5, R17).

One tap is one op, addressed by **part** at a **version**:

- `part` is `trip`, a part id from the card (`s1`, `leg:s1-s2`), or `#<i>`,
  the index into `card(rec)["parts"]`. The version is checked first, under
  the trip's lock, so an index from an old message can never land on a part
  that has moved since: a stale version is refused (409) before any index is
  read. An unknown id or an out-of-range index is 404.
- `edit_trip`'s eleven ops go through `AgentService.run_tool("edit_trip")`, so
  the audit log, hooks and Google rules are the agent's own. Outside an agent
  turn `turn_receipts.add` does nothing, so no receipt reaches a later reply.
- ✓ and ✕ go through the runtime's `settle_parts`, the tap route's own loop,
  and return the approvals for the route to run through `set_event_state`
  (the Google entry, the `## Schedule` line, a habit tick).
- Pause goes through `runtime.tap(trip, stop, "p")`, which remembers the spot.

The route itself calls no model; closing a trip (`end_trip_at` on an open
one) or splitting one runs the usual guess, as a trip does at home. `OPS` is
the table: one entry per op.
Nothing returned carries a coordinate; a refusal's text is checked for one
before it becomes a toast.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from src.services.location.card import near_place
from src.services.location.edits import JOINED_TRIP, trip_of
from src.services.location.model import safe_text
from src.services.location.records import version_of

STALE = "That trip changed; here it is now"
WAITS = "✓ waits until the trip is over"
WAITS_STOP = "✓ waits until you have left there"
NO_PART = "That part is gone; here is the trip now"
FAILED = "That edit could not be made"
NEEDS_STOP = "That needs a stop"
NEEDS_TRIP = "That is for the whole trip"
NO_PLACE = "That place is not on the map here"
NOTHING = {"ok": "Nothing to ✓ there yet: name it first", "no": "Nothing to ✕ there: remove the stop instead"}


STOP_OPS = ("name_stop", "split_stop", "set_stop_times", "remove_stop", "end_trip_at")
EDIT_TOASTS = {
    "name_trip": "Named", "name_stop": "Named", "add_stop": "Stop added", "split_stop": "Stop split",
    "merge_stops": "Stops joined", "set_stop_times": "Times set",
    "remove_stop": "Stop removed — its time stays in the trip", "split_trip": "Trip split",
    "join_trips": "Trips joined", "restore_block": "Brought back", "end_trip_at": "Trip ended there",
}
_STATUS = {"PATH_NOT_FOUND": 404, "SCHEMA_INVALID": 422, "EXTERNAL_FAILURE": 500}


class Gone(Exception):
    """The trip has no record."""


class Refused(Exception):
    """The op is not made; the route answers `status` with the current card and this toast."""

    def __init__(self, status: int, toast: str):
        super().__init__(toast)
        self.status = status
        self.toast = toast


@dataclass
class Tap:
    rt: Any
    agent: Any
    trip_id: str
    rec: dict[str, Any]
    view: dict[str, Any]
    part: str                          # "trip" or a part id
    info: dict[str, Any] | None        # the card's part, None for the trip
    args: dict[str, Any]


@dataclass
class Done:
    toast: str | None = None
    approvals: list[tuple[str, str, str]] = field(default_factory=list)
    syncs: list[tuple[str, str]] = field(default_factory=list)


def safe_toast(message: Any) -> str:
    """Never a position (`model.safe_text`); at most Telegram's 200-character toast."""
    return safe_text(str(message or ""), FAILED)[:200]


def resolve_part(view: dict[str, Any], token: str | None) -> tuple[str, dict[str, Any] | None]:
    """(part id, card part) for `trip`, a part id or `#<i>`, against the card as drawn now."""
    if token in (None, "", "trip"):
        return "trip", None
    parts = view.get("parts") or []
    if token.startswith("#"):
        digits = token[1:]
        if not digits.isdigit() or int(digits) >= len(parts):
            raise Refused(404, NO_PART)
        found = parts[int(digits)]
        return found["id"], found
    found = next((p for p in parts if p["id"] == token), None)
    if found is None:
        raise Refused(404, NO_PART)
    return token, found


def block_key(part: str, info: dict[str, Any] | None) -> str:
    """The key in `rec["blocks"]` of a card part: `trip`, `stop:<id>`, or the leg's own key."""
    if info is None:
        return "trip"
    return f"stop:{part}" if info["kind"] == "stop" else part


def _stop(tap: Tap) -> str:
    if tap.info is None or tap.info["kind"] != "stop":
        raise Refused(422, NEEDS_STOP)
    return tap.part


# --- edit_trip's ops -------------------------------------------------------

def _edit_trip(op: str) -> Callable[[Tap], Done]:
    def run(tap: Tap) -> Done:
        args = dict(tap.args)
        params: dict[str, Any] = {"trip_id": tap.trip_id, "op": op}
        fast: dict[str, Any] = {"card": True}
        if op in STOP_OPS:
            params["stop_id"] = _stop(tap)
        if op == "name_stop" and "letter" in args:
            # A map letter names the stop after that map place and learns it as yours, with its
            # OSM id, as tapping a map option in the stop's question does (pipeline._answer).
            stop = trip_of(tap.rec).stop(params["stop_id"])
            found = near_place(tap.rt.deps, stop, str(args.pop("letter"))) if stop is not None else None
            if found is None:
                raise Refused(422, NO_PLACE)
            args.update(name=found.name, place=found.name)
            fast["osm"] = found.osm
        elif op == "name_trip":
            if tap.info is not None:
                raise Refused(422, NEEDS_TRIP)
        elif op == "merge_stops":
            ids = []
            for token in args.pop("stop_ids", None) or []:
                pid, info = resolve_part(tap.view, token)
                if info is None or info["kind"] != "stop":
                    raise Refused(422, NEEDS_STOP)
                ids.append(pid)
            if tap.info is not None:
                own = _stop(tap)
                if own not in ids:
                    ids.insert(0, own)
            params["stop_ids"] = ids
        elif op == "restore_block":
            params["part"] = block_key(tap.part, tap.info)
        elif op == "split_trip" and not args.get("at") and tap.info is not None:
            args["at"] = _stop(tap)    # split at this stop
        params.update(args)
        params.update(_confidence=1.0, _reasoning="trip card", _fast=fast)
        result = tap.agent.run_tool("edit_trip", params, source="trip_card")
        if not isinstance(result, dict) or "ok" not in result:
            raise Refused(500, FAILED)  # the handler raised; its text is not shown
        if not result["ok"]:
            error = result.get("error") or {}
            raise Refused(_STATUS.get(error.get("code"), 409), safe_toast(error.get("message")))
        data = result.get("data") or {}
        toast = EDIT_TOASTS[op]
        if data.get("conflict"):
            toast += f" — is this a different {data['conflict']}?"
        if data.get("cancelled"):
            toast += " — a block you had ✓'d was cancelled"
        return Done(toast=safe_toast(toast))
    return run


# --- ✓ ✕ and pause -------------------------------------------------------------

def _open_part(tap: Tap) -> bool:
    """A part still going on (an open trip's current stop, or a leg with no end yet)."""
    trip = trip_of(tap.rec)
    if trip.back_at is not None or tap.info is None:
        return False
    if tap.info["kind"] == "stop":
        stop = trip.stop(tap.part)
        return stop is not None and stop.end is None
    from src.services.location.writer import fragments

    ref = (tap.rec.get("blocks") or {}).get(tap.part) or {}
    for frag in fragments(ref) if ref else []:
        event = next((e for e in tap.rt.deps.events.get_events(frag["date"]) if e.get("id") == frag["event_id"]), None)
        if event is not None and not event.get("end_time"):
            return True
    return False


def _targets(rec: dict[str, Any], parts: list[str]) -> bool:
    blocks, merged = rec.get("blocks") or {}, rec.get("merged") or {}
    return any((blocks.get(p) and not blocks[p].get("gone"))
               or (merged.get(p) and not merged[p].get("confirmed")) for p in parts)


def _settle(action: str) -> Callable[[Tap], Done]:
    def run(tap: Tap) -> Done:
        rec = tap.rec
        if rec.get("joined_into"):
            raise Refused(409, JOINED_TRIP)
        if action == "ok" and tap.part == "trip" and trip_of(rec).back_at is None:
            raise Refused(409, WAITS)
        if action == "ok" and _open_part(tap):
            raise Refused(409, WAITS_STOP)
        blocks = rec.get("blocks") or {}
        if tap.part == "trip":
            # The trip's own block: `_settle_trip_parts` settles its pending parts.
            # Without one, every part, as ✓ All on the arrival message does.
            own = ["trip"] if blocks.get("trip") and not blocks["trip"].get("gone") else list(blocks)
            parts = own + [k for k in rec.get("merged") or {} if k not in own]
        else:
            parts = [block_key(tap.part, tap.info)]
        if not _targets(rec, parts):
            raise Refused(409, NOTHING[action])
        if action == "ok" and tap.part == "trip":
            rec = _store_shown(tap)
            blocks = rec.get("blocks") or {}
            own = ["trip"] if blocks.get("trip") and not blocks["trip"].get("gone") else list(blocks)
            parts = own + [k for k in rec.get("merged") or {} if k not in own]
        # ✓ on the whole trip confirms it, with or without a block of its own (a trip with legs has none).
        out = tap.rt.settle_parts(tap.trip_id, parts, action, confirm=tap.part == "trip" and action == "ok")
        if out.get("toast") == JOINED_TRIP:
            raise Refused(409, JOINED_TRIP)
        return Done(toast=out.get("toast"), approvals=list(out.get("approvals") or []),
                    syncs=list(out.get("syncs") or []))
    return run


def _store_shown(tap: Tap) -> dict[str, Any]:
    """✓ All right approves what the card showed: each ★ stop's default and the built name.

    Until then they are only drawn (trip activities, 2026-12-19). The view is the card at the
    tap's version, under the trip's lock, so nothing stored differs from what was on screen.
    Returns the record as it now is.
    """
    from src.services.location import pipeline
    from src.services.location.activities import trip_activity

    deps, view, rec = tap.rt.deps, tap.view, tap.rec
    for p in view["parts"]:
        if p["kind"] == "stop" and p.get("defaulted") and p.get("default"):
            # The place goes with it only when the stop was at it, never a place merely nearby.
            place = p.get("place") if p.get("place_how") == "at" else None
            rec = pipeline.apply_answer(tap.trip_id, p["id"], p["default"], place, deps)["record"]
    purpose = rec.get("purpose") or {}
    if (view.get("source") not in ("answer", "user_block") and view.get("built")
            and view["name"] == view["built"] and purpose.get("name") != view["built"]):
        rec = pipeline.apply_answer(tap.trip_id, None, view["built"], None, deps, source="built",
                                    activity=trip_activity(purpose))["record"]
    return rec


def _pause(tap: Tap) -> Done:
    out = tap.rt.tap(tap.trip_id, _stop(tap), "p")
    return Done(toast=out.get("toast"))


def _undo(tap: Tap) -> Done:
    """↶: the last edit taken back (`card_undo`). ✓ is never an edit; ✕ has `restore_block`."""
    from src.services.location import card_undo

    try:
        return Done(toast=card_undo.undo(tap.trip_id, tap.rt.deps))
    except card_undo.Refusal as exc:
        raise Refused(exc.status, exc.toast) from None


OPS: dict[str, Callable[[Tap], Done]] = {
    **{op: _edit_trip(op) for op in EDIT_TOASTS},
    "approve": _settle("ok"),
    "dismiss": _settle("no"),
    "pause": _pause,
    "undo": _undo,
}
EDIT_TRIP_OPS = frozenset(EDIT_TOASTS)


def prepare(rt, agent, trip_id: str, version: int, op: str, part: str | None, args: dict[str, Any]) -> Done:
    """Check the version, resolve the part and make the op. Runs in a worker thread.

    Raises Gone, or Refused (status and toast) when nothing was made. Holds
    the trip's lock throughout, so nothing moves between the version check
    and the edit; a join takes its two locks in its own order instead.
    """
    from contextlib import ExitStack

    from src.services.location import card_undo

    if op not in OPS:
        raise Refused(422, "Unknown op")
    deps = rt.deps
    other_id = args.get("other_trip_id") if op == "join_trips" else None
    with ExitStack() as held:
        # A join locks both trips in the order `_join_trips` takes them (when
        # each left), so it re-enters them on this thread and never waits on
        # another; the undo snapshot of both is then taken with nothing moving.
        for tid in (card_undo.first_of_join(deps, trip_id, other_id) if op == "join_trips" else [trip_id]):
            held.enter_context(deps.records.lock_for(tid))
        rec = deps.records.get(trip_id)
        if rec is None:
            raise Gone(trip_id)
        if version_of(rec) != version:
            raise Refused(409, STALE)
        from src.services.location.card import card

        view = card(rec, deps)
        pid, info = resolve_part(view, part)
        entry = None
        if op in card_undo.UNDOABLE:
            other = deps.records.get(other_id) if other_id and other_id != trip_id else None
            entry = card_undo.snapshot(rec, deps, op, other)
        done = OPS[op](Tap(rt=rt, agent=agent, trip_id=trip_id, rec=rec, view=view, part=pid, info=info,
                           args=args))
        if entry is not None:
            card_undo.push(entry, deps)
        return done
