"""Tags not on the owner's list, asked about on the reply (tags spec §5, §10 calls 1-3).

Every write path runs its tags through `apply_tags`:
- a tag that normalises to the list (a key, a variant, any case, with or without `#`) is
  written as its canonical key, and so is a system tag;
- an unknown tag the owner typed (it is in the owner's message, `TagList.owner_typed`) is
  written as typed and asked about: a `new` question;
- an unknown tag Mazkir chose is not written and is proposed: a `propose` question.
No list (no file, or a malformed one) means tags pass through as given and nothing is asked.

A turn opens `collecting(store)`, as trip receipts do (`location/turn_receipts.py`), and
reads the list on its way out. A question record is
`{"id": <8 hex>, "kind": "new"|"propose", "tag", "closest": <tag|None>, "refs": [item_ref]}`,
one per tag per turn: a second item with the same tag adds to `refs`. An item ref is
`{"kind": "file", "path"}` or `{"kind": "event", "date", "event_id"}`.

Records persist in `data/tag_questions.json`, so the tap route can find them, and are
dropped after 7 days. A tag the owner dismissed today is not asked again; the dismissal is
kept here rather than in the bot because the server is what raises the question (ruling R1).

A create path does not know its item until it is written, so it calls `sort_tags` before
the write and `ask` with the new item's ref after it; `apply_tags` is both at once.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Iterator
from zoneinfo import ZoneInfo

from .vault_service import _replace_atomically

logger = logging.getLogger(__name__)

KEEP_DAYS = 7

Ask = tuple[str, str]  # (kind, tag)


def _clean(tag) -> str:
    return str(tag or "").strip().lstrip("#").strip()


class TagQuestionStore:
    """`data/tag_questions.json`: `{"questions": {id: record}, "dismissed": {tag: date}}`."""

    def __init__(self, path: Path, tz: str | None = None):
        self.path = Path(path)
        self._tz = ZoneInfo(tz) if tz else None
        self._lock = threading.Lock()

    def _now(self) -> datetime:
        return datetime.now(self._tz) if self._tz else datetime.now().astimezone()

    def _today(self) -> date:
        return self._now().date()

    def _read(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError) as e:
            logger.warning("Tag questions file %s unreadable, starting empty: %s", self.path, e)
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        questions = raw.get("questions") if isinstance(raw.get("questions"), dict) else {}
        dismissed = raw.get("dismissed") if isinstance(raw.get("dismissed"), dict) else {}
        return {"questions": questions, "dismissed": dismissed}

    def _write(self, data: dict) -> None:
        cutoff = self._now() - timedelta(days=KEEP_DAYS)
        kept = {}
        for qid, record in data["questions"].items():
            try:
                created = datetime.fromisoformat(record.get("created", ""))
            except (TypeError, ValueError, AttributeError):
                continue
            if created.tzinfo is None:
                created = created.astimezone()
            if created >= cutoff:
                kept[qid] = record
        today = self._today().isoformat()
        data = {
            "questions": kept,
            "dismissed": {t: d for t, d in data["dismissed"].items() if d == today},
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _replace_atomically(self.path, json.dumps(data, ensure_ascii=False, indent=1))

    def save(self, record: dict) -> None:
        """Add or replace one question record, stamped `created` the first time."""
        with self._lock:
            data = self._read()
            old = data["questions"].get(record["id"]) or {}
            data["questions"][record["id"]] = {
                **record, "created": old.get("created") or self._now().isoformat(),
            }
            self._write(data)

    def get(self, question_id: str) -> dict | None:
        with self._lock:
            return self._read()["questions"].get(question_id)

    def dismiss(self, tag: str) -> None:
        """✕ on a question: not asked again until the end of today."""
        with self._lock:
            data = self._read()
            data["dismissed"][_clean(tag).casefold()] = self._today().isoformat()
            self._write(data)

    def dismissed_today(self, tag: str) -> bool:
        with self._lock:
            when = self._read()["dismissed"].get(_clean(tag).casefold())
        return when == self._today().isoformat()


# The owner's message the current turn answers (tags spec §10 call 1). It lives on the
# turn, not on AgentService, so two overlapping turns never read each other's words, and a
# tool run in a worker thread sees it through the copied context.
_message: ContextVar[str | None] = ContextVar("tag_owner_message", default=None)


@contextmanager
def owner_message(text: str | None) -> Iterator[None]:
    """Within this block, `text` is the owner's message tags are judged against."""
    token = _message.set(text)
    try:
        yield
    finally:
        _message.reset(token)


