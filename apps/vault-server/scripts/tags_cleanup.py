"""Bring the vault and the ledger in line with the installed tag list (tags spec §6, §8).

    python scripts/tags_cleanup.py                                   # report, write nothing
    python scripts/tags_cleanup.py --map-activity activity-map.yaml  # report with the activity mapping
    python scripts/tags_cleanup.py --write --map-activity activity-map.yaml

It needs an installed list (00-system/tags.yaml; see tags_seed.py) and exits 2 without one.

The dry run reports four things:
  1. variant tags it would rewrite to their canonical form, per file: in frontmatter `tags`
     (block list, flow list or a plain string, each item kept in its own quote style, trailing
     `# comments` kept; a duplicate the rewrite makes is dropped, and a file whose duplicate line
     carries a comment is left alone and reported) and inline `#tags` in prose. It never touches
     code, comments (`<!-- -->`, `%% %%`), URLs, wikilinks, link targets, HTML tags or heading
     lines. A code fence counts at any indentation, after a list marker or inside a `>` callout,
     with 3+ backticks or tildes, closed only by the same character at least as long; an unclosed
     fence runs to the end of the note, and its lines are listed as left alone, as are lines
     indented in a list after a blank line (they may be code). Only the tags lines of the
     frontmatter change: every other field and the body stay byte for byte (it checks the
     frontmatter reads back with only `tags` changed, and leaves it alone otherwise). A case-only
     difference is not a variant and is left as written. `updated` is not restamped. A rewrite
     on a daily-note checkbox is flagged: if it is timed, its /day block gets a new id;
  2. unknown tags (in no entry of the list), with the number of notes using each;
  3. every distinct block `activity` value in the ledger (a legacy `activity_category` counts as
     one) with the tags the mapping file gives it. The mapping is YAML the owner writes:
         walk: [dog]          # these tags are added to the block's own tags
         snack: null          # drop the value, add no tags (an empty list means the same)
     Keys match in any case; quote a key YAML would read as a boolean (`"on"`). Every tag must be
     in the list. A value with no entry blocks --write, and so does a bad entry;
  4. the Explore board (a note with `kanban-plugin` whose tags carry explore and moc): each
     checkbox line under Watch, Read, Listen or Play and the tag it gets appended
     (#explore/watch, …, before a trailing `^block-id`), unless the line already carries it.
     Other columns are left alone. The
     four tags must be in the list, or --write is refused.

--write, after the owner has read the dry run:
  * copies every file it will change to <data>/backups/tags-<YYYYMMDD-HHMMSS-us>/ first
    (vault/<path> and events/<date>.json), never over an earlier backup, and syncs it to disk;
  * writes each file atomically, and only if its bytes are still those this run read: a file
    changed meanwhile (say, in Obsidian) is skipped and reported, and the run exits 1;
  * on blocks, removes `activity` (and `activity_category`) and adds the mapped tags; an empty
    or null value is removed with no mapping needed;
  * re-running it finds nothing to do and writes nothing (no backup either).
Stop the live server while it runs: the server writes the event day files too.
Exit status: 0 done (or a dry run), 1 refused or a file skipped, 2 no tag list or a bad argument.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # apps/vault-server

from src.config import settings  # noqa: E402
from src.services.daily_tasks import is_todo_line  # noqa: E402
from src.services.tag_search import (  # noqa: E402
    _NOT_TAGS, _frontmatter_tags, _vault_notes, inline_tags,
)
from src.services.tags import TAGS_FILE, TagList  # noqa: E402
from src.services.vault_service import _replace_atomically  # noqa: E402

BOARD_COLUMNS = {
    "watch": "explore/watch",
    "read": "explore/read",
    "listen": "explore/listen",
    "play": "explore/play",
}
ACTIVITY_KEYS = ("activity", "activity_category")

_DATE_STEM = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HTML = re.compile(r"<[A-Za-z/][^>\n]*>")
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}(?:[ \t][^\n]*)?$", re.M)
# A hashtag in prose: at a line start, or after a space or opening punctuation (not `a#b`, `&#1;`).
_INLINE = re.compile(r"(?<![^\s(\[{,;:'\"*])#(\w[\w/-]*)")
_SAFE_TAG = re.compile(r"\w(?:[\w/-]*\w)?")
_TAGS_KEY = re.compile(r"^tags[ \t]*:(?P<rest>[^\r\n]*)(?P<eol>\r?\n?)$")
_ITEM = re.compile(r"^(?P<lead>[ \t]*-[ \t]+)(?P<body>[^\r\n]*)(?P<eol>\r?\n?)$")
_COMMENT_LINE = re.compile(r"^[ \t]*#[^\r\n]*\r?\n?$")
# What may stand before a fence on its line: indentation, `>` callout marks, list markers.
_CONTAINER = re.compile(r"(?:[ \t>]+|[-*+][ \t]+|\d+[.)][ \t]+)*")
_FENCE_OPEN = re.compile(r"(`{3,}|~{3,})")
_FENCE_CLOSE = re.compile(r"(`{3,}|~{3,})[ \t]*")
_LIST_ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])(?:[ \t]|$)")
_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)[^\n]*?(?<!`)\1(?!`)")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_OBSIDIAN_COMMENT = re.compile(r"%%.*?%%", re.S)
_BLOCK_ID = re.compile(r"[ \t]+\^[A-Za-z0-9-]+$")
_COLUMN = re.compile(r"^##[ \t]+(.+?)[ \t]*$")


def _fold(tag) -> str:
    return str(tag or "").strip().lstrip("#").strip().casefold()


def _scalar(value: str) -> str:
    """`value` as a YAML scalar, quoted only when it must be."""
    return yaml.safe_dump([value], allow_unicode=True, default_flow_style=True, width=1 << 30).strip()[1:-1]


# -- the plan ---------------------------------------------------------------


@dataclass
class Change:
    kind: str            # "vault" or "events"
    rel: str             # the vault-relative path, or the day file's name
    path: Path
    raw: bytes           # the bytes this run read
    new_text: str
    lines: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.rel if self.kind == "vault" else f"events/{self.rel}"


@dataclass
class Activity:
    shown: str
    blocks: int = 0


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    unknown: dict[str, set[str]] = field(default_factory=dict)          # tag -> notes
    activity: dict[str, Activity] = field(default_factory=dict)         # folded value -> uses
    empty_activity: int = 0
    mapping: dict[str, list[str]] | None = None
    mapping_problems: list[str] = field(default_factory=list)
    board: list[str] = field(default_factory=list)                      # report lines
    board_missing: set[str] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)
    left_alone: list[str] = field(default_factory=list)                 # variants on maybe-code lines

    @property
    def unmapped(self) -> list[str]:
        if self.mapping is None:
            return sorted(self.activity)
        return sorted(v for v in self.activity if v not in self.mapping)

    def blockers(self) -> list[str]:
        out = list(self.mapping_problems)
        if self.activity and self.mapping is None:
            out.append("blocks carry `activity` values and no --map-activity file was given")
        elif self.unmapped:
            out.append("activity values with no entry in the mapping: "
                       + ", ".join(self.activity[v].shown for v in self.unmapped))
        if self.board_missing:
            out.append("the Explore board's tags are not in the list: " + ", ".join(sorted(self.board_missing)))
        return out


# -- frontmatter --------------------------------------------------------------


def split_frontmatter(text: str) -> tuple[str, str, str] | None:
    """(head through the opening `---` line, the YAML, the closing `---` line onwards), or None."""
    bom = "﻿" if text.startswith("﻿") else ""
    lines = text[len(bom):].split("\n")
    if not lines or lines[0].rstrip("\r").strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r").strip() == "---":
            head = bom + lines[0] + "\n"
            fm = "".join(line + "\n" for line in lines[1:i])
            return head, fm, "\n".join(lines[i:])
    return None


def _mapped(tags: list[str], tag_list: TagList) -> tuple[list[str], list[tuple[str, str]]]:
    """Each tag as its canonical form when it is a variant (keeping a leading `#`), duplicates
    the rewrite made dropped; with the rewrites. No rewrite leaves the list exactly as it was."""
    out: list[str] = []
    rewrites: list[tuple[str, str]] = []
    for tag in tags:
        canon = tag_list.normalize(tag)
        if canon is not None and _fold(canon) != _fold(tag):
            new = ("#" if tag.strip().startswith("#") else "") + canon
            rewrites.append((tag, new))
            out.append(new)
        else:
            out.append(tag)
    if not rewrites:
        return list(tags), []
    seen: set[str] = set()
    deduped = []
    for tag in out:
        if _fold(tag) not in seen:
            seen.add(_fold(tag))
            deduped.append(tag)
    return deduped, rewrites


def _split_comment(text: str) -> tuple[str, str] | None:
    """`text` as (value, comment): the comment starts at the space before an unquoted `#` and
    runs to the end. None when a quote does not close, so the line cannot be read safely."""
    quote: str | None = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote == "'":
            if c == "'":
                if text[i + 1:i + 2] == "'":
                    i += 2
                    continue
                quote = None
        elif quote == '"':
            if c == "\\":
                i += 2
                continue
            if c == '"':
                quote = None
        elif c in "'\"" and (i == 0 or text[i - 1] in " \t[{,"):
            quote = c
        elif c == "#" and (i == 0 or text[i - 1] in " \t"):
            end = len(text[:i].rstrip(" \t"))
            return text[:end], text[end:]
        i += 1
    if quote is not None:
        return None
    return text, ""


def _block_scalar(value: str) -> str:
    """`value` as a block-context YAML scalar (a plain `idea, dog` stays plain)."""
    out = yaml.safe_dump(value, allow_unicode=True, width=1 << 30)
    if out.endswith("\n...\n"):
        out = out[:-5]
    return out.rstrip("\n")


def _render_like(original: str, value: str, flow: bool) -> str:
    """`value` written in the quote style `original` used."""
    text = original.strip()
    if text.startswith('"'):
        return json.dumps(value, ensure_ascii=False)
    if text.startswith("'"):
        return "'" + value.replace("'", "''") + "'"
    return _scalar(value) if flow else _block_scalar(value)


def _flow_items(content: str) -> list[str] | None:
    """The raw items of a flow list's inside, split on commas outside quotes; None for nested
    collections or an unclosed quote."""
    items: list[str] = []
    quote: str | None = None
    start = 0
    i = 0
    while i < len(content):
        c = content[i]
        if quote == "'":
            if c == "'":
                if content[i + 1:i + 2] == "'":
                    i += 2
                    continue
                quote = None
        elif quote == '"':
            if c == "\\":
                i += 2
                continue
            if c == '"':
                quote = None
        elif c in "'\"":
            quote = c
        elif c in "[]{}":
            return None
        elif c == ",":
            items.append(content[start:i])
            start = i + 1
        i += 1
    if quote is not None:
        return None
    items.append(content[start:])
    return items


def _one(text: str, tag_list: TagList) -> tuple[str, str] | None:
    """(old, new) for one scalar's text, new == old when it is no variant; None if unreadable."""
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if parsed is None or isinstance(parsed, (list, dict)):
        return None
    old = str(parsed)
    return old, _mapped([old], tag_list)[0][0]


