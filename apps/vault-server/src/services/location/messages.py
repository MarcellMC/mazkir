"""What Mazkir says about a trip: a question at a stop, a message when you're back (§6.2, §6.3).

Both are shaped as a fast-lane `Receipt` (packages/shared-types receipt.ts),
so the bot draws them with the renderer it already has. Buttons are
`trip:<trip id>:<line>:<action>`; ✎ reuses the day view's `block:edit:…`.
Callback data carries indexes, never names, so a long answer cannot push a
button past Telegram's 64 bytes.

The trip id is written into the message text ("trip 1a2b3c4d"), because a
Telegram reply carries the text you replied to and never the buttons: that
is how a reply correcting a trip reaches the agent with the right trip.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from src.services.approval import resolve_state
from src.services.location.decide import Option
from src.services.location.guess import _duration, _metres
from src.services.location.edits import trip_of
from src.services.location.model import Trip

LABEL_MAX = 32
_GLYPHS = {"approved": "✓", "pending": "●", "dismissed": "✕"}


# A line waiting for your answer: ○, as on the trip card; never a "?" glyph (owner, 2026-12-14).
ASK = "○"


def _label(text: str) -> str:
    return text if len(text) <= LABEL_MAX else text[: LABEL_MAX - 1] + "…"


def _button(label: str, data: str) -> dict[str, str]:
    return {"label": _label(label), "data": data}


def _line(i: int, glyph: str, when: str, text: str, buttons: list[dict], detail: str | None = None,
          reason: str = "", status: str = "", depth: int = 0) -> dict[str, Any]:
    return {"id": i, "glyph": glyph, "when": when, "text": text, "detail": detail, "sync": None,
            "reason": reason, "status": status, "buttons": buttons, "depth": depth}


def _receipt(trip_id: str, lines: list[dict], open_question: str | None) -> dict[str, Any]:
    plain = []
    for line in lines:
        bits = [line["glyph"], line["when"], line["text"], line["detail"] or "", line["reason"] or ""]
        text = " ".join(b for b in bits if b)
        if text:
            plain.append(("   ↳ " if line.get("depth") else "") + text)
    return {"turn_id": trip_id, "lines": lines, "undo": None, "open_question": open_question,
            "text": "\n".join(plain)}


def _hm(ts: dt.datetime | None, zone: ZoneInfo) -> str:
    return ts.astimezone(zone).strftime("%H:%M") if ts else "…"


USUAL_VISITS = 2


def _question_text(trip: Trip, stop_id: str | None, place_name: str | None, now: dt.datetime, zone: ZoneInfo,
                   visits: int = 0, map_label: str | None = None, area: str | None = None) -> str:
    if stop_id is None:
        return f"🚶 Trip {_hm(trip.left_at, zone)}–{_hm(trip.back_at, zone)}, {_metres(trip.distance_m)} — what was it?"
    stop = trip.stop(stop_id)
    far = f"{_metres(stop.from_home_m)} from home" if stop.from_home_m is not None else ""
    if area:
        far = f"{far}, in {area}" if far else f"in {area}"
    if stop.end is not None:
        # Asked at home, about a stop you have left.
        when = f"{_hm(stop.start, zone)}–{_hm(stop.end, zone)}"
        return f"📍 Stop {when}" + (f", {far}" if far else "") + " — what was this?"
    if visits >= USUAL_VISITS:
        where = f"your usual stop ({visits} earlier trips)"
    elif map_label:
        where = f"by {map_label}"
    else:
        where = place_name or "a new place"
    return f"📍 You've been here since {_hm(stop.start, zone)} — " + (f"{far}, " if far else "") + f"{where}. What's this?"


def _option_buttons(trip_id: str, line: str, options: list[Option], pause: bool, later: bool = False) -> list[dict]:
    buttons = [_button(o.name, f"trip:{trip_id}:{line}:a{i}") for i, o in enumerate(options[:3])]
    if pause:
        buttons.append(_button("Just a pause", f"trip:{trip_id}:{line}:p"))
    buttons.append(_button("✎ Something else", f"trip:{trip_id}:{line}:t"))
    if later:
        buttons.append(_button("Later", f"trip:{trip_id}:{line}:l"))
    return buttons


def _tag(trip_id: str, stop_id: str | None) -> str:
    return f" [trip {trip_id} · stop {stop_id}]" if stop_id else f" [trip {trip_id}]"


def question_receipt(rec: dict, stop_id: str | None, options: list[Option], now: dt.datetime, tz: str,
                     place_name: str | None = None, visits: int = 0, map_label: str | None = None,
                     area: str | None = None) -> dict[str, Any]:
    zone = ZoneInfo(tz)
    trip = trip_of(rec)
    text = _question_text(trip, stop_id, place_name, now, zone, visits, map_label, area)
    # "Later" puts the question into the arrival message, so it is offered only while you are out.
    later = stop_id is not None and not rec.get("closed")
    line = _line(0, ASK, "", text, _option_buttons(rec["id"], stop_id or "trip", options, pause=stop_id is not None,
                                                   later=later),
                 status="question")
    return _receipt(rec["id"], [line], text + _tag(rec["id"], stop_id))


def notice_receipt(text: str) -> dict[str, Any]:
    return {"turn_id": "notice", "lines": [], "undo": None, "open_question": None, "text": text}


def _find(events, day: str, event_id: str) -> dict | None:
    return next((e for e in events.get_events(day) if e.get("id") == event_id), None)


def _merged_reason(m: dict) -> str:
    filled = set(m.get("filled") or {})
    parts = []
    if filled == {"start_time", "end_time"}:
        parts.append("times from location")
    elif "end_time" in filled:
        parts.append("end from location")
    elif "start_time" in filled:
        parts.append("start from location")
    disagree = m.get("disagree")
    if disagree:
        word = "back" if disagree["field"] == "end_time" else "left"
        parts.append(f"location says {word} {disagree['location_value']}")
    return " · ".join(parts)


def line_ids(rec: dict) -> dict[str, int]:
    """Each block part's line number on the arrival message: stable and never reused.

    A tap carries the number, and an edit can add or drop lines between the
    message being drawn and the tap: by position, ✓ on an old message could
    land on another block. A record from before line ids starts from the
    order it was last drawn in, which is what its sent buttons carry.
    """
    ids = rec.get("line_ids")
    if ids is None:
        ids = {part: n for n, part in enumerate(rec.get("arrival_lines") or [], start=1)}
        rec["line_ids"] = ids
    return ids


def line_id(rec: dict, part: str) -> int:
    ids = line_ids(rec)
    if part not in ids:
        ids[part] = max(ids.values(), default=0) + 1      # entries are never removed, so never reused
    return ids[part]


def part_for_line(rec: dict, n: int) -> str | None:
    """The part a tapped line number names, while it is still drawn; None once it is not."""
    part = next((p for p, i in line_ids(rec).items() if i == n), None)
    return part if part in (rec.get("arrival_lines") or []) else None


def _km(metres: float) -> str:
    return f"{metres / 1000:.1f} km"


def _summary(trip: Trip) -> str:
    """The trip's length, always in km (the user's ask, 2026-12-02), and how long it took."""
    bits = [_km(trip.distance_m)]
    if trip.back_at is not None:
        bits.append(_duration((trip.back_at - trip.left_at).total_seconds()))
    return " · ".join(bits)


def arrival_receipt(rec: dict, events, tz: str) -> dict[str, Any]:
    """The trip as one line, its stops indented under it (2026-12-02).

    The top line is the trip: its name (your words, else Mazkir's best guess,
    else a question), its times and its length in km, with ✓ approving the
    whole trip and ✎ editing its block. Under it, in time order, every other
    block of the trip (stops, legs, a block of yours it completed) and any
    stop still waiting for an answer. Other guesses for the trip sit under it
    as buttons. ✕ Not right closes the message.

    Records the parts drawn, in order, in `rec["arrival_lines"]`, and each
    part's stable line number in `rec["line_ids"]` (what a tap carries); the
    caller saves the record.
    """
    zone = ZoneInfo(tz)
    trip = trip_of(rec)
    rows: list[tuple[str, str, dict, dict | None]] = []
    for part, ref in (rec.get("blocks") or {}).items():
        if not ref.get("gone") and not ref.get("cancelled"):
            rows.append((part, "own", ref, None))
    for part, m in (rec.get("merged") or {}).items():
        rows.append((part, "merged", m, m))
    found = []
    for part, kind, ref, m in rows:
        pieces = [_find(events, f["date"], f["event_id"]) for f in (ref.get("fragments") or [ref])]
        pieces = [p for p in pieces if p is not None]
        if not pieces:
            continue
        # A block split at midnight is one line: its first start, its last end,
        # and still open while any piece is.
        e = dict(pieces[0])
        e["end_time"] = pieces[-1].get("end_time")
        states = [resolve_state(p) for p in pieces]
        e["_state"] = "pending" if "pending" in states else states[0]
        if e["_state"] == "dismissed":
            continue
        confirmed = bool(m and m.get("confirmed"))
        e["_open"] = e["_state"] == "pending" or (kind == "merged" and not confirmed
                                                  and bool(m.get("filled") or m.get("disagree")))
        found.append((e.get("start_time") or "", part, kind, ref, m, e))
    found.sort(key=lambda r: r[0])
    any_open = any(r[5]["_open"] for r in found)
    tid = rec["id"]

    purpose = (rec.get("purpose") or {}).get("name")
    question = rec.get("trip_question") or {}
    options = [Option.from_dict(o) for o in question.get("options") or []]
    head = next((r for r in found if r[1] == "trip"), None)
    when = f"{_hm(trip.left_at, zone)}–{_hm(trip.back_at, zone)}"
    n_head = line_id(rec, "trip") if head is not None else 0
    if head is not None:
        # The trip's block, as it is now: an edit or ✎ may have moved it.
        when = f"{(head[5].get('start_time') or '')[11:16] or '…'}–{(head[5].get('end_time') or '')[11:16] or '…'}"
    lines: list[dict] = []
    open_question = None
    order: list[str] = []
    if not purpose and question:
        # Nothing to guess from: the one question, on the trip's own line.
        text = _question_text(trip, None, None, trip.back_at or trip.left_at, zone)
        lines.append(_line(0, ASK, "", text, _option_buttons(tid, "trip", options, pause=False), status="question"))
        open_question = text + _tag(tid, None)
    else:
        name = purpose or (head[5].get("name") if head else None) or "Trip"
        buttons = []
        if any_open:
            buttons.append(_button("✓", f"trip:{tid}:all:ok"))
            if head is not None:
                buttons.append(_button("✎", f"block:edit:{head[3]['date']}:{head[5]['id']}"))
        state = "pending" if any_open else "approved"
        lines.append(_line(n_head, _GLYPHS[state], when, name, buttons, _summary(trip),
                           _merged_reason(head[4]) if head and head[4] else "", state))
        if options and any_open and (rec.get("purpose") or {}).get("source") == "guess":
            lines.append(_line(0, ASK, "", "or was it…", [
                *[_button(o.name, f"trip:{tid}:trip:a{i}") for i, o in enumerate(options[:3])],
                _button("✎ Something else", f"trip:{tid}:trip:t")], status="question", depth=1))
    if head is not None:
        order.append("trip")

    children: list[tuple[str, dict]] = []
    for start, part, kind, ref, m, e in found:
        if part == "trip":
            continue
        order.append(part)
        n = line_id(rec, part)
        span = f"{(e.get('start_time') or '')[11:16] or '…'}–{(e.get('end_time') or '')[11:16] or '…'}"
        buttons = [_button("✎", f"block:edit:{ref['date']}:{e['id']}")] if e["_open"] else []
        children.append((start, _line(n, _GLYPHS.get(e["_state"], "●"), span, e.get("name") or "", buttons, None,
                                      _merged_reason(m) if m else "", e["_state"], depth=1)))
    for stop in trip.stops:
        info = (rec.get("stops") or {}).get(stop.id) or {}
        if info.get("status") == "later" and not info.get("answered"):
            stop_options = [Option.from_dict(o) for o in info.get("options") or []]
            children.append((_local_iso(stop.start, zone), _line(
                0, ASK, "", _question_text(trip, stop.id, None, trip.back_at, zone),
                _option_buttons(tid, stop.id, stop_options, pause=True), status="question", depth=1)))
    children.sort(key=lambda c: c[0])
    lines.extend(line for _, line in children)

    footer = [_button("✕ Not right", f"trip:{tid}:all:no")] if any_open else []
    lines.append(_line(max(line_ids(rec).values(), default=0) + 1, "", "", "", footer, f"trip {tid}"))
    rec["arrival_lines"] = order
    return _receipt(tid, lines, open_question)


def _local_iso(ts: dt.datetime | None, zone: ZoneInfo) -> str:
    return ts.astimezone(zone).isoformat() if ts else ""
