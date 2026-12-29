"""`find_by_tag`: what carries the owner's tag, across the vault (tags spec §7).

Sources, each a group in the answer:

- notes: any vault note whose frontmatter `tags` or inline `#tag` (outside checkbox lines)
  carries it, MOC boards included; daily notes and cards are read in their own groups;
- cards: the card index, by its `tags`;
- blocks: ledger blocks by their tags as read (own plus the linked card's);
- todos: checkbox lines carrying the tag inline, in daily notes and in any other note.

A parent includes its children (`explore` finds `explore/watch`): a found tag matches when its
canonical form is the query or starts with `<query>/`. Inline tags are read with the fast
lane's hashtag rule (`typed_hashtags`, as typed), never `extract_hashtags`, whose derived prefix
("#dev-session" also yields "dev") is for routing and would find the wrong things here.
Fenced and inline code, URLs, wikilinks and HTML entities are not read for tags, and
the system folders in `SKIPPED_DIRS` (conversation logs, templates, skills, scripts, media) are never scanned.

Pure reads. With no tag list the tag is taken as given. With one, a name that is the last part
of nested listed tags points at them (ruling R11): a listed `watch` answers with
`see_also: ["explore/watch"]`, and an unlisted `read` searches `explore/read` instead
(`searched`). Any other unknown tag searches for nothing and answers with the closest listed tags.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
from pathlib import Path
from typing import Any

import frontmatter

from src.services.daily_tasks import is_todo_line, parse_all_todos
from src.services.events_service import tags_as_read
from src.services.fast_lane.contract import typed_hashtags
from src.services.tool_response import ErrorCode, err, ok

logger = logging.getLogger(__name__)

KINDS = ("notes", "cards", "blocks", "todos")
CAP = 20

# Folders under the vault that are never searched: conversation logs, and the system's own
# templates, skill docs, scripts and media, whose placeholder tags and checkboxes are not the
# owner's. Everything else under 00-system (mocs/, preferences/) stays searchable.
SKIPPED_DIRS = (
    "00-system/conversations", "00-system/templates", "00-system/skills",
    "00-system/claude-skills", "00-system/scripts", "00-system/media",
)
DAILY_DIR = "10-daily"
_DONE_STATUSES = frozenset({"done", "completed", "archived", "retired", "cancelled", "canceled"})
_DATE_STEM = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_FENCE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.S | re.M)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_NOT_TAGS = re.compile(r"https?://\S+|\[\[.*?\]\]|\]\([^)\n]*\)|&#\w+;")


def _fold(tag: Any) -> str:
    return str(tag or "").strip().lstrip("#").strip().casefold()


def _scrub_code(text: str) -> str:
    """The text with fenced code blocks blanked, keeping line structure."""
    return _FENCE.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def inline_tags(text: str) -> tuple[str, ...]:
    """Hashtags in prose, as typed: code, URLs and wikilink anchors do not count."""
    text = _NOT_TAGS.sub(" ", _INLINE_CODE.sub(" ", _FENCE.sub(" ", text or "")))
    return typed_hashtags(text)


def _frontmatter_tags(meta: dict) -> list[str]:
    raw = meta.get("tags")
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = re.split(r"[,\s]+", raw)
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(t) for t in raw if t is not None and str(t).strip()]


class _Matcher:
    """Whether a tag is one of the searched ones or one of their children."""

    def __init__(self, queries: str | list[str], tag_list: Any):
        self._list = tag_list if tag_list is not None and tag_list.active() else None
        self.queries = [queries] if isinstance(queries, str) else list(queries)
        self._cache: dict[str, bool] = {}

    def _key(self, tag: str) -> str:
        if self._list is not None:
            key = self._list.normalize(tag)
            if key:
                return key.casefold()
        return _fold(tag)

    def hit(self, tag: str) -> bool:
        folded = _fold(tag)
        if folded not in self._cache:
            key = self._key(tag)
            self._cache[folded] = any(key == q or key.startswith(q + "/") for q in self.queries)
        return self._cache[folded]

    def any(self, tags) -> bool:
        return any(self.hit(t) for t in tags)


def _item_cap(items: list[dict]) -> tuple[list[dict], int]:
    return items[:CAP], max(0, len(items) - CAP)


def _is_done_status(meta: dict) -> bool:
    return str(meta.get("status") or "").strip().casefold() in _DONE_STATUSES


def _vault_notes(vault_path: Path, skip: set[str]):
    """Every note's path and relative path, in a stable order, pruning hidden and skipped folders."""
    for folder, dirs, files in os.walk(vault_path):
        rel_dir = Path(folder).relative_to(vault_path).as_posix()
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".") and (d if rel_dir == "." else f"{rel_dir}/{d}") not in SKIPPED_DIRS
        )
        for name in sorted(files):
            if not name.endswith(".md") or name.startswith("."):
                continue
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            if rel not in skip:
                yield Path(folder) / name, rel