def current_message() -> str | None:
    return _message.get()


# Whether the tool running now is one the model called that creates an item (ruling R11):
# set by `AgentService._execute_tool` around each call, so a fast-lane or location-writer
# call nested inside one (`run_tool`) is off again.
_owner_hashtags_on: ContextVar[bool] = ContextVar("tag_owner_hashtags_on", default=False)


@contextmanager
def adding_owner_hashtags(on: bool) -> Iterator[None]:
    """Within this block, `owner_hashtags` is the message's hashtags when `on`, else none."""
    token = _owner_hashtags_on.set(bool(on))
    try:
        yield
    finally:
        _owner_hashtags_on.reset(token)


def _message_hashtags(message: str | None, tag_list) -> list[str]:
    """The hashtags in `message`, as typed, less the system tags (they say what a file is)."""
    from .fast_lane.contract import typed_hashtags
    from .tags import SYSTEM_TAGS
    out = []
    for tag in typed_hashtags(message):
        listed = tag_list.normalize(tag) if tag_list is not None else None
        if tag in SYSTEM_TAGS or listed in SYSTEM_TAGS:
            continue
        out.append(tag)
    return out


def owner_hashtags(tag_list) -> list[str]:
    """The owner's message hashtags, for the item a model-called create tool writes (ruling
    R11: the owner's tag is written on the item, which must not depend on the model).
    Outside such a call, none. They then go through `sort_tags` like any tag."""
    if not _owner_hashtags_on.get():
        return []
    return _message_hashtags(current_message(), tag_list)


NEW_LINE = "new — the owner will get a one-tap question"
PROMPT_RULE = (
    "These go onto whatever you create this turn automatically; never ask about tags in your "
    "reply — the buttons do that; if you create nothing, say nothing about them."
)


def hashtags_prompt(message: str | None, tag_list) -> list[str]:
    """The turn's "Hashtags in this message" lines (ruling R11), or none when it has none:
    each hashtag as it resolves on the list, then the rule."""
    hashtags = _message_hashtags(message, tag_list)
    if not hashtags:
        return []
    active = tag_list is not None and tag_list.active()
    lines = ["## Hashtags in this message"]
    for tag in hashtags:
        if not active:
            lines.append(f"- #{tag}")
            continue
        key = tag_list.normalize(tag)
        if key is None:
            closest = tag_list.closest(tag, 1)
            hint = f"; did you mean #{closest[0]}?" if closest else ""
            lines.append(f"- #{tag} ({NEW_LINE}{hint})")
        elif key.casefold() == tag.casefold():
            lines.append(f"- #{key} (on your list)")
        else:
            lines.append(f"- #{key} (your tag, written as {tag})")
    lines.append(PROMPT_RULE)
    return lines


@dataclass
class _Turn:
    store: TagQuestionStore | None
    questions: list[dict] = field(default_factory=list)
    by_tag: dict[str, dict] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


_turn: ContextVar[_Turn | None] = ContextVar("tag_questions", default=None)


@contextmanager
def collecting(store: TagQuestionStore | None = None) -> Iterator[list[dict]]:
    """The questions this turn raised. With a store they persist, and today's dismissals hold.

    Inside a turn already open, this is that turn: a /message request opens one around its
    fast lane and its agent alike, so a tag both write is one question with both items'
    refs, and a tap on it acts on every one. The inner block yields the shared list."""
    outer = _turn.get()
    if outer is not None:
        yield outer.questions
        return
    turn = _Turn(store)
    token = _turn.set(turn)
    try:
        yield turn.questions
    finally:
        _turn.reset(token)