class _LeaveAlone(Exception):
    pass


def _rewrite_flow(value: str, tag_list: TagList) -> str:
    """A flow list rewritten item by item, each in its own quote style."""
    inner = value.strip()
    items = _flow_items(inner[1:-1]) if inner.startswith("[") and inner.endswith("]") else None
    if items is None:
        raise _LeaveAlone("frontmatter `tags` flow list is not a simple list: left alone")
    out: list[str] = []
    seen: set[str] = set()
    first_lead = items[0][: len(items[0]) - len(items[0].lstrip())]
    for raw in items:
        text = raw.strip()
        if not text:                                  # `[]` or a trailing comma
            out.append(raw)
            continue
        pair = _one(text, tag_list)
        if pair is None:
            out.append(raw)
            continue
        old, new = pair
        if _fold(new) in seen:
            continue                                  # a duplicate the rewrite made
        seen.add(_fold(new))
        if new != old:
            lead = raw[: len(raw) - len(raw.lstrip())]
            trail = raw[len(raw.rstrip()):]
            raw = lead + _render_like(text, new, flow=True) + trail
        out.append(raw)
    if out:
        out[0] = first_lead + out[0].lstrip()
    return "[" + ",".join(out) + "]"


def rewrite_frontmatter(fm: str, tag_list: TagList) -> tuple[str, list[tuple[str, str]], str | None]:
    """The frontmatter with variant tags rewritten in their own style, comments and quote styles
    kept; (new, rewrites, problem). Anything it cannot rewrite exactly is left alone, reported."""
    try:
        meta = yaml.safe_load(fm)
    except yaml.YAMLError:
        return fm, [], None
    if not isinstance(meta, dict) or "tags" not in meta:
        return fm, [], None
    expected, rewrites = _mapped(_frontmatter_tags(meta), tag_list)
    if not rewrites:
        return fm, [], None

    lines = fm.splitlines(keepends=True)
    k = next((i for i, line in enumerate(lines) if _TAGS_KEY.match(line)), None)
    if k is None:
        return fm, [], "frontmatter `tags` is not a plain top-level key: left alone"
    m = _TAGS_KEY.match(lines[k])
    rest, eol = m["rest"], m["eol"]
    gap = rest[: len(rest) - len(rest.lstrip())]
    split = _split_comment(rest.lstrip())
    if split is None:
        return fm, [], "frontmatter `tags` line could not be read: left alone"
    value, comment = split
    new_lines = lines[:k]
    try:
        if not value.strip():                                      # a block list
            new_lines.append(lines[k])
            seen: set[str] = set()
            j = k + 1
            while j < len(lines):
                if _COMMENT_LINE.match(lines[j]):
                    new_lines.append(lines[j])
                    j += 1
                    continue
                item = _ITEM.match(lines[j])
                if not item:
                    break
                parts = _split_comment(item["body"])
                if parts is None:
                    raise _LeaveAlone("a frontmatter tag line could not be read: left alone")
                text, item_comment = parts
                pair = _one(text, tag_list)
                if pair is None:
                    new_lines.append(lines[j])
                    j += 1
                    continue
                old, new = pair
                if _fold(new) in seen:
                    if item_comment.strip():
                        raise _LeaveAlone("a duplicate tag line to drop carries a comment: left alone")
                    j += 1                                         # a duplicate the rewrite made
                    continue
                seen.add(_fold(new))
                new_lines.append(lines[j] if new == old else
                                 item["lead"] + _render_like(text, new, flow=False) + item_comment + item["eol"])
                j += 1
            new_lines.extend(lines[j:])
        else:
            try:
                parsed = yaml.safe_load(value)
            except yaml.YAMLError:
                raise _LeaveAlone("frontmatter `tags` could not be read on its line: left alone")
            if isinstance(parsed, list):
                rendered = _rewrite_flow(value, tag_list)
            elif isinstance(parsed, str):
                rendered = _render_like(value, (", " if "," in parsed else " ").join(expected), flow=False)
            else:
                raise _LeaveAlone("frontmatter `tags` is neither a list nor text: left alone")
            new_lines.append(f"tags:{gap}{rendered}{comment}{eol}")
            new_lines.extend(lines[k + 1:])
    except _LeaveAlone as e:
        return fm, [], str(e)
    new_fm = "".join(new_lines)

    try:
        new_meta = yaml.safe_load(new_fm)
    except yaml.YAMLError:
        new_meta = None
    same_rest = isinstance(new_meta, dict) and (
        {key: v for key, v in new_meta.items() if key != "tags"}
        == {key: v for key, v in meta.items() if key != "tags"}
    )
    if not same_rest or _frontmatter_tags(new_meta) != expected:
        return fm, [], "frontmatter `tags` could not be rewritten safely: left alone"
    return new_fm, rewrites, None


