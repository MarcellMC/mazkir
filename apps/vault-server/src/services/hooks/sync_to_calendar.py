"""sync_to_calendar post-hook — push task/habit writes to Google Calendar.

Wired into tools that create/update/complete/archive/delete a task or habit.
Reads the affected vault path from output._items, loads the metadata, and
dispatches to CalendarService.sync_task / sync_habit / mark_event_complete.
A delete or archive that names the item's event in `data["cancel_event_id"]`
cancels that event (restorable in Google, never deleted); an update that
reopens a task names it in `data["reopened_event_id"]`, and that event is
uncancelled before the sync.

Hook failures log at WARNING and never re-raise — calendar sync is
best-effort.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from src.services.async_bridge import maybe_await as _maybe_await

logger = logging.getLogger(__name__)

_CARDS_PREFIX = "20-cards/"

_DELETE_TOOLS = {"delete_task", "delete_habit", "archive_task", "archive_goal"}
_COMPLETE_TOOLS = {"complete_task", "complete_habit"}
# The generic card tools only cancel or restore a habit's or task's event; they never re-sync it.
_CARD_TOOLS = {"update_card", "delete_card"}


def _record(output: dict, **fields) -> None:
    """Stamp the calendar-sync outcome onto a successful tool result.

    The agent is instructed never to claim a sync it cannot see. On success,
    we leave a verdict at `output["data"]["calendar_sync"]`. On failure, the
    tool result carries `error` (not `data`), and the agent reads the error
    instead — no stamp is needed.

    Every stamp carries `attempted`, which separates the two kinds of
    `ok: false`:

      - `attempted: True`  — a sync was expected to happen and did not.
        The user should be told the calendar was NOT updated.
      - `attempted: False` — there was nothing to sync (no calendar
        configured, a delete, a task with no due date). Not a failure;
        the agent stays quiet about the calendar.
    """
    data = output.get("data")
    if isinstance(data, dict):
        # A reopen's uncancel is stamped first; the sync's verdict keeps it.
        reopened = (data.get("calendar_sync") or {}).get("reopened")
        if reopened is not None:
            fields = {**fields, "reopened": reopened}
        data["calendar_sync"] = fields


def _as_task_card(path: str, item: dict) -> dict | None:
    """A card under 20-cards/ tagged `task`, as the legacy task dict the calendar reads; else None."""
    if not path.startswith(_CARDS_PREFIX):
        return None
    from src.services.cards.model import parse_card
    from src.services.cards.taskbook import TaskBook

    card = parse_card(path, item.get("metadata", {}), item.get("content", ""))
    return TaskBook.legacy(card) if TaskBook.is_task(card) else None


def _is_habit_card(path: str, item: dict) -> bool:
    """A card under 20-cards/ tagged `habit`: its frontmatter already carries every field
    the calendar reads, so it syncs as it is."""
    if not path.startswith(_CARDS_PREFIX):
        return False
    from src.services.cards.habitbook import HabitBook
    from src.services.cards.model import parse_card

    return HabitBook.is_habit(parse_card(path, item.get("metadata", {}), item.get("content", "")))


def set_event_cancelled(calendar: Any, event_id: str, cancelled: bool) -> bool:
    """Cancel a Google event, or put a cancelled one back: never a delete, so Google can restore it.

    Best-effort and blocking (run it off the event loop from async code): False when Google
    refused or the call raised, logged at WARNING, never raised.
    """
    verb = "cancel" if cancelled else "uncancel"
    call = calendar.cancel_event if cancelled else calendar.uncancel_event
    try:
        # cancel_event/uncancel_event swallow HttpError and answer False; a transport error raises.
        done = bool(_maybe_await(call(event_id)))
    except Exception as e:
        logger.warning("%s of event %s failed: %s", verb, event_id, e)
        return False
    if not done:
        logger.warning("%s of event %s failed", verb, event_id)
    return done


def _data_field(output: dict, key: str) -> Any:
    data = output.get("data")
    return data.get(key) if isinstance(data, dict) else None


def _cancel(output: dict, calendar: Any) -> None:
    """A deleted or dropped item's Google event is cancelled, so Google can still restore it."""
    event_id = _data_field(output, "cancel_event_id")
    if not event_id:
        _record(output, ok=False, attempted=False, reason="not_applicable")
        return
    if set_event_cancelled(calendar, event_id, True):
        _record(output, ok=True, attempted=True, event_id=event_id, reason="cancelled")
    else:
        _record(output, ok=False, attempted=True, event_id=event_id, reason="cancel_failed")


