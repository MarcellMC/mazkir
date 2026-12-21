"""TaskBook: tasks held as activity cards tagged `task` (spec §9).

Reads go through the card index, writes through the card store, so a task card is
validated like any other card. The board (`/tasks`) is derived on every call from
`due`, `priority`, `heads_up`, `repeat`, `updated` and `state.follow_up`; nothing
about it is stored. A card hand-edited in Obsidian is read leniently: the old
`due_date:` stands in for `due:`, a typed `priority: "4"` or `heads_up: 7` is
coerced, and none of that is ever written back in the old form.
"""
from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterable
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..completion_log import (
    CompletionEntry,
    append_completion,
    parse_completion_log,
    render_completion_log,
)
from ..daily_tasks import replace_or_append_section
from ..tool_response import ErrorCode
from .index import CardIndex
from .model import Card, name_key, wikilink_targets
from .store import CardStore, CardWriteError
from .task_rules import (
    DEFAULT_PRIORITY,
    STALE_DAYS,
    as_date,
    heads_up_from,
    next_due,
    parse_duration,
    parse_repeat,
)

logger = logging.getLogger(__name__)

TASK_TAG = "task"
DEFAULT_TOKENS = 5
DEFAULT_CATEGORY = "personal"
ACTIONS = ("done", "pause", "drop", "skip", "resume", "new_date")
_NOT_A_CATEGORY = {TASK_TAG, "habit"}
_FAR_FUTURE = date(9999, 12, 31)
_OPEN = ("active", "paused")
_ALL_STATUSES = ("active", "paused", "done", "retired")
_UPDATABLE = frozenset({"priority", "due", "repeat", "heads_up", "belongs_to", "category", "status"})


# Body sections Mazkir writes itself: the completion log and the store's history of
# replaced values (`## History`, store.HISTORY_HEADING). They are records, not notes.
_MACHINE_SECTIONS = frozenset({"completion log", "history"})
_HEADING = re.compile(r"^(#{1,2})\s+(.*?)\s*$")


def notes_of(body: str) -> str:
    """A card's notes: its body without the sections Mazkir writes.

    A `## Completion Log` or `## History` section runs to the next `#`/`##`
    heading; everything else is kept as written.
    """
    kept: list[str] = []
    skipping = False
    for line in (body or "").split("\n"):
        m = _HEADING.match(line)
        if m:
            skipping = len(m.group(1)) == 2 and m.group(2).casefold() in _MACHINE_SECTIONS
        if not skipping:
            kept.append(line)
    return "\n".join(kept).strip("\n")


# -- lenient reads of hand-editable fields ------------------------------------


def _raw_due(card: Card) -> Any:
    """`due`, or the legacy `due_date` when `due` is absent, as written."""
    return card.meta["due"] if "due" in card.meta else card.meta.get("due_date")


def due_of(card: Card) -> date | None:
    """The deadline, as a date."""
    return as_date(_raw_due(card))


def priority_of(card: Card) -> int:
    """1-5; a typed `"4"` reads as 4, anything unreadable as the default."""
    value = card.meta.get("priority")
    number = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    return number if number is not None and 1 <= number <= 5 else DEFAULT_PRIORITY


def heads_up_of(card: Card) -> str | None:
    """`heads_up` as the rules read it: a bare number means days."""
    value = card.meta.get("heads_up")
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return f"{value}d"
    return str(value)


def tokens_of(card: Card) -> int:
    value = card.meta.get("tokens_on_completion", DEFAULT_TOKENS)
    try:
        return int(value)
    except (TypeError, ValueError):
        return DEFAULT_TOKENS


def _repeat_of(card: Card):
    """The card's repeat rule, or None. A hand-typed rule that does not parse is None."""
    text = card.meta.get("repeat")
    if not text:
        return None
    try:
        return parse_repeat(str(text))
    except ValueError:
        return None


def _follow_up_of(card: Card) -> date | None:
    state = card.meta.get("state")
    return as_date(state.get("follow_up")) if isinstance(state, dict) else None