# -- body ---------------------------------------------------------------------


def _blank(match: re.Match) -> str:
    return re.sub(r"[^\n]", " ", match.group(0))


def code_lines(body: str) -> tuple[set[int], dict[int, str]]:
    """Line indexes that are code, and those that may be (with why), never to be rewritten.

    A fence opens at any indentation or inside a `>` callout with 3+ backticks or tildes and
    closes only on a fence of the same character at least as long (or when its callout ends);
    an unclosed fence runs to the end of the note. Lines indented 4+ spaces or a tab after a
    blank line are indented code, or, inside a list, may be."""
    lines = body.split("\n")
    code: set[int] = set()
    unsure: dict[int, str] = {}
    fence: tuple[str, int, bool, int] | None = None     # char, length, in a callout, opening line
    prev_blank, prev_code, in_list = True, False, False
    for i, raw in enumerate(lines):
        line = raw.rstrip("\r")
        prefix = _CONTAINER.match(line).group(0)
        content = line[len(prefix):]
        quoted = ">" in prefix
        if fence is not None and fence[2] and not quoted:
            fence = None                                  # the callout ended, and its fence with it
        if fence is not None:
            code.add(i)
            close = _FENCE_CLOSE.fullmatch(content)
            if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= fence[1]:
                fence = None
            prev_blank, prev_code = False, False
            continue
        opener = _FENCE_OPEN.match(content)
        if opener and opener.group(1)[0] == "`" and "`" in content[opener.end():]:
            opener = None                                 # ```x``` is a code span, not a fence
        if opener:
            fence = (opener.group(1)[0], len(opener.group(1)), quoted, i)
            code.add(i)
            prev_blank, prev_code = False, False
            continue
        blank = not line.strip()
        indented = not blank and (line.startswith("    ") or line.startswith("\t"))
        if indented and (prev_blank or prev_code):
            if in_list:
                unsure[i] = "indented in a list, may be code"
            else:
                code.add(i)
            prev_code = True
        elif not blank:
            prev_code = False
            if not indented:
                in_list = bool(_LIST_ITEM.match(line))
        prev_blank = blank
    if fence is not None:
        for i in range(fence[3] + 1, len(lines)):
            unsure[i] = f"inside a code fence opened on body line {fence[3] + 1} and never closed"
    return code, unsure


