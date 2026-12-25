"""Memory cards: the card model and its schema. Pure, no I/O.

Strict about what code relies on (type, category, name, status, list-typed
fields, category-to-folder match, habit/task fields only on activities);
lenient about everything else, since a hand edit in Obsidian may add a key.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

CATEGORIES: tuple[str, ...] = ("activity", "place", "person", "group")
STATUSES: tuple[str, ...] = ("active", "paused", "done", "retired")
FOLDER_FOR: dict[str, str] = {
    "activity": "activities",
    "place": "places",
    "person": "people",
    "group": "groups",
}
LINK_FIELDS: frozenset[str] = frozenset(
    {"belongs_to", "place", "with", "member_of", "home", "people"}
)
LIST_FIELDS: tuple[str, ...] = ("aliases", "tags", "inferred")

HABIT_FIELDS: frozenset[str] = frozenset({
    "frequency", "daily_target", "streak", "longest_streak", "last_completed",
    "tokens_per_completion", "scheduled_at", "google_event_id",
    "difficulty", "scheduled_days", "duration_minutes", "activity",
})
TASK_FIELDS: frozenset[str] = frozenset(
    {"due", "priority", "done", "repeat", "heads_up", "tokens_on_completion"}
)

ACTIVITY_FIELDS: frozenset[str] = frozenset(
    {"place", "with", "usually", "state"} | HABIT_FIELDS | TASK_FIELDS
)
PERSON_FIELDS: frozenset[str] = frozenset(
    {"relation", "contact", "home", "member_of", "birthday", "species"}
)
GROUP_FIELDS: frozenset[str] = frozenset({"kind", "contact", "place"})
PLACE_FIELDS: frozenset[str] = frozenset({"place_id", "people"})

_ACTIVITY_ONLY = HABIT_FIELDS | TASK_FIELDS
_WIKILINK = re.compile(r"^\s*\[\[(.*?)\]\]\s*$")
_FILENAME_BAD = re.compile(r'[/\\:*?"<>|]')


class CardError(Exception):
    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class Card:
    path: str
    name: str
    category: str
    status: str
    aliases: tuple[str, ...]
    tags: tuple[str, ...]
    links: dict[str, tuple[str, ...]]
    meta: dict
    body: str


def name_key(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def normal_place_id(value: Any) -> str | None:
    """A `place_id` as text: a hand edit may leave a YAML int (`place_id: 2024`) or stray spaces."""
    if value is None:
        return None
    return str(value).strip() or None


def card_filename(name: str) -> str:
    return _FILENAME_BAD.sub("-", name).lstrip(".") + ".md"


def wikilink_targets(value: Any) -> tuple[str, ...]:
    """Target names of a wikilink, a list of them, or a bare string.

    Nested lists are flattened: unquoted `home: [[Flat]]` is a nested list to YAML.
    """
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            out.extend(wikilink_targets(item))
        return tuple(out)
    text = str(value)
    m = _WIKILINK.match(text)
    target = (m.group(1).split("|", 1)[0] if m else text).strip()
    return (target,) if target else ()


def validate_metadata(meta: dict, *, folder: str | None) -> list[str]:
    problems: list[str] = []
    if meta.get("type") != "card":
        problems.append(f"type must be 'card', got {meta.get('type')!r}")

    category = meta.get("category")
    if category not in CATEGORIES:
        problems.append(f"category must be one of {', '.join(CATEGORIES)}, got {category!r}")
    elif folder is not None and FOLDER_FOR[category] != folder:
        problems.append(
            f"category {category!r} belongs in folder {FOLDER_FOR[category]!r}, not {folder!r}"
        )

    name = meta.get("name")
    if not isinstance(name, str) or not name.strip():
        problems.append("name is required and must be a non-empty string")

    status = meta.get("status")
    if status not in STATUSES:
        problems.append(f"status must be one of {', '.join(STATUSES)}, got {status!r}")

    for key in LIST_FIELDS:
        if key in meta and meta[key] is not None and not isinstance(meta[key], list):
            problems.append(f"{key} must be a list")

    if category in CATEGORIES and category != "activity":
        for key in sorted(_ACTIVITY_ONLY & meta.keys()):
            problems.append(f"{key} is a habit/task field and belongs only on activities")
    return problems


def _folder_of(rel_path: str) -> str | None:
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    dirs = parts[:-1]
    if "20-cards" in dirs:
        dirs = dirs[dirs.index("20-cards") + 1:]
    elif dirs:
        dirs = dirs[-1:]
    return dirs[0] if dirs else None


def parse_card(rel_path: str, meta: dict, body: str) -> Card:
    problems = validate_metadata(meta, folder=_folder_of(rel_path))
    if problems:
        raise CardError(problems)
    links = {k: wikilink_targets(meta[k]) for k in LINK_FIELDS if k in meta}
    return Card(
        path=rel_path,
        name=meta["name"].strip(),
        category=meta["category"],
        status=meta["status"],
        aliases=tuple(str(a) for a in (meta.get("aliases") or [])),
        tags=tuple(str(t) for t in (meta.get("tags") or [])),
        links=links,
        meta=meta,
        body=body,
    )
