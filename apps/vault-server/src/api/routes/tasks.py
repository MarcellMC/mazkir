"""Task API routes.

Tasks are activity cards tagged `task` (memory cards step 4, spec §9); every route
here reads and writes them through the vault's TaskBook. The screens these routes
serve are set out in `docs/plans/notes/2026-12-21-tasks-ui-spike.md`.

A `{slug}` is a card's filename stem (or its name), matched exactly and never as a
prefix: the bot sends a whole slug, keying one too long for Telegram's 64-byte
`callback_data` by a hash it resolves against the board itself. Only the legacy
`PATCH /tasks/{name}` still takes a cut name, through `TaskBook.find`.
"""
import asyncio
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from src.main import get_vault, get_calendar, get_cards
from src.auth import verify_api_key
from src.api.routes import item_name
from src.services.async_bridge import maybe_await
from src.services.cards.model import Card
from src.services.cards.store import CardWriteError
from src.services.cards.taskbook import TaskBook, due_of, notes_of, priority_of, tokens_of
from src.services.hooks.sync_to_calendar import sync_to_calendar
from src.services.note_links import link_labels, note_title, resolve_note, wikilinks
from src.services.tool_response import ErrorCode

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tasks", tags=["tasks"], dependencies=[Depends(verify_api_key)])

_ALL_STATUSES = ("active", "paused", "done", "retired")


class TaskCreate(BaseModel):
    name: str
    priority: int = 3
    due_date: str | None = None
    category: str = "personal"
    tokens_on_completion: int = 5


class TaskComplete(BaseModel):
    completed: bool = True


class TaskDecision(BaseModel):
    action: Literal["done", "drop", "pause", "resume", "skip", "new_date"]
    new_due: str | None = None  # YYYY-MM-DD, with new_date


class TaskUndo(BaseModel):
    action: Literal["done", "drop"]
    prev_due: str | None = None  # the due before a repeating task's ✓


# -- helpers ------------------------------------------------------------------


def _book() -> TaskBook:
    book = get_vault().task_book
    if book is None:
        raise HTTPException(503, "Tasks are not available: no task book attached")
    return book


def _today() -> date:
    return datetime.now(get_vault().tz).date()


def _by_slug(cards: list[Card], slug: str) -> Card | None:
    """The one card whose filename stem, or else whose name, is `slug` (case ignored).

    Never a prefix: the bot always sends a whole slug, and a prefix could only
    reach a card the row did not show.
    """
    want = (slug or "").strip().casefold()
    if not want:
        return None
    for key in (lambda c: Path(c.path).stem, lambda c: c.name):
        exact = [c for c in cards if key(c).casefold() == want]
        if exact:
            return exact[0] if len(exact) == 1 else None
    return None


def _task_or_404(slug: str) -> Card:
    card = _by_slug(_book().tasks(statuses=_ALL_STATUSES), slug)
    if card is None:
        raise HTTPException(404, f"Task not found: {slug}")
    return card


def _shown_card_or_404(slug: str) -> Card:
    """A task, or else any card: the board also lists a card whose `state.follow_up` has come."""
    card = _by_slug(_book().tasks(statuses=_ALL_STATUSES), slug)
    if card is None:
        index = get_cards()
        card = _by_slug(index.all(include_retired=True), slug) if index is not None else None
    if card is None:
        raise HTTPException(404, f"Task not found: {slug}")
    return card


def _http(e: CardWriteError) -> HTTPException:
    return HTTPException(404 if e.code == ErrorCode.PATH_NOT_FOUND else 409, e.message)