def _masked(text: str) -> tuple[str, dict[int, str]]:
    """`text` with code, comments, URLs, wikilinks, link targets, HTML tags and heading lines
    blanked, same length and line structure, so positions in it are positions in `text`; with
    the lines that may be code."""
    code, unsure = code_lines(text)
    lines = text.split("\n")
    for i in code | set(unsure):
        lines[i] = " " * len(lines[i])
    text = "\n".join(lines)
    for rx in (_HTML_COMMENT, _OBSIDIAN_COMMENT, _CODE_SPAN, _NOT_TAGS, _HTML, _HEADING):
        text = rx.sub(_blank, text)
    return text, unsure


def rewrite_inline(body: str, tag_list: TagList, first_line: int,
                   daily: bool = False) -> tuple[str, list[str], list[str]]:
    """(new body, rewrites, variants left alone on lines that may be code)."""
    masked, unsure = _masked(body)
    lines = body.split("\n")
    pieces: list[str] = []
    report: list[str] = []
    at = 0
    for m in _INLINE.finditer(masked):
        tag = m.group(1).rstrip("/-")
        canon = tag_list.normalize(tag)
        if canon is None or _fold(canon) == _fold(tag) or not _SAFE_TAG.fullmatch(canon):
            continue
        start = m.start(1)
        pieces.append(body[at:start])
        pieces.append(canon)
        at = start + len(tag)
        index = masked.count("\n", 0, start)
        note = ""
        if daily and is_todo_line(lines[index].rstrip("\r")):
            note = "  (a checkbox in a daily note: if it is timed, its /day block gets a new id)"
        report.append(f"line {first_line + index}: #{tag} → #{canon}{note}")
    left: list[str] = []
    for index, why in sorted(unsure.items()):
        for m in _INLINE.finditer(lines[index]):
            tag = m.group(1).rstrip("/-")
            canon = tag_list.normalize(tag)
            if canon is not None and _fold(canon) != _fold(tag):
                left.append(f"line {first_line + index}: #{tag} left alone ({why})")
    if not report:
        return body, [], left
    pieces.append(body[at:])
    return "".join(pieces), report, left


