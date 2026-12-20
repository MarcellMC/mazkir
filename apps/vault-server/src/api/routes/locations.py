"""Location points from the bot (L0 spike, then location awareness).

The bot posts every live-location update, the message that starts a live
share, and every one-off check-in here. Each is appended to
`data/locations/raw/{date}.jsonl` first (L0, spec 2026-11-05 §4.3).

With `LOCATION_AWARENESS=on` (spec 2026-11-10), the point then feeds the trip
tracker, and the response carries `notify[]`: messages for the bot to send,
each acknowledged with `POST /locations/outbox/{id}/ack`. Buttons on those
messages come back as `POST /locations/trips/{id}/tap`. With it off, the
response is exactly L0's.

Coordinates never go to a span or a log line. The `location.ingest` span
carries only the kind, the accuracy and the gap since the previous point.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pathlib import Path as FsPath

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from src.auth import verify_api_key
from src.config import settings
from src.services.location_store import append_point
from src.services.tracing_helpers import with_span_status
from src.tracing_setup import get_tracer

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/locations", tags=["locations"], dependencies=[Depends(verify_api_key)])


class LocationPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(pattern=r"^[a-z_]{1,32}$")
    kind: Literal["live", "live_start", "check_in"]
    message_id: int | None = None
    ts: AwareDatetime
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    accuracy_m: float | None = Field(None, ge=0)
    heading: int | None = None
    live_period: int | None = None
    venue_title: str | None = Field(None, max_length=200)
    # The chat the share is in: where a "sharing stopped" message goes.
    chat_id: int | None = None


# Plain `def`: FastAPI runs it in the threadpool, so the file lock is never
# held on the event loop.
@router.post("/points")
def ingest_point(point: LocationPoint) -> dict:
    if settings.location_ingest != "log":
        raise HTTPException(404, "Location ingest is off")
    tz = settings.vault_timezone
    # exclude_none: the raw file records what Telegram sent, and an absent
    # field must stay absent — the report reads which fields a share's last
    # update carried to learn how a share ends (spec §2.2 item 3).
    record = {**point.model_dump(exclude_none=True), "received_at": dt.datetime.now(ZoneInfo(tz)).isoformat()}
    with get_tracer().start_as_current_span("location.ingest") as span:
        with with_span_status(span):
            gap = append_point(settings.location_data_path, record, tz)
            span.set_attribute("location.kind", point.kind)
            span.set_attribute("location.accuracy_m", point.accuracy_m if point.accuracy_m is not None else -1)
            span.set_attribute("location.gap_s", gap if gap is not None else -1)
    runtime = _runtime()
    if runtime is None:
        return {"ok": True}
    try:
        notify = runtime.feed(record)
    except Exception as exc:
        # The raw point is stored, so a rebuild recovers everything; ingest never fails on this.
        from src.services.location.model import safe_error
        logger.error("location awareness: feeding a point failed: %s", safe_error(exc))
        notify = []
    return {"ok": True, "notify": notify}


def _runtime():
    if settings.location_awareness != "on":
        return None
    from src.services.location.runtime import get_runtime
    return get_runtime()


def _runtime_or_404():
    runtime = _runtime()
    if runtime is None:
        raise HTTPException(404, "Location awareness is off")
    return runtime


_ID = r"^[0-9a-f]{8}$"


@router.post("/outbox/{item_id}/ack")
def ack_outbox(item_id: str = Path(pattern=_ID)) -> dict:
    return {"ok": _runtime_or_404().ack(item_id)}


class TapBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line: str = Field(pattern=r"^[a-z0-9]{1,6}$")
    action: str = Field(pattern=r"^(ok|no|p|t|l|a[0-2])$")


@router.post("/trips/{trip_id}/tap")
async def tap_trip(body: TapBody, trip_id: str = Path(pattern=_ID)) -> dict:
    """A button on a trip message (spec §6.2, §6.3).

    Answers are applied by the runtime. Approvals go through the day view's
    own `set_event_state`, so ✓ here does exactly what ✓ in /day does: the
    Google entry, the `## Schedule` line, and a habit tick.
    """
    runtime = _runtime_or_404()
    try:
        result = await asyncio.to_thread(runtime.tap, trip_id, body.line, body.action)
    except KeyError:
        raise HTTPException(404, "That trip is gone")
    toast = await _run_approvals(result.get("approvals") or [], result.get("syncs") or [], result.get("toast"))
    receipt = result.get("receipt")
    if result.get("rerender"):
        receipt = await asyncio.to_thread(runtime.render_arrival, trip_id)
    return {"receipt": receipt, "toast": toast, "open_question": result.get("open_question")}


async def _run_approvals(approvals, syncs, toast: str | None) -> str | None:
    """✓/✕ on trip blocks through the day view's own `set_event_state`; returns the toast to show."""
    from src.api.routes import events as events_route

    for day, event_id, state in approvals:
        try:
            outcome = await events_route.set_event_state(
                dt.date.fromisoformat(day), event_id, events_route.SetStateBody(state=state))
        except HTTPException as exc:
            logger.warning("trip tap: %s on a block failed: %s", state, exc.detail)
            continue
        habit = (outcome or {}).get("habit")
        if habit:
            toast = f"✓ {habit['name']} · +{habit['tokens_earned']} tokens · streak {habit['new_streak']}"
    if syncs:
        from src.main import get_calendar, get_events
        from src.services.calendar_push import sync_block
        for day, event_id in syncs:
            await asyncio.to_thread(sync_block, get_calendar(), get_events(), day, event_id)
    return toast


