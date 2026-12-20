"""Post-hook: a block of yours written over a trip makes the trip look again (trip activities spec §3).

Sauna logged at home after the trip is what one of the trip's stops was, but
the trip has stopped moving, so no tracker event would ever re-plan it. This
hook does: after `create_event` or `update_event` writes a block of yours with
both times, every trip it overlaps is re-planned (`LocationRuntime.your_block_written`).

The trip writer's own writes carry `_fast.inferred` or `_fast.fields.trip` and
are skipped, so re-planning never re-enters itself.
"""

from __future__ import annotations

import datetime as dt
import logging
from zoneinfo import ZoneInfo

from src.config import settings

logger = logging.getLogger(__name__)

_YOURS = ("manual", "photo")


def _aware(value: str, zone: ZoneInfo) -> dt.datetime:
    ts = dt.datetime.fromisoformat(value)
    return ts.replace(tzinfo=zone) if ts.tzinfo is None else ts


def your_block_hook(params: dict, output: dict, ctx) -> None:
    """Never raises: the write has happened, and a trip not re-planned now is re-planned by its next change."""
    try:
        if not isinstance(output, dict) or not output.get("ok"):
            return
        fast = params.get("_fast") or {}
        if fast.get("inferred") or (fast.get("fields") or {}).get("trip"):
            return
        from src.services.location.runtime import get_runtime

        rt, events = get_runtime(), ctx.get("events")
        data = output.get("data") or {}
        event_id = data.get("event_id") or (data.get("event") or {}).get("id")
        if rt is None or events is None or not event_id:
            return
        day = events.resolve_event_date(event_id, data.get("date") or params.get("date"))
        event = next((e for e in events.get_events(day) if e.get("id") == event_id), None) if day else None
        if (event is None or event.get("proposed") or event.get("source") not in _YOURS
                or not event.get("start_time") or not event.get("end_time")):
            return
        zone = ZoneInfo(settings.vault_timezone)
        rt.your_block_written(_aware(event["start_time"], zone), _aware(event["end_time"], zone))
    except Exception as exc:
        logger.warning("your-block hook failed (%s)", type(exc).__name__)