def _is_board(meta: dict, tag_list: TagList) -> bool:
    tags = {_fold(tag_list.normalize(t) or t) for t in _frontmatter_tags(meta)}
    return "kanban-plugin" in meta and {"explore", "moc"} <= tags


def tag_board(body: str, tag_list: TagList, plan: Plan, rel: str) -> tuple[str, list[str]]:
    lines = body.split("\n")
    code, unsure = code_lines(body)
    column: str | None = None
    report: list[str] = []
    untagged: Counter = Counter()
    for i, line in enumerate(lines):
        if i in code or i in unsure:
            continue
        bare = line.rstrip("\r")
        if heading := _COLUMN.match(bare):
            column = heading.group(1)
            continue
        if column is None or not is_todo_line(bare):
            continue
        target = BOARD_COLUMNS.get(column.casefold())
        if target is None:
            untagged[column] += 1
            continue
        canon = tag_list.normalize(target)
        if canon is None:
            plan.board_missing.add(target)
            canon = target
        have = {_fold(tag_list.normalize(t) or t) for t in inline_tags(line)}
        if _fold(canon) in have:
            continue
        cr = "\r" if line.endswith("\r") else ""
        core = bare.rstrip(" \t")
        block_id = _BLOCK_ID.search(core)             # Obsidian wants a `^id` last on the line
        if block_id:
            lines[i] = f"{core[:block_id.start()]} #{canon}{core[block_id.start():]}{cr}"
        else:
            lines[i] = f"{core} #{canon}{cr}"
        report.append(f"{column}: {core.strip()}  → #{canon}")
    plan.board.append(f"{rel}: {len(report)} lines to tag")
    plan.board.extend(f"    {line}" for line in report)
    if untagged:
        plan.board.append("    left untagged: " + ", ".join(f"{c} {n}" for c, n in untagged.items()))
    return "\n".join(lines), report