def _json(value):
    """Dates (in a card's frontmatter or `state`) as ISO strings, recursively."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json(v) for v in value]
    return value


def _day(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%a} {d.day} {d:%b}"


async def _sync_calendar(path: str, tool: str) -> dict | None:
    """Bring the card's Google event in line, by the agent's own `sync_to_calendar` rule.

    As `complete_task`, a one-off's event is marked complete and a repeating task's
    moves to its next due; as `update_task`, the event is rewritten from the card.
    Best-effort: the outcome is returned, never raised.
    """
    calendar = get_calendar()
    if calendar is None or not getattr(calendar, "is_initialized", False):
        return None
    output = {"ok": True, "data": {}, "_items": [path]}
    ctx = {"calendar": calendar, "vault": get_vault(), "tool": {"schema": {"name": tool}}}
    await asyncio.to_thread(sync_to_calendar, {}, output, ctx)
    outcome = output["data"].get("calendar_sync")
    if outcome and not outcome.get("ok") and outcome.get("attempted"):
        logger.warning("calendar sync after %s on %s failed: %s", tool, path, outcome.get("reason"))
    return outcome


async def _set_event_cancelled(card: Card, cancelled: bool) -> bool | None:
    """Cancel a dropped task's Google event, or put it back when the task returns.

    Cancelled, never deleted: Google keeps the entry, so a restore can bring it back.
    Best-effort, like `_sync_calendar`: None when there is nothing to do, False (logged)
    when Google refused or failed, never raised.
    """
    event_id = card.meta.get("google_event_id")
    calendar = get_calendar()
    if not event_id or calendar is None or not getattr(calendar, "is_initialized", False):
        return None
    call = calendar.cancel_event if cancelled else calendar.uncancel_event
    try:
        done = bool(await asyncio.to_thread(lambda: maybe_await(call(event_id))))
    except Exception as e:
        logger.warning("%s of %s's event %s failed: %s",
                       "cancel" if cancelled else "uncancel", card.name, event_id, e)
        return False
    if not done:
        logger.warning("%s of %s's event %s failed",
                       "cancel" if cancelled else "uncancel", card.name, event_id)
    return done


# -- routes -------------------------------------------------------------------


@router.get("")
async def list_tasks():
    vault = get_vault()
    tasks = vault.list_active_tasks()
    return [
        {
            "name": item_name(t),
            "priority": t["metadata"].get("priority", 3),
            "due_date": t["metadata"].get("due_date"),
            "category": t["metadata"].get("category", "personal"),
            "status": t["metadata"].get("status", "active"),
            "google_event_id": t["metadata"].get("google_event_id"),
            "path": t["path"],
        }
        for t in tasks
    ]


@router.post("", status_code=201)
async def create_task(body: TaskCreate):
    vault = get_vault()
    calendar = get_calendar()

    result = vault.create_task(
        name=body.name,
        priority=body.priority,
        due_date=body.due_date,
        category=body.category,
        tokens_on_completion=body.tokens_on_completion,
    )

    # Sync to calendar if enabled and task has due date
    if calendar and calendar.is_initialized and body.due_date:
        try:
            event_id = await calendar.sync_task(result)
            if event_id:
                vault.update_google_event_id(result["path"], event_id)
                result["metadata"]["google_event_id"] = event_id
        except Exception:
            pass  # Calendar sync is best-effort

    return {
        "name": result["metadata"]["name"],
        "priority": result["metadata"]["priority"],
        "due_date": result["metadata"].get("due_date"),
        "category": result["metadata"]["category"],
        "tokens_on_completion": result["metadata"].get("tokens_on_completion", 5),
        "path": result["path"],
        "google_event_id": result["metadata"].get("google_event_id"),
    }


@router.get("/board")
async def task_board():
    """/tasks in sections: coming up, needs a decision, by priority, repeating, done today, dropped."""
    return _book().board(today=_today())


@router.post("/{slug}/decide")
async def decide_task(slug: str, body: TaskDecision):
    """One decision on a task, from the list or its screen. ✓ and ✕ answer with the
    `undo` the bot holds for its ↶; the server keeps no undo state."""
    card = _task_or_404(slug)
    if body.action == "new_date" and not body.new_due:
        raise HTTPException(422, "new_date needs new_due as YYYY-MM-DD")
    try:
        result = _book().decide(card.name, body.action, today=_today(), new_due=body.new_due)
    except CardWriteError as e:
        raise _http(e)

    name = result["name"]
    out: dict = {"ok": True, "name": name}
    if body.action == "done":
        await _sync_calendar(result["path"], "complete_task")
        toast = f"✓ {name} done (+{result['tokens_earned']} tokens)"
        out["undo"] = {"action": "done"}
        if result["repeating"]:
            toast += f" · next {_day(result['next_due'])}"
            out["undo"]["prev_due"] = result["prev_due"]
    elif body.action == "drop":
        await _set_event_cancelled(card, True)
        toast = "Dropped — ↶ Undo to bring it back"
        out["undo"] = {"action": "drop"}
    elif body.action == "pause":
        toast = f"⏸ {name} paused"
    elif body.action == "resume":
        toast = f"▶ {name} is back"
    else:  # skip, new_date: the deadline moved, and its event with it
        await _sync_calendar(result["path"], "update_task")
        verb = "skipped, next due" if body.action == "skip" else "due"
        toast = f"{name} {verb} {_day(result['due'])}"
    out["toast"] = toast
    return out


@router.post("/{slug}/undo")
async def undo_task(slug: str, body: TaskUndo):
    """Take back a ✓ or ✕, as the decide response's `undo` describes it."""
    card = _task_or_404(slug)
    try:
        result = _book().undo(card.name, body.action, today=_today(), prev_due=body.prev_due)
    except CardWriteError as e:
        raise _http(e)
    if body.action == "done":
        await _sync_calendar(result["path"], "update_task")
    else:
        await _set_event_cancelled(card, False)
    return {"ok": True, "toast": "↶ Undone"}