def sort_tags(tags: Iterable[str] | str | None, *, tag_list, message: str | None,
              keep: Iterable[str] = ()) -> tuple[list[str], list[Ask]]:
    """The tags to write (normalised, de-duplicated) and the questions to ask about the rest.

    `keep` is the tags already on the item: an update that sends its full list back must not
    drop, or ask again about, an unlisted tag the owner left there."""
    if isinstance(tags, str):
        tags = [tags]
    kept = {_clean(t).casefold(): _clean(t) for t in keep or () if _clean(t)}
    active = tag_list is not None and tag_list.active()
    write: list[str] = []
    asks: list[Ask] = []
    seen: set[str] = set()
    asked: set[str] = set()
    for raw in tags or ():
        tag = _clean(raw)
        if not tag:
            continue
        if not active:
            if tag.casefold() not in seen:
                seen.add(tag.casefold())
                write.append(tag)
            continue
        key = tag_list.normalize(tag)
        if key is not None:
            if key.casefold() not in seen:
                seen.add(key.casefold())
                write.append(key)
            continue
        if tag.casefold() in kept:
            if tag.casefold() not in seen:
                seen.add(tag.casefold())
                write.append(kept[tag.casefold()])   # as the item has it, not as sent
            continue
        owners = tag_list.owner_typed(tag, message)
        if owners and tag.casefold() not in seen:
            seen.add(tag.casefold())
            write.append(tag)
        if tag.casefold() not in asked:
            asked.add(tag.casefold())
            asks.append(("new" if owners else "propose", tag))
    return write, asks


def ask(asks: Iterable[Ask], *, tag_list, item_ref: dict) -> list[Ask]:
    """Record each question against `item_ref` in the open turn. Outside a turn, nothing.

    Returns the asks still standing: all of them, less any tag the owner dismissed today,
    which is neither asked nor, for a proposal, written (`tag_report`)."""
    asks = list(asks)
    turn = _turn.get()
    if turn is None:
        return asks
    standing: list[Ask] = []
    for kind, tag in asks:
        key = tag.casefold()
        try:
            if turn.store is not None and turn.store.dismissed_today(tag):
                continue
            standing.append((kind, tag))
            with turn.lock:
                record = turn.by_tag.get(key)
                if record is None:
                    closest = tag_list.closest(tag, 1) if tag_list is not None else []
                    record = {
                        "id": uuid.uuid4().hex[:8], "kind": kind, "tag": tag,
                        "closest": closest[0] if closest else None, "refs": [],
                    }
                    turn.by_tag[key] = record
                    turn.questions.append(record)
                if item_ref in record["refs"]:
                    continue
                record["refs"].append(dict(item_ref))
                if turn.store is not None:   # under the turn's lock, so saves keep their order
                    turn.store.save(json.loads(json.dumps(record)))
        except Exception:
            # A question is never worth failing the write it is about.
            logger.warning("Could not record a question about tag %r", tag, exc_info=True)
    return standing


def tag_report(written: Iterable[str], asks: Iterable[Ask]) -> dict:
    """What a tagging tool's result says about tags (final review I1): `tags_written`, what
    the item now has, and `tags_proposed`, Mazkir's tags that were not written and that the
    owner is asked about. `asks` is what `ask` returned, so a dismissed tag is in neither."""
    return {
        "tags_written": list(written),
        "tags_proposed": [tag for kind, tag in asks if kind == "propose"],
    }


def apply_tags(tags: Iterable[str] | str | None, *, tag_list, message: str | None, item_ref: dict) -> list[str]:
    """The tags to write on `item_ref`; questions about the unknown ones go to the open turn."""
    write, asks = sort_tags(tags, tag_list=tag_list, message=message)
    ask(asks, tag_list=tag_list, item_ref=item_ref)
    return write


def listed_only(tags: Iterable[str], tag_list) -> list[str]:
    """For a path with no owner's message (a goal's category, a route): only listed tags are
    kept, nothing is asked. No list means tags pass through as given."""
    write, _asks = sort_tags(tags, tag_list=tag_list, message=None)
    return write