def _uncancel_reopened(output: dict, calendar: Any) -> None:
    """A reopened task's event comes back from cancelled before it is synced (a full update
    is not relied on to revive it). The outcome rides on the stamp as `reopened`."""
    event_id = _data_field(output, "reopened_event_id")
    if not event_id:
        return
    done = set_event_cancelled(calendar, event_id, False)
    output["data"]["calendar_sync"] = {"reopened": {"ok": done, "event_id": event_id}}


def sync_to_calendar(params: dict, output: dict, ctx: Any) -> None:
    """Post-hook: push changes to Google Calendar (best-effort)."""
    try:
        card_tool = ((ctx or {}).get("tool") or {}).get("schema", {}).get("name") in _CARD_TOOLS
        if card_tool and not (_data_field(output, "cancel_event_id") or _data_field(output, "reopened_event_id")):
            return   # a card edit with no Google entry to touch says nothing about the calendar
        calendar = (ctx or {}).get("calendar")
        if calendar is None or not getattr(calendar, "is_initialized", False):
            _record(
                output, ok=False, attempted=False, reason="calendar_not_configured"
            )
            return
        if not output.get("ok", False):
            return

        tool_name = ctx.get("tool", {}).get("schema", {}).get("name", "")

        if tool_name in _DELETE_TOOLS:
            _cancel(output, calendar)
            return
        if tool_name in _CARD_TOOLS:
            if _data_field(output, "reopened_event_id"):
                _uncancel_reopened(output, calendar)
            else:
                _cancel(output, calendar)
            return
        _uncancel_reopened(output, calendar)

        items = output.get("_items") or []
        if not items:
            _record(output, ok=False, attempted=True, reason="no_items")
            return
        path = items[0]

        vault = ctx.get("vault")
        if vault is None:
            _record(output, ok=False, attempted=True, reason="vault_unavailable")
            return

        try:
            item = vault.read_file(path)
        except Exception:
            _record(output, ok=False, attempted=True, reason="path_unreadable")
            return
        meta = item.get("metadata", {})
        item_type = meta.get("type")
        task_card = _as_task_card(path, item)
        if task_card is not None:
            item, meta, item_type = task_card, task_card["metadata"], "task"
        habit_card = task_card is None and _is_habit_card(path, item)
        if habit_card:
            item_type = "habit"
        # A repeating task card completed is not done: its event moves to the next due date.
        moves_on = task_card is not None and bool(meta.get("repeat")) and meta.get("status") == "active"

        if tool_name in _COMPLETE_TOOLS and meta.get("google_event_id") and not moves_on:
            google_event_id = meta["google_event_id"]
            # mark_event_complete swallows HttpError and returns False — a stale
            # event id (404), a revoked token (401) or a quota trip (403) all
            # come back as a falsy return, never an exception. Reporting success
            # here would be exactly the lie §3.4 forbids.
            marked = _maybe_await(calendar.mark_event_complete(google_event_id))
            if marked:
                _record(output, ok=True, attempted=True, event_id=google_event_id)
            else:
                _record(
                    output,
                    ok=False,
                    attempted=True,
                    reason="mark_complete_failed",
                    event_id=google_event_id,
                )
            return

        # sync_task returns None both for "this task has no due date, there is
        # nothing to put on a calendar" and for "the API call failed". Screen
        # the first case here so the second one can be reported honestly.
        if item_type == "task" and not meta.get("due_date"):
            _record(output, ok=False, attempted=False, reason="no_due_date")
            return
        if item_type not in ("task", "habit"):
            _record(output, ok=False, attempted=False, reason="not_syncable")
            return

        if item_type == "task":
            event_id = _maybe_await(calendar.sync_task(item))
        else:
            event_id = _maybe_await(calendar.sync_habit(item))

        # sync_task answers a failed update by creating a new event: store that id too,
        # or every later sync recreates it and the old ones pile up in the calendar.
        if event_id and event_id != meta.get("google_event_id"):
            if task_card is not None or habit_card:
                vault.update_google_event_id(path, event_id)   # through the card store
            else:
                vault.update_file(path, {"google_event_id": event_id})

        if event_id:
            _record(output, ok=True, attempted=True, event_id=event_id)
        else:
            _record(output, ok=False, attempted=True, reason="no_event_created")
    except Exception as e:
        logger.warning("sync_to_calendar hook failed: %s", e)
        _record(output, ok=False, attempted=True, reason=str(e))