@router.get("/trips/{trip_id}/card")
async def trip_card(trip_id: str = Path(pattern=_ID)) -> dict:
    """The trip as the card draws it (trip card spec §4.1). No coordinates."""
    from src.services.location.card import card

    rt = _runtime_or_404()
    rec = rt.deps.records.get(trip_id)
    if rec is None:
        raise HTTPException(404, "That trip is gone")
    return await asyncio.to_thread(card, rec, rt.deps)


@router.post("/trips/{trip_id}/names")
async def trip_names(trip_id: str = Path(pattern=_ID)) -> dict:
    """The card with the Rename screen's suggestions: one model call per card version, then kept."""
    from src.services.location.activities import suggest_names
    from src.services.location.card import card

    rt = _runtime_or_404()

    def run():
        with rt.deps.records.lock_for(trip_id):
            rec = rt.deps.records.get(trip_id)
            if rec is None:
                return None
            suggest_names(rt.deps, card(rec, rt.deps), rec)
            return card(rec, rt.deps)

    view = await asyncio.to_thread(run)
    if view is None:
        raise HTTPException(404, "That trip is gone")
    return view


@router.get("/trips")
async def trips_of_day(date: dt.date = Query(...)) -> dict:
    """The day's trips as cards, by logical day (trip card spec §4.1)."""
    from src.services.location.card import day_cards

    rt = _runtime_or_404()
    return {"date": date.isoformat(), "trips": await asyncio.to_thread(day_cards, rt.deps, date)}


_PART = r"^(trip|#\d{1,3}|[A-Za-z0-9:_-]{1,40})$"


class CardEditArgs(BaseModel):
    """`edit_trip`'s own arguments, minus what the route fills (trip, op, stop or part).

    No `ref`: map and photo handles belong to an agent turn's chat, not to a card.
    """
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, max_length=120)
    destination: str | None = Field(None, max_length=120)
    place: str | None = Field(None, max_length=120)
    # A map letter on the stop's screen (name_stop only): the card looks it up and learns the place.
    letter: str | None = Field(None, pattern=r"^[a-eA-E]$")
    start: str | None = Field(None, max_length=40)
    end: str | None = Field(None, max_length=40)
    at: str | None = Field(None, max_length=40)
    stop_side: Literal["first", "second"] | None = None
    purpose_to: Literal["first", "second"] | None = None
    other_trip_id: str | None = Field(None, pattern=_ID)
    stop_ids: list[Annotated[str, Field(pattern=_PART)]] | None = Field(None, max_length=20)


class CardEditBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=0)
    op: str = Field(pattern=r"^[a-z_]{1,24}$")
    part: str | None = Field(None, pattern=_PART)
    args: CardEditArgs | None = None


def _card_now(rt, trip_id: str) -> dict | None:
    """The card of the trip as it is now; a trip joined into another shows that one."""
    from src.services.location.card import card

    rec = rt.deps.records.get(trip_id)
    for _ in range(5):
        if rec is None or not rec.get("joined_into"):
            break
        rec = rt.deps.records.get(rec["joined_into"]) or rec
    return card(rec, rt.deps) if rec is not None else None


@router.post("/trips/{trip_id}/edit")
async def edit_trip_card(body: CardEditBody, trip_id: str = Path(pattern=_ID)):
    """One tap on the trip card, made by code (trip card spec §4.2). Replies `{card, toast}`.

    A stale `version` is 409 with the current card; so is a refusal, with its
    reason as the toast. An unknown part is 404. No model is involved.
    """
    from src.services.location import card_edit
    from src.services.location.model import safe_error

    rt = _runtime_or_404()
    if body.op not in card_edit.OPS:
        raise HTTPException(422, "Unknown op")
    agent = None
    if body.op in card_edit.EDIT_TRIP_OPS:
        from src.main import get_agent
        agent = get_agent()
        if agent is None:
            raise HTTPException(503, "The agent is not available")
    args = body.args.model_dump(exclude_none=True) if body.args else {}
    try:
        done = await asyncio.to_thread(card_edit.prepare, rt, agent, trip_id, body.version, body.op, body.part, args)
    except card_edit.Gone:
        raise HTTPException(404, "That trip is gone")
    except card_edit.Refused as exc:
        view = await asyncio.to_thread(_card_now, rt, trip_id)
        return JSONResponse(status_code=exc.status, content={"card": view, "toast": exc.toast})
    except Exception as exc:
        # By type and frame only: a message could quote a position.
        logger.error("trip card edit failed: %s", safe_error(exc))
        raise HTTPException(500, card_edit.FAILED)
    toast = await _run_approvals(done.approvals, done.syncs, done.toast)
    return {"card": await asyncio.to_thread(_card_now, rt, trip_id), "toast": toast}