# -- reading the vault and the ledger ------------------------------------------


def plan_notes(vault_path: Path, tag_list: TagList, plan: Plan) -> None:
    for path, rel in _vault_notes(vault_path, set()):
        try:
            raw = path.read_bytes()
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            plan.problems.append(f"{rel}: not read ({type(e).__name__}), left alone")
            continue
        parts = split_frontmatter(text)
        if parts is None:
            head, fm, body = "", "", text
        else:
            head, fm, body = parts
        try:
            meta = yaml.safe_load(fm) if fm else {}
        except yaml.YAMLError:
            meta = None
        meta = meta if isinstance(meta, dict) else {}

        for tag in (*_frontmatter_tags(meta), *inline_tags(body)):
            if tag_list.normalize(tag) is None:
                plan.unknown.setdefault(tag.strip().lstrip("#"), set()).add(rel)

        report: list[str] = []
        new_fm, fm_rewrites, problem = rewrite_frontmatter(fm, tag_list) if fm else ("", [], None)
        if problem:
            plan.problems.append(f"{rel}: {problem}")
        report += [f"frontmatter: {old} → {new}" for old, new in fm_rewrites]
        first_line = (head + fm).count("\n") + 1
        new_body, inline_report, left = rewrite_inline(
            body, tag_list, first_line, daily=rel.startswith("10-daily/"))
        report += [f"inline {line}" for line in inline_report]
        plan.left_alone += [f"{rel}: {line}" for line in left]
        if _is_board(meta, tag_list):
            new_body, board_report = tag_board(new_body, tag_list, plan, rel)
            report += [f"board {line}" for line in board_report]
        new_text = head + new_fm + new_body
        if new_text != text:
            plan.changes.append(Change("vault", rel, path, raw, new_text, report))


def load_mapping(path: Path, tag_list: TagList, plan: Plan) -> None:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        plan.mapping_problems.append(f"{path}: not readable ({e})")
        return
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        plan.mapping_problems.append(f"{path}: want a YAML mapping of value: [tags] or null")
        return
    mapping: dict[str, list[str]] = {}
    for key, value in raw.items():
        fold = str(key).strip().casefold()
        if value is None:
            mapping[fold] = []
        elif isinstance(value, list) and all(isinstance(t, str) for t in value):
            tags = []
            for t in value:
                canon = tag_list.normalize(t)
                if canon is None:
                    plan.mapping_problems.append(f"mapping {key}: {t!r} is not in the tag list")
                elif canon not in tags:
                    tags.append(canon)
            mapping[fold] = tags
        else:
            plan.mapping_problems.append(f"mapping {key}: want a list of tags or null, got {value!r}")
    plan.mapping = mapping