def _touched_of(card: Card) -> date | None:
    return as_date(card.meta.get("updated")) or as_date(card.meta.get("created"))


def _slug(card: Card) -> str:
    return Path(card.path).stem


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


class NotATask(CardWriteError):
    """The query names a card exactly, and that card is not a task."""


def _ambiguous(query: str, cards: list[Card]) -> CardWriteError:
    return _fail(
        ErrorCode.AMBIGUOUS_MATCH,
        f"{query!r} matches more than one task: {', '.join(c.name for c in cards)}.",
    )


def _fail(code: ErrorCode, message: str) -> CardWriteError:
    return CardWriteError(code, message)


def warn_legacy_task_files(vault_path) -> None:
    """At startup: task files left in 40-tasks/active/ are no longer read, so say so once."""
    left = len(list((Path(vault_path) / "40-tasks" / "active").glob("*.md")))
    if left:
        logger.warning("%d task files still in 40-tasks/active; run scripts/tasks_to_cards.py", left)


class TaskBook:
    def __init__(self, vault, index: CardIndex, store: CardStore, tz: str):
        self._vault = vault
        self._index = index
        self._store = store
        self._tz = ZoneInfo(tz)
        self._lock = threading.RLock()

    # -- reads -----------------------------------------------------------

    @staticmethod
    def is_task(card: Card) -> bool:
        return card.category == "activity" and TASK_TAG in card.tags

    def tasks(self, statuses: Iterable[str] = ("active",)) -> list[Card]:
        wanted = set(statuses)
        return [
            c for c in self._index.all(include_retired=True)
            if self.is_task(c) and c.status in wanted
        ]

    @staticmethod
    def legacy(card: Card) -> dict:
        """The old task dict `{path, metadata, content}`, as `VaultService.list_active_tasks` gave it.

        `due_date`, `category`, `status` and a coerced `priority` are read-only aliases
        on a copy of the frontmatter; nothing here is ever written back. `due_date` is
        an ISO string, as the old quoted frontmatter gave it: callers compare it with
        strings, put it in JSON, and the calendar reads a string as a date.
        """
        metadata = dict(card.meta)
        due = due_of(card)
        metadata["due_date"] = due.isoformat() if due is not None else _raw_due(card)
        metadata["priority"] = priority_of(card)
        metadata["category"] = next(
            (t for t in card.tags if t not in _NOT_A_CATEGORY), DEFAULT_CATEGORY
        )
        metadata["status"] = card.status
        return {"path": card.path, "metadata": metadata, "content": card.body}

    def list_active(self) -> list[dict]:
        cards = sorted(
            self.tasks(),
            key=lambda c: (-priority_of(c), due_of(c) or _FAR_FUTURE, name_key(c.name)),
        )
        return [self.legacy(c) for c in cards]

    def lookup(self, name_or_slug: str) -> Card:
        """The task `name_or_slug` names; raises CardWriteError unless that is exactly one.

        An exact name, alias or filename stem reaches a task in any status, so a
        done or dropped task can be reopened, undone or restored by its name. When
        the exact match is a card that is not a task, that is the answer (`NotATask`):
        it is never passed over for a task whose name merely starts the same way.
        Only after that, a unique filename prefix among active and paused tasks, so
        a finished task never shadows an open one.
        """
        want = (name_or_slug or "").strip()
        exact = self._index.candidates(want) if want else []
        if not exact and want:
            key = want.casefold()
            exact = [c for c in self.tasks(statuses=_ALL_STATUSES) if _slug(c).casefold() == key]
        if exact:
            tasks = [c for c in exact if self.is_task(c)]
            if len(tasks) == 1:
                return tasks[0]
            if tasks:
                raise _ambiguous(want, tasks)
            other = exact[0]
            raise NotATask(
                ErrorCode.PATH_NOT_FOUND,
                f"{want!r} names the {other.category} card {other.name!r}, which is not a task.",
            )
        key = want.casefold()
        prefixed = sorted(
            (c for c in self.tasks(statuses=_OPEN) if key and _slug(c).casefold().startswith(key)),
            key=lambda c: name_key(c.name),
        )
        if len(prefixed) == 1:
            return prefixed[0]
        if prefixed:
            raise _ambiguous(want, prefixed)
        raise _fail(ErrorCode.PATH_NOT_FOUND, f"No task named {want!r}.")

    def find(self, name_or_slug: str) -> Card | None:
        """`lookup`, or None when the query names no single task."""
        try:
            return self.lookup(name_or_slug)
        except CardWriteError:
            return None

    def at_path(self, path: str) -> Card | None:
        """The task card stored at `path` (vault-relative), in any status."""
        return next((c for c in self._index.all(include_retired=True)
                     if c.path == path and self.is_task(c)), None)

    def needs_sync(self) -> list[dict]:
        return [
            self.legacy(c) for c in self.tasks()
            if due_of(c) is not None and not c.meta.get("google_event_id")
        ]

    def _require(self, name: str) -> Card:
        return self.lookup(name)

    def _name_taken(self, name: str) -> CardWriteError | None:
        """Why a new task cannot be called `name`: which card holds it, its status, what to do."""
        holders = self._index.candidates(name)
        if not holders:
            return None
        card = holders[0]
        if not self.is_task(card):
            return _fail(
                ErrorCode.STATE_CONFLICT,
                f"{name!r} is taken by the {card.category} card {card.name!r} ({card.status}), "
                "which is not a task. Give the task another name.",
            )
        if card.status in ("done", "retired"):
            what = "a done task" if card.status == "done" else "a dropped task"
            done = as_date(card.meta.get("done")) if card.status == "done" else None
            since = f", finished {done.isoformat()}" if done else ""
            return _fail(
                ErrorCode.STATE_CONFLICT,
                f"{name!r} is the name of {what}, {card.name!r}{since}. Reopen it with update_task "
                "(status: active; a repeating task also needs a due), or give the new task another name.",
            )
        return _fail(
            ErrorCode.STATE_CONFLICT,
            f"{name!r} is already the {card.status} task {card.name!r}. Change it with update_task, "
            "or give the new task another name.",
        )

    # -- writes ----------------------------------------------------------

    def create(
        self,
        name: str,
        *,
        priority: int = DEFAULT_PRIORITY,
        due: date | str | None = None,
        tags: Iterable[str] = (),
        belongs_to: str | None = None,
        repeat: str | None = None,
        heads_up: str | None = None,
        tokens_on_completion: int = DEFAULT_TOKENS,
        body: str = "",
        today: date,
    ) -> Card:
        if isinstance(priority, bool) or not isinstance(priority, int) or not 1 <= priority <= 5:
            raise _fail(ErrorCode.SCHEMA_INVALID, f"priority must be 1-5, got {priority!r}.")
        due_date = None
        if due is not None:
            due_date = as_date(due)
            if due_date is None:
                raise _fail(ErrorCode.SCHEMA_INVALID, f"due must be a date (YYYY-MM-DD), got {due!r}.")
        if repeat:
            try:
                parse_repeat(repeat)
            except ValueError as e:
                raise _fail(ErrorCode.SCHEMA_INVALID, str(e)) from e
            if due_date is None:
                raise _fail(ErrorCode.SCHEMA_INVALID, "A repeating task needs a due date: its first occurrence.")
        if heads_up is not None and parse_duration(str(heads_up)) is None:
            raise _fail(ErrorCode.SCHEMA_INVALID, f"heads_up must look like '7d' or '2w', got {heads_up!r}.")

        tag_list = [TASK_TAG]
        for tag in tags or ():
            tag = str(tag).strip().lstrip("#")
            if tag and tag not in tag_list:
                tag_list.append(tag)
        fields: dict = {"tags": tag_list, "priority": priority,
                        "tokens_on_completion": tokens_on_completion}
        if due_date is not None:
            fields["due"] = due_date
        if repeat:
            fields["repeat"] = repeat
        if heads_up is not None:
            fields["heads_up"] = str(heads_up)
        if belongs_to:
            fields["belongs_to"] = belongs_to
        taken = self._name_taken(name)
        if taken is not None:
            raise taken
        return self._store.create("activity", name, fields, body, today=today)

    def update(self, name: str, changes: dict, *, note: str | None = None, today: date) -> dict:
        """Change a task's fields through the store; the changed fields are logged in `## History`.

        `changes` may hold `priority`, `due`, `repeat`, `heads_up`, `belongs_to`
        (None removes it), `category` (the task's category tag) and `status`
        (`active` or `paused`: finishing goes through `complete`, dropping through
        `decide`). `note` is appended to the body. Returns `{name, path, changes}`.
        """
        unknown = set(changes) - _UPDATABLE
        if unknown:
            raise _fail(ErrorCode.SCHEMA_INVALID, f"Not a task field: {', '.join(sorted(unknown))}.")
        with self._lock:
            card = self._require(name)
            set_fields: dict = {}
            unset: list[str] = []
            log: list[str] = []

            def change(field: str, old: Any, new: Any) -> None:
                if new == old:
                    return
                if new is None:
                    unset.append(field)
                    log.append(f"{field} {old} removed")
                else:
                    set_fields[field] = new
                    log.append(f"{field} {old if old is not None else '—'} → {new}")

            if "status" in changes:
                status = changes["status"]
                if status == "done":
                    raise _fail(ErrorCode.SCHEMA_INVALID,
                                "Finish a task with complete_task: it pays the tokens and moves a repeating task on.")
                if status == "retired":
                    raise _fail(ErrorCode.SCHEMA_INVALID, "Drop a task with archive_task.")
                if status not in ("active", "paused"):
                    raise _fail(ErrorCode.SCHEMA_INVALID, f"status must be active or paused, got {status!r}.")
                change("status", card.status, status)
                if status == "active" and "done" in card.meta:
                    unset.append("done")
            if "priority" in changes:
                priority = changes["priority"]
                if isinstance(priority, bool) or not isinstance(priority, int) or not 1 <= priority <= 5:
                    raise _fail(ErrorCode.SCHEMA_INVALID, f"priority must be 1-5, got {priority!r}.")
                change("priority", priority_of(card), priority)

            due = due_of(card)
            if "due" in changes:
                wanted = None if changes["due"] is None else as_date(changes["due"])
                if changes["due"] is not None and wanted is None:
                    raise _fail(ErrorCode.SCHEMA_INVALID, f"due must be a date (YYYY-MM-DD), got {changes['due']!r}.")
                if wanted != due:
                    log.append(f"due {_iso(due) or '—'} → {_iso(wanted)}" if wanted else f"due {_iso(due)} removed")
                    if wanted is not None:
                        set_fields["due"] = wanted
                    elif "due" in card.meta:
                        unset.append("due")
                    unset += self._legacy_due_key(card)  # never both, never the old form
                    due = wanted
            repeat = card.meta.get("repeat") or None
            if "repeat" in changes:
                wanted = changes["repeat"] or None
                if wanted is not None:
                    try:
                        parse_repeat(str(wanted))
                    except ValueError as e:
                        raise _fail(ErrorCode.SCHEMA_INVALID, str(e)) from e
                change("repeat", repeat, wanted)
                repeat = wanted
            if repeat and due is None:
                raise _fail(ErrorCode.SCHEMA_INVALID, "A repeating task needs a due date: its next occurrence.")
            if "heads_up" in changes:
                wanted = changes["heads_up"]
                if wanted is not None and parse_duration(str(wanted)) is None:
                    raise _fail(ErrorCode.SCHEMA_INVALID, f"heads_up must look like '7d' or '2w', got {wanted!r}.")
                change("heads_up", heads_up_of(card), None if wanted is None else str(wanted))
            if "belongs_to" in changes:
                old = card.links.get("belongs_to")
                wanted = wikilink_targets(changes["belongs_to"] or None)
                change("belongs_to", old[0] if old else None, wanted[0] if wanted else None)
            if changes.get("category"):
                category = str(changes["category"]).strip().lstrip("#")
                old = next((t for t in card.tags if t not in _NOT_A_CATEGORY), None)
                if category and category != old:
                    rest = [t for t in card.tags if t not in (TASK_TAG, old, category)]
                    set_fields["tags"] = [TASK_TAG, category, *rest]
                    log.append(f"category {old or '—'} → {category}")

            note = (note or "").strip()
            if not set_fields and not unset and not note:
                return {"name": card.name, "path": card.path, "changes": []}
            if "due_date" in card.meta and "due_date" not in unset:
                # A hand-typed `due_date:` is rewritten as `due:` on any write, never kept.
                unset.append("due_date")
                if due is not None and "due" not in set_fields:
                    set_fields["due"] = due
            updated = self._store.update(
                card.name, set_fields=set_fields, unset=unset, append_body=note or None,
                history="; ".join(log) or None, today=today,
            )
            return {"name": updated.name, "path": updated.path, "changes": log}

    def delete(self, name: str) -> str:
        """Remove a task card for good; returns the path it had."""
        with self._lock:
            return self._store.delete(self._require(name).name)

    def set_google_event_id(self, path: str, event_id: str, *, today: date) -> Card:
        """Record a card's Google Calendar event through the store, so the card is validated."""
        card = next((c for c in self._index.all(include_retired=True) if c.path == path), None)
        if card is None:
            raise _fail(ErrorCode.PATH_NOT_FOUND, f"No card at {path}.")
        return self._store.update(card.name, set_fields={"google_event_id": event_id}, today=today)

    def complete(self, name: str, *, today: date) -> dict:
        with self._lock:
            card = self._require(name)
            rule = _repeat_of(card)
            due = due_of(card)
            amount = tokens_of(card)
            if rule is None:
                if card.status == "done":
                    raise _fail(ErrorCode.ALREADY_DONE, f"{card.name!r} is already done.")
                self._store.update(card.name, set_fields={"status": "done", "done": today}, today=today)
                next_iso = None
            else:
                self._check_not_too_early(card, due, today)
                base = max(today, due) if due else today
                new_due = next_due(rule, base, anchor=due or today)
                body = append_completion(card.body, self._moment(today))
                self._store.update(
                    card.name, set_fields={"due": new_due}, unset=self._legacy_due_key(card),
                    body=body, today=today,
                )
                next_iso = new_due.isoformat()
            self._vault.update_tokens(amount, f"Completed: {card.name}", date=today.isoformat())
            return {
                "name": card.name,
                "path": card.path,
                "tokens_earned": amount,
                "repeating": rule is not None,
                "next_due": next_iso,
                "prev_due": _iso(due),
            }

    def decide(self, name: str, action: str, *, today: date, new_due: date | str | None = None) -> dict:
        if action not in ACTIONS:
            raise _fail(
                ErrorCode.SCHEMA_INVALID, f"Unknown action {action!r}: use one of {', '.join(ACTIONS)}."
            )
        if action == "done":
            return {**self.complete(name, today=today), "action": "done"}
        with self._lock:
            card = self._require(name)
            prev_due = due_of(card)
            set_fields: dict = {}
            unset: list[str] = []
            history = None
            if action == "pause":
                set_fields["status"] = "paused"
            elif action == "resume":
                set_fields["status"] = "active"
            elif action == "drop":
                set_fields["status"] = "retired"
                history = "dropped"
            elif action == "skip":
                rule = _repeat_of(card)
                if rule is None:
                    raise _fail(ErrorCode.SCHEMA_INVALID, f"{card.name!r} does not repeat; there is no cycle to skip.")
                base = max(today, prev_due) if prev_due else today
                set_fields["due"] = next_due(rule, base, anchor=prev_due or today)
                unset = self._legacy_due_key(card)
            else:  # new_date
                parsed = as_date(new_due) if new_due is not None else None
                if parsed is None:
                    raise _fail(ErrorCode.SCHEMA_INVALID, "new_date needs new_due as a date (YYYY-MM-DD).")
                set_fields["due"] = parsed
                unset = self._legacy_due_key(card)
            updated = self._store.update(
                card.name, set_fields=set_fields, unset=unset, history=history, today=today
            )
            return {
                "name": updated.name,
                "path": updated.path,
                "action": action,
                "status": updated.status,
                "due": _iso(due_of(updated)),
                "prev_due": _iso(prev_due),
            }

    def undo(self, name: str, action: str, *, today: date, prev_due: date | str | None = None) -> dict:
        if action not in ("done", "drop"):
            raise _fail(ErrorCode.SCHEMA_INVALID, f"Only done and drop can be undone, not {action!r}.")
        with self._lock:
            card = self._require(name)
            if action == "drop":
                if card.status != "retired":
                    raise _fail(ErrorCode.STATE_CONFLICT, f"{card.name!r} was not dropped.")
                self._store.update(card.name, set_fields={"status": "active"}, today=today)
                return {"name": card.name, "path": card.path, "action": "drop", "tokens_returned": 0}

            amount = tokens_of(card)
            if _repeat_of(card) is None:
                if card.status != "done":
                    raise _fail(ErrorCode.STATE_CONFLICT, f"{card.name!r} is not done.")
                self._store.update(card.name, set_fields={"status": "active"}, unset=["done"], today=today)
            else:
                restored = as_date(prev_due) if prev_due is not None else None
                if restored is None:
                    raise _fail(
                        ErrorCode.SCHEMA_INVALID,
                        "Undoing a repeating task needs prev_due, the due date before the completion.",
                    )
                entries = parse_completion_log(card.body)
                last_today = next(
                    (i for i in range(len(entries) - 1, -1, -1) if entries[i].at.date() == today), None
                )
                if last_today is None:
                    raise _fail(ErrorCode.STATE_CONFLICT, f"{card.name!r} has no completion logged on {today}.")
                del entries[last_today]
                body = self._with_log(card.body, entries)
                self._store.update(
                    card.name, set_fields={"due": restored}, unset=self._legacy_due_key(card),
                    body=body, today=today,
                )
            self._vault.update_tokens(-amount, f"Undo: {card.name}", date=today.isoformat())
            return {"name": card.name, "path": card.path, "action": "done", "tokens_returned": amount}

    # -- the board -------------------------------------------------------

    def board(self, *, today: date) -> dict:
        coming_up: list[tuple[date, dict]] = []
        needs: list[tuple[int, int, dict]] = []
        repeating: list[tuple[date, dict]] = []
        by_priority: list[tuple[int, date, str, dict]] = []
        placed: set[str] = set()

        for card in self.tasks():
            due = due_of(card)
            is_repeating = _repeat_of(card) is not None
            if due is not None and due < today:
                kind = "missed" if is_repeating else "overdue"
                days = (today - due).days
                needs.append((0, -days, self._item(card, due, kind, kind, days, is_repeating)))
                placed.add(card.path)
                continue
            touched = _touched_of(card)
            if due is None and touched is not None and (today - touched).days >= STALE_DAYS:
                days = (today - touched).days
                needs.append((1, -days, self._item(card, None, "idle", "idle", days, is_repeating)))
                placed.add(card.path)
                continue
            if due is not None and heads_up_from(due, priority_of(card), heads_up_of(card)) <= today:
                coming_up.append((due, self._item(card, due, "due", "coming_up", (due - today).days, is_repeating)))
                placed.add(card.path)
                continue
            follow_up = _follow_up_of(card)
            if follow_up is not None and follow_up <= today:
                coming_up.append((follow_up, self._item(card, due, "follow_up", "coming_up", None, is_repeating)))
                placed.add(card.path)
                continue
            item = self._item(card, due, None, "other", None, is_repeating)
            if is_repeating:
                repeating.append((due or _FAR_FUTURE, item))
            else:
                by_priority.append((-priority_of(card), due or _FAR_FUTURE, name_key(card.name), item))
            placed.add(card.path)

        for card in self._index.all():
            if card.path in placed or card.status != "active" or self.is_task(card):
                continue
            follow_up = _follow_up_of(card)
            if follow_up is not None and follow_up <= today:
                coming_up.append((follow_up, self._item(card, None, "follow_up", "coming_up", None, False)))

        done_today, dropped = [], []
        for card in self.tasks(statuses=("done", "retired")):
            if card.status == "done" and as_date(card.meta.get("done")) == today:
                done_today.append(self._short(card))
            elif card.status == "retired" and self._dropped_on(card, today):
                dropped.append(self._short(card))

        return {
            "today": today.isoformat(),
            "coming_up": [i for _d, i in sorted(coming_up, key=lambda x: (x[0], name_key(x[1]["name"])))],
            "needs_decision": [i for *_k, i in sorted(needs, key=lambda x: (x[0], x[1], name_key(x[2]["name"])))],
            "by_priority": [i for *_k, i in sorted(by_priority, key=lambda x: x[:3])],
            "repeating": [i for _d, i in sorted(repeating, key=lambda x: (x[0], name_key(x[1]["name"])))],
            "done_today": sorted(done_today, key=lambda i: name_key(i["name"])),
            "dropped": sorted(dropped, key=lambda i: name_key(i["name"])),
        }

    # -- helpers ---------------------------------------------------------

    def _item(self, card: Card, due: date | None, reason: str | None, kind: str,
              days: int | None, is_repeating: bool) -> dict:
        return {
            "name": card.name,
            "slug": _slug(card),
            "priority": priority_of(card),
            "due": _iso(due),
            "reason": reason,
            "kind": kind,
            "days": days,
            "repeating": is_repeating,
            # False for a card listed for its `state.follow_up` that is not a task:
            # it can be opened, never done or dropped from /tasks.
            "task": self.is_task(card),
        }

    @staticmethod
    def _short(card: Card) -> dict:
        return {"name": card.name, "slug": _slug(card), "priority": priority_of(card)}

    @staticmethod
    def _dropped_on(card: Card, today: date) -> bool:
        if as_date(card.meta.get("updated")) == today:
            return True
        return f"- {today.isoformat()}: dropped" in card.body

    def _check_not_too_early(self, card: Card, due: date | None, today: date) -> None:
        """Completing a repeating task twice must not skip a cycle (Review Focus 1)."""
        if due is None:
            return
        if heads_up_from(due, priority_of(card), heads_up_of(card)) > today:
            raise _fail(
                ErrorCode.ALREADY_DONE,
                f"{card.name!r} is next due {due.isoformat()}; it is not up yet.",
            )
        logged_today = any(e.at.date() == today for e in parse_completion_log(card.body))
        if logged_today and due > today:
            raise _fail(
                ErrorCode.ALREADY_DONE,
                f"{card.name!r} was already done today; it is next due {due.isoformat()}.",
            )

    def _moment(self, today: date) -> datetime:
        now = datetime.now(self._tz).replace(microsecond=0)
        return now if now.date() == today else datetime.combine(today, time(12), tzinfo=self._tz)

    @staticmethod
    def _legacy_due_key(card: Card) -> list[str]:
        """Writing `due` retires a hand-typed `due_date`, so the card never holds both."""
        return ["due_date"] if "due_date" in card.meta else []

    @staticmethod
    def _with_log(body: str, entries: list[CompletionEntry]) -> str:
        section = "## Completion Log\n" + (render_completion_log(entries) if entries else "")
        return replace_or_append_section(body, "Completion Log", section)