def _scan_notes(vault_path: Path, match: _Matcher, open_only: bool, skip: set[str],
                want_notes: bool, want_todos: bool) -> tuple[list[dict], list[dict]]:
    notes: list[dict] = []
    todos: list[dict] = []
    daily_todos: list[dict] = []
    for path, rel in _vault_notes(vault_path, skip):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            logger.warning("tag search could not read %s", rel, exc_info=True)
            continue
        if "#" not in text and "tags" not in text:
            continue
        try:
            post = frontmatter.loads(text)
            meta, body = dict(post.metadata), post.content
        except Exception:
            # Hand-edited or template frontmatter that is not YAML: read it as prose, tags from
            # the body still count.
            logger.debug("tag search read %s without frontmatter", rel, exc_info=True)
            meta, body = {}, text
        parent, stem = rel.rsplit("/", 1)[0] if "/" in rel else "", path.stem
        daily = parent == DAILY_DIR and bool(_DATE_STEM.match(stem))

        todo_texts: list[tuple[str, bool]] = []
        if want_todos:
            for todo in parse_all_todos(_scrub_code(body)):
                if match.any(inline_tags(todo.text)):
                    todo_texts.append((todo.text, todo.state == "checked"))
        for text_, done in todo_texts:
            if open_only and done:
                continue
            item: dict[str, Any] = {"text": text_, "date": stem if daily else None, "done": done}
            if not daily:
                item["path"] = rel
            (daily_todos if daily else todos).append(item)

        if want_notes and not daily:
            if open_only and _is_done_status(meta):
                continue
            prose = "\n".join(ln for ln in body.splitlines() if not is_todo_line(ln))
            if match.any(_frontmatter_tags(meta)) or match.any(inline_tags(prose)):
                notes.append({"name": str(meta.get("name") or stem), "path": rel})
    daily_todos.sort(key=lambda t: t["date"], reverse=True)
    return notes, daily_todos + todos


def _scan_cards(cards: Any, match: _Matcher, open_only: bool) -> list[dict]:
    if cards is None:
        return []
    found = []
    for card in cards.all(include_retired=not open_only):
        if open_only and card.status in ("done", "retired"):
            continue
        if match.any(card.tags):
            found.append({"name": card.name, "path": card.path})
    return found


def _ended_before(block: dict, today: dt.date) -> bool:
    for key in ("end_time", "start_time"):
        value = block.get(key)
        if value:
            try:
                return dt.datetime.fromisoformat(str(value)).date() < today
            except ValueError:
                return False
    return False


def _scan_blocks(events: Any, cards: Any, match: _Matcher, open_only: bool, today: dt.date) -> list[dict]:
    if events is None:
        return []
    found: list[dict] = []
    for path in sorted(Path(events.events_path).glob("*.json")):
        date = path.stem
        if not _DATE_STEM.match(date):
            continue
        for block in events.get_events(date):
            if not isinstance(block, dict) or block.get("state") == "dismissed":
                continue
            if open_only and _ended_before(block, today):
                continue
            if match.any(tags_as_read(block, cards)):
                found.append({"name": block.get("name") or "", "date": date, "event_id": block.get("id")})
    found.sort(key=lambda b: b["date"], reverse=not open_only)
    return found


def find_by_tag(
    params: dict, *, tag_list: Any, vault: Any, events: Any, cards: Any, today: dt.date,
) -> dict:
    raw = str(params.get("tag") or "")
    query = _fold(raw)
    if not query:
        return err(ErrorCode.SCHEMA_INVALID, "Give a tag to search for.")
    kinds = params.get("kinds")
    if kinds is None:
        kinds = list(KINDS)
    elif not isinstance(kinds, list) or not kinds or any(k not in KINDS for k in kinds):
        return err(ErrorCode.SCHEMA_INVALID, f"kinds must be some of: {', '.join(KINDS)}.")
    open_only = params.get("open_only")
    open_only = True if open_only is None else bool(open_only)

    # A name can mean a nested tag: "watch" for explore/watch, the watch list (ruling R11).
    see_also: list[str] = []
    searched: list[str] | None = None
    if tag_list is not None and tag_list.active():
        canonical = tag_list.normalize(raw)
        if canonical is None:
            ending = tag_list.ending_in(raw)
            if not ending:
                near = tag_list.closest(raw, 3)
                hint = f" Did you mean: {', '.join(near)}?" if near else ""
                return err(ErrorCode.PATH_NOT_FOUND, f"No tag {raw!r} in the list.{hint}",
                           {"closest": near})
            # Not listed itself: search the listed tags it ends, and say so.
            see_also, searched = list(ending), list(ending)
            queries, shown = [t.casefold() for t in ending], raw.strip().lstrip("#").strip()
        else:
            see_also = [t for t in tag_list.ending_in(canonical.rsplit("/", 1)[-1])
                        if t.casefold().endswith("/" + canonical.casefold())]
            queries, shown = [canonical.casefold()], canonical
    else:
        queries, shown = [query], raw.strip().lstrip("#").strip()
    match = _Matcher(queries, tag_list)

    groups: dict[str, list[dict]] = {k: [] for k in KINDS}
    more: dict[str, int] = {}
    if "cards" in kinds:
        groups["cards"] = _scan_cards(cards, match, open_only)
    if "blocks" in kinds:
        groups["blocks"] = _scan_blocks(events, cards, match, open_only, today)
    if "notes" in kinds or "todos" in kinds:
        skip = {c.path for c in cards.all(include_retired=True)} if cards is not None else set()
        notes, todos = _scan_notes(
            Path(vault.vault_path), match, open_only, skip, "notes" in kinds, "todos" in kinds)
        groups["notes"], groups["todos"] = notes, todos
    for kind in KINDS:
        groups[kind], extra = _item_cap(groups[kind])
        if extra:
            more[kind] = extra
    data: dict[str, Any] = {"tag": shown, "groups": groups, "more": more}
    if searched is not None:
        data["searched"] = searched
    if see_also:
        data["see_also"] = see_also
    return ok(data)