def _activity_values(block: dict) -> list[str]:
    values: list[str] = []
    for key in ACTIVITY_KEYS:
        value = block.get(key)
        text = str(value).strip() if value is not None else ""
        if text and text.casefold() not in (v.casefold() for v in values):
            values.append(text)
    return values


def plan_days(events_path: Path, tag_list: TagList, plan: Plan) -> None:
    if not events_path.is_dir():
        return
    for path in sorted(events_path.glob("*.json")):
        if not _DATE_STEM.match(path.stem):
            continue
        try:
            raw = path.read_bytes()
            blocks = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as e:
            plan.problems.append(f"events/{path.name}: not read ({type(e).__name__}), left alone")
            continue
        if not isinstance(blocks, list):
            plan.problems.append(f"events/{path.name}: not a list of blocks, left alone")
            continue
        new_blocks: list = []
        report: list[str] = []
        for block in blocks:
            if not isinstance(block, dict) or not any(k in block for k in ACTIVITY_KEYS):
                new_blocks.append(block)
                continue
            values = _activity_values(block)
            for value in values:
                plan.activity.setdefault(value.casefold(), Activity(value)).blocks += 1
            if not values:
                plan.empty_activity += 1
            if values and (plan.mapping is None or any(v.casefold() not in plan.mapping for v in values)):
                new_blocks.append(block)              # never drop a value nobody mapped
                continue
            tags = block.get("tags")
            if tags is not None and not isinstance(tags, list):
                plan.problems.append(f"events/{path.name}: {block.get('id')} has tags that are not a list, left alone")
                new_blocks.append(block)
                continue
            add = [t for v in values for t in plan.mapping[v.casefold()]] if values else []
            new = {k: v for k, v in block.items() if k not in ACTIVITY_KEYS}
            if add:
                merged = list(tags or [])
                have = {_fold(tag_list.normalize(t) or t) for t in merged}
                for t in add:
                    if _fold(t) not in have:
                        have.add(_fold(t))
                        merged.append(t)
                new["tags"] = merged
            new_blocks.append(new)
            shown = ", ".join(values) or "(empty)"
            report.append(f"{block.get('id')}: activity {shown} → tags {new.get('tags', [])}")
        if new_blocks != blocks:
            plan.changes.append(Change("events", path.name, path, raw,
                                       json.dumps(new_blocks, indent=2), report))


# -- the report ------------------------------------------------------------------


def report(plan: Plan, mapping_path: Path | None) -> None:
    vault_changes = [c for c in plan.changes if c.kind == "vault"]
    rewritten = [(c.rel, [ln for ln in c.lines if not ln.startswith("board")]) for c in vault_changes]
    rewritten = [(rel, lines) for rel, lines in rewritten if lines]
    print(f"== 1. Variant tags → canonical ({len(rewritten)} files)")
    for rel, lines in rewritten:
        print(rel)
        for line in lines:
            print(f"    {line}")
    if plan.left_alone:
        print(f"Left alone, on lines that are or may be code ({len(plan.left_alone)}): fix by hand if they are prose")
        for line in plan.left_alone:
            print(f"    {line}")

    print(f"\n== 2. Unknown tags ({len(plan.unknown)})")
    for tag, notes in sorted(plan.unknown.items(), key=lambda kv: (-len(kv[1]), kv[0].casefold())):
        print(f"    {tag}  {len(notes)} note{'s' if len(notes) != 1 else ''} (e.g. {sorted(notes)[0]})")

    source = f"mapping: {mapping_path}" if mapping_path else "no --map-activity file"
    print(f"\n== 3. Block activity → tags ({len(plan.activity)} values, {source})")
    for fold, use in sorted(plan.activity.items(), key=lambda kv: (-kv[1].blocks, kv[0])):
        if plan.mapping is None or fold not in plan.mapping:
            target = "UNMAPPED"
        elif plan.mapping[fold]:
            target = ", ".join(plan.mapping[fold])
        else:
            target = "drop (no tags)"
        print(f"    {use.shown}  ({use.blocks} block{'s' if use.blocks != 1 else ''}) → {target}")
    if plan.empty_activity:
        print(f"    (empty)  ({plan.empty_activity} blocks) → the key is removed, nothing is lost")
    if plan.mapping is not None:
        unused = sorted(set(plan.mapping) - set(plan.activity))
        if unused:
            print(f"    mapping entries no block uses: {', '.join(unused)}")
    if plan.unmapped:
        print("    Each unmapped value needs an entry in the mapping file before --write, e.g.:")
        for fold in plan.unmapped:
            print(f"      {_scalar(plan.activity[fold].shown)}: [FILL-IN]   # or null to drop it")

    print("\n== 4. Explore board" + ("" if plan.board else ": none found"))
    for line in plan.board:
        print(f"    {line}")

    if plan.problems:
        print(f"\n== Problems ({len(plan.problems)})")
        for line in plan.problems:
            print(f"    {line}")
    days = sum(1 for c in plan.changes if c.kind == "events")
    print(f"\nWould change {len(vault_changes)} notes and {days} event day files.")