class _NoPoints(Exception):
    pass


def _prepare_map(rt, rec: dict) -> dict:
    """What the map would draw: points, stops, title and a content fingerprint. Raises _NoPoints."""
    import hashlib
    import json

    from src.services.location.edits import trip_of
    from src.services.location.raw import load_fixes

    deps = rt.deps
    trip = trip_of(rec)
    zone = ZoneInfo(deps.tz)
    first = trip.left_at.astimezone(zone).date()
    last = (trip.back_at or dt.datetime.now(zone)).astimezone(zone).date()
    fixes = load_fixes(deps.raw_dir.parent, first, last)
    # Only the live stream at a usable accuracy (the prototype's filter); an open trip ends at its last point.
    from src.services.location.card import MAP_MIN_POINTS, map_points
    pts = map_points(fixes, trip)
    if len(pts) < MAP_MIN_POINTS:
        raise _NoPoints()
    horizon = pts[-1][0]
    stops = [{"id": s.id, "n": i, "lat": s.lat, "lng": s.lng, "start": s.start.isoformat(),
              "end": (s.end or horizon).isoformat()} for i, s in enumerate(trip.stops, 1)]
    purpose = rec.get("purpose")
    title = (purpose.get("name") if isinstance(purpose, dict) else None) or "Trip"
    drawn = {"left": trip.left_at.isoformat(), "back": trip.back_at.isoformat() if trip.back_at else "open",
             "stops": [[s["id"], s["start"], s["end"], round(s["lat"], 4), round(s["lng"], 4)] for s in stops],
             "title": title, "n": len(pts), "last": horizon.isoformat()}
    fp = hashlib.sha256(json.dumps(drawn, sort_keys=True).encode()).hexdigest()[:8]
    return {"trip": trip, "pts": pts, "stops": stops, "title": title, "fp": fp}


def _render_map(rt, prep: dict, view: str, stop_id: str | None, theme: str) -> bytes:
    """Draws one image. Runs in a worker thread."""
    from src.services.location.card import near_places
    from src.services.location.mapimg.roads import roads_path
    from src.services.location.mapimg.route import render_stop, render_trip

    deps = rt.deps
    db = roads_path(settings.location_map_path)
    if view == "stop":
        pins = near_places(deps, prep["trip"].stop(stop_id))
        return render_stop(db, prep["pts"], prep["stops"], stop_id, pins, theme=theme, tz=deps.tz)
    return render_trip(db, prep["pts"], prep["stops"], title=prep["title"], theme=theme, tz=deps.tz)


@router.get("/trips/{trip_id}/map.png")
async def trip_map(trip_id: str = Path(pattern=_ID), view: Literal["trip", "stop"] = "trip",
                   stop: str | None = Query(None, pattern=r"^[A-Za-z0-9_.:-]{1,40}$"),
                   theme: Literal["light", "dark"] = "light") -> Response:
    """The trip or one stop on the local map, as a PNG (trip card spec §5.3-5.4). No coordinates leave except as pixels."""
    from src.services.location.edits import trip_of
    from src.services.location.mapimg.cache import cached
    from src.services.location.mapimg.roads import roads_path
    from src.services.location.records import version_of

    rt = _runtime_or_404()
    rec = rt.deps.records.get(trip_id)
    if rec is None:
        raise HTTPException(404, "That trip is gone")
    if view == "stop":
        if stop is None or trip_of(rec).stop(stop) is None:
            raise HTTPException(404, "No such stop")
    if not roads_path(settings.location_map_path).exists():
        raise HTTPException(404, "No map yet")
    root = FsPath(settings.location_data_path) / "maps"
    try:
        prep = await asyncio.to_thread(_prepare_map, rt, rec)
        if view == "stop":
            # The letters drawn on the image must match the card's name buttons (ruling R14).
            import hashlib
            from src.services.location.card import near_places
            found = await asyncio.to_thread(near_places, rt.deps, prep["trip"].stop(stop))
            pins = [(a, b) for a, b, *_ in found]
            prep["fp"] = hashlib.sha256((prep["fp"] + repr(pins)).encode()).hexdigest()[:8]
        data = await asyncio.to_thread(
            cached, root, trip_id, version_of(rec), view, stop if view == "stop" else None, theme,
            lambda: _render_map(rt, prep, view, stop, theme), fp=prep["fp"])
    except _NoPoints:
        raise HTTPException(404, "No map yet")
    except Exception as exc:
        from src.services.location.model import safe_error
        logger.error("trip map failed: %s", safe_error(exc))
        raise HTTPException(500, "Map failed")
    return Response(content=data, media_type="image/png")