@router.post("/{slug}/restore")
async def restore_task(slug: str):
    """Bring a dropped (`retired`) task back to active: the DROPPED row's ↶."""
    card = _task_or_404(slug)
    if card.status != "retired":
        raise HTTPException(409, f"{card.name} was not dropped")
    try:
        _book().undo(card.name, "drop", today=_today())
    except CardWriteError as e:
        raise _http(e)
    await _set_event_cancelled(card, False)
    return {"ok": True, "toast": "↶ Back"}


@router.get("/{slug}/links/{i}")
async def task_link(slug: str, i: int):
    """The note the task's i-th distinct wikilink in its notes names (embeds skipped)."""
    card = _shown_card_or_404(slug)
    links = wikilinks(notes_of(card.body))
    if not 0 <= i < len(links):
        raise HTTPException(404, "No such link")
    link = links[i]
    note = resolve_note(get_vault(), link["target"])
    if note is None:
        raise HTTPException(404, f"Note not found: {link['target']}")
    return {"name": note_title(note) or link["alias"] or link["target"], "content": note["content"]}


@router.get("/{slug}")
async def get_task(slug: str):
    """Full task detail by filename slug (whole, never a prefix). `content` is
    the card's notes: the Completion Log and History sections are left out."""
    card = _shown_card_or_404(slug)
    meta = card.meta
    notes = notes_of(card.body)
    due = due_of(card)
    state = meta.get("state")
    return {
        "name": card.name,
        "slug": Path(card.path).stem,
        "status": card.status,
        "priority": priority_of(card),
        "due_date": due.isoformat() if due else None,
        "category": TaskBook.legacy(card)["metadata"]["category"],
        "tokens_on_completion": tokens_of(card),
        "created": _json(meta.get("created")),
        "updated": _json(meta.get("updated")),
        "google_event_id": meta.get("google_event_id"),
        "path": card.path,
        "content": notes,
        "state": _json(state) if isinstance(state, dict) else None,
        "links": link_labels(get_vault(), notes),
    }


@router.patch("/{name}")
async def complete_task(name: str, body: TaskComplete):
    if not body.completed:
        raise HTTPException(400, "Only completion is supported via PATCH")

    # Accept either a filename slug (from inline keyboards) or a task name
    book = _book()
    card = _by_slug(book.tasks(statuses=_ALL_STATUSES), name) or book.find(name)
    if card is None:
        raise HTTPException(404, f"Task not found: {name}")
    try:
        result = book.complete(card.name, today=_today())
    except CardWriteError as e:
        raise _http(e)
    await _sync_calendar(result["path"], "complete_task")

    return {
        "task_name": result["name"],
        "tokens_earned": result["tokens_earned"],
        "archive_path": result["path"],
    }