# -- writing -----------------------------------------------------------------------


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def backup_files(changes: list[Change], data_path: Path) -> Path:
    """Copies of the files about to change, under <data>/backups/; never over an earlier backup."""
    folder = data_path / "backups" / f"tags-{_stamp()}"
    try:
        folder.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise SystemExit(f"{folder} exists: not overwriting an earlier backup; nothing was written")
    for change in changes:
        dest = folder / change.kind / change.rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(change.path, dest)
        _fsync(dest)
    for directory in sorted({p for c in changes for p in (folder / c.kind / c.rel).parents
                             if p == folder or folder in p.parents}, reverse=True):
        _fsync(directory)                    # the backup is on disk before the first file is replaced
    return folder


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def apply(changes: list[Change]) -> list[Change]:
    """Write each change whose file still holds the bytes read; the skipped ones."""
    skipped = []
    for change in changes:
        try:
            current = change.path.read_bytes()
        except OSError:
            current = None
        if current != change.raw:
            print(f"{change.label}: changed since this run read it, skipped (run again)")
            skipped.append(change)
            continue
        _replace_atomically(change.path, change.new_text)
        print(f"{change.label}: written")
    return skipped


def build_plan(vault_path: Path, events_path: Path, tag_list: TagList, mapping_path: Path | None) -> Plan:
    plan = Plan()
    if mapping_path is not None:
        load_mapping(mapping_path, tag_list, plan)
    plan_notes(vault_path, tag_list, plan)
    plan_days(events_path, tag_list, plan)
    return plan


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--map-activity", type=Path, default=None, metavar="FILE",
                    help="YAML mapping of each block activity value to [tags] or null")
    ap.add_argument("--vault", type=Path, default=None, help="vault root (default: VAULT_PATH)")
    ap.add_argument("--events", type=Path, default=None, help="event day files (default: EVENTS_DATA_PATH)")
    ap.add_argument("--data", type=Path, default=None,
                    help="data folder holding backups/ (default: beside the events data)")
    args = ap.parse_args(argv)

    vault_path = Path(args.vault or settings.vault_path)
    events_path = Path(args.events or settings.events_data_path)
    data_path = Path(args.data or settings.events_data_path.parent)
    tag_list = TagList(vault_path)
    if not tag_list.active():
        print(f"No tag list at {vault_path / TAGS_FILE} (or it does not load): "
              "install one with scripts/tags_seed.py --write --from <draft> first.")
        return 2

    plan = build_plan(vault_path, events_path, tag_list, args.map_activity)
    report(plan, args.map_activity)
    if not args.write:
        return 0
    blockers = plan.blockers()
    if blockers:
        print("\nrefused, nothing was written:")
        for line in blockers:
            print(f"    {line}")
        return 1
    if not plan.changes:
        print("\nnothing to do")
        return 0
    print(f"\nbackup: {backup_files(plan.changes, data_path)}")
    skipped = apply(plan.changes)
    print(f"wrote {len(plan.changes) - len(skipped)} files, skipped {len(skipped)}")
    return 1 if skipped else 0


if __name__ == "__main__":
    raise SystemExit(main())
