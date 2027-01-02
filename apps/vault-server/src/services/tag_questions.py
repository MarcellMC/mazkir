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


@dataclass
class _Turn:
    store: TagQuestionStore | None
    questions: list[dict] = field(default_factory=list)
    by_tag: dict[str, dict] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Tags on some item this turn, by their listed (else cleaned) folded form: what the
    # model passed and what code added, on creates and updates, the fast lane's included.
    placed: set[str] = field(default_factory=set)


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


# -- the owner's hashtags (ruling R12) ----------------------------------------
#
# The model places each of the owner's message hashtags on the item it belongs to, on
# creates and updates. Code adds to a created item only the hashtags not yet placed on any
# item this turn, so the owner's tag is never lost (spec §5.1) and a second item does not
# take a tag that was about the first. A tag dismissed today is not added, and system tags
# never are (they say what a file is).


@dataclass
class _Call:
    adds: bool                                   # a model-called create tool: may add hashtags
    claimed: list[str] = field(default_factory=list)


_call: ContextVar[_Call | None] = ContextVar("tag_tool_call", default=None)


@contextmanager
def tool_call(adds_owner_hashtags: bool) -> Iterator[_Call]:
    """One tool call. `AgentService._execute_tool` opens it around every call, so a
    `run_tool` nested in a model's call (fast lane, location writer) adds nothing, and a
    call that fails gives back what it placed (`unplace`)."""
    call = _Call(bool(adds_owner_hashtags))
    token = _call.set(call)
    try:
        yield call
    finally:
        _call.reset(token)


def _placed_key(tag, tag_list) -> str:
    clean = _clean(tag)
    listed = tag_list.normalize(clean) if clean and tag_list is not None and tag_list.active() else None
    return (listed or clean).casefold()


def place(tags: Iterable[str] | str | None, tag_list) -> None:
    """Record that `tags` are on an item this turn. Outside a turn, nothing."""
    turn = _turn.get()
    if turn is None or not tags:
        return
    if isinstance(tags, str):
        tags = [tags]
    call = _call.get()
    with turn.lock:
        for tag in tags:
            key = _placed_key(tag, tag_list)
            if key and key not in turn.placed:
                turn.placed.add(key)
                if call is not None:
                    call.claimed.append(key)


def release(keys: Iterable[str]) -> None:
    """Placed keys given back: free for the next item this turn."""
    keys = list(keys or ())
    turn = _turn.get()
    if turn is None or not keys:
        return
    with turn.lock:
        for key in keys:
            turn.placed.discard(key)


def unplace(call: _Call) -> None:
    """A call that failed wrote nothing: what it placed is free for the next item."""
    release(call.claimed)
    call.claimed.clear()


# The tool arguments that carry tags: `tags`, a card's `fields.tags`, and the category a
# task or habit card keeps as its first tag (spec §10 call 3).
_CATEGORY_CARRIERS = frozenset({"create_task", "create_habit"})


def carried_tags(name: str, params: dict) -> list[str]:
    """The tags a tool call carries, as the model sent them."""
    if not isinstance(params, dict):
        return []
    out: list[str] = []
    sources = [params.get("tags")]
    fields = params.get("fields")
    if isinstance(fields, dict):
        sources.append(fields.get("tags"))
    if name in _CATEGORY_CARRIERS:
        sources.append(params.get("category"))
    for value in sources:
        if isinstance(value, str):
            value = [value]
        if isinstance(value, (list, tuple)):
            out.extend(str(t) for t in value if t is not None and str(t).strip())
    return out


def claim_batch(calls: Iterable[tuple[str, dict]], tag_list) -> list[list[str]]:
    """Before a batch of calls runs, place the tags every call in it carries (ruling R13), so
    the order the calls run in, or their running at once, never decides which item gets an
    owner's hashtag the model put on one of them. Returns each call's share, the keys it
    newly placed, for `release` if that call fails. Outside a turn, nothing."""
    calls = list(calls)
    turn = _turn.get()
    if turn is None:
        return [[] for _ in calls]
    shares: list[list[str]] = []
    with turn.lock:
        for name, params in calls:
            share: list[str] = []
            for tag in carried_tags(name, params):
                key = _placed_key(tag, tag_list)
                if key and key not in turn.placed:
                    turn.placed.add(key)
                    share.append(key)
            shares.append(share)
    return shares


def _message_hashtags(message: str | None, tag_list) -> list[str]:
    """The hashtags in `message`, as typed, less the system tags."""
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
    """The owner's message hashtags not yet on any item this turn, for the item a
    model-called create tool is writing; each is placed (claimed) as it is handed out, so
    the next item does not get it too. Outside such a call, none. They then go through
    `sort_tags` like any tag."""
    call = _call.get()
    if call is None or not call.adds:
        return []
    hashtags = _message_hashtags(current_message(), tag_list)
    turn = _turn.get()
    if turn is None:
        return hashtags   # no turn, no placement to track
    out: list[str] = []
    with turn.lock:
        for tag in hashtags:
            key = _placed_key(tag, tag_list)
            if not key or key in turn.placed:
                continue
            if turn.store is not None and turn.store.dismissed_today(tag):
                continue
            turn.placed.add(key)
            call.claimed.append(key)
            out.append(tag)
    return out


def message_hashtags(tag_list) -> list[str]:
    """All the hashtags of the owner's message, placed on an item or not."""
    return _message_hashtags(current_message(), tag_list)


NEW_LINE = "new — if you put it on something you create, the owner gets a one-tap question"
DISMISSED_LINE = "dismissed today — leave it off"
PROMPT_RULE = (
    "Put each hashtag on the item it belongs to, on creates and updates; one you leave off "
    "everything is added to what you create. Never ask about tags in your reply — the "
    "buttons do that. If you create nothing, don't mention the tags. Never say a tag was "
    "saved unless tags_written lists it, and name it as tags_written does."
)


def hashtags_prompt(message: str | None, tag_list, store: TagQuestionStore | None = None) -> list[str]:
    """The turn's "Hashtags in this message" lines (ruling R12), or none when it has none:
    each hashtag as it resolves on the list, then the rule. `store` (else the open turn's)
    says which were dismissed today."""
    hashtags = _message_hashtags(message, tag_list)
    if not hashtags:
        return []
    turn = _turn.get()
    if store is None and turn is not None:
        store = turn.store
    active = tag_list is not None and tag_list.active()
    lines = ["## Hashtags in this message"]
    for tag in hashtags:
        if store is not None and store.dismissed_today(tag):
            lines.append(f"- #{tag} ({DISMISSED_LINE})")
            continue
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
