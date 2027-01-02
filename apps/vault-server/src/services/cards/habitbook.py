"""HabitBook: habits held as activity cards tagged `habit` (memory cards step 2, spec §10).

Reads go through the card index, writes through the card store. A habit card's
frontmatter is handed out as it is (`type: card`, `tags: [habit, <category>]`
and the habit fields), in the `{path, metadata, content}` shape every reader of
`VaultService.list_active_habits` already takes. Completion keeps writing the
raw frontmatter back (`habit_completion`), so a card stays a card.

Until the migration has moved them, active files in `20-habits/` still list,
each one only while no habit card carries its name.
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Iterable

from ..tool_response import ErrorCode
from .index import CardIndex
from .model import Card, name_key
from .store import CardStore, CardWriteError

logger = logging.getLogger(__name__)

HABIT_TAG = "habit"
LEGACY_FOLDER = "20-habits"
TEMPLATE = "_habit_.md"
# The template's body, for a vault without one: an empty memory/ must still create habits.
_DEFAULT_BODY = "# {name}\n\n## Goal\n\n\n## Schedule\n\n\n## Completion Log\n\n\n## Notes\n"


def aliases_of(meta: dict) -> list[str]:
    """A habit's aliases as a list: a legacy file may hold a bare string, which is one alias."""
    raw = meta.get("aliases") or []
    if isinstance(raw, str):
        return [raw]
    return [str(a) for a in raw]


class HabitBook:
    def __init__(self, vault, index: CardIndex, store: CardStore):
        self._vault = vault
        self._index = index
        self._store = store

    # -- reads -----------------------------------------------------------

    @staticmethod
    def is_habit(card: Card) -> bool:
        return card.category == "activity" and HABIT_TAG in card.tags

    def _habit_cards(self) -> list[Card]:
        return [c for c in self._index.all(include_retired=True) if self.is_habit(c)]

    @staticmethod
    def _as_dict(card: Card) -> dict:
        return {"path": card.path, "metadata": dict(card.meta), "content": card.body}

    def _legacy_active(self, card_names: set[str]) -> list[dict]:
        """Active `20-habits/` files no habit card has replaced yet (matched by name, case-folded)."""
        out = []
        for rel in sorted(self._vault.list_files(LEGACY_FOLDER)):
            data = self._vault.read_file(str(rel))
            meta = data["metadata"]
            if meta.get("status") != "active":
                continue
            if name_key(meta.get("name", "")) in card_names:
                continue
            out.append(data)
        return out

    def list_active(self) -> list[dict]:
        cards = self._habit_cards()
        # A card in any status replaces its legacy file: a habit paused as a card stays paused.
        card_names = {name_key(c.name) for c in cards}
        active = [self._as_dict(c) for c in cards if c.status == "active"]
        return active + self._legacy_active(card_names)

    def needs_sync(self) -> list[dict]:
        return [h for h in self.list_active() if not h["metadata"].get("google_event_id")]

    def find(self, name: str) -> dict | None:
        """The active habit `name` names: by name, alias, file stem or the old slug of its name."""
        want = (name or "").strip()
        if not want:
            return None
        key, stem = name_key(want), want.casefold()
        for habit in self.list_active():
            meta = habit["metadata"]
            habit_name = str(meta.get("name", ""))
            if (
                name_key(habit_name) == key
                or any(name_key(a) == key for a in aliases_of(meta))
                or Path(habit["path"]).stem.casefold() == stem
                or self._vault._sanitize_filename(habit_name) == stem
            ):
                return habit
        return None

    def at_path(self, path: str) -> Card | None:
        """The habit card stored at `path` (vault-relative), in any status."""
        return next((c for c in self._habit_cards() if c.path == path), None)

    def _legacy_holder(self, name: str) -> dict | None:
        """The active, unmigrated `20-habits/` habit whose name or alias is `name`."""
        key = name_key(name)
        card_names = {name_key(c.name) for c in self._habit_cards()}
        for habit in self._legacy_active(card_names):
            meta = habit["metadata"]
            if name_key(str(meta.get("name", ""))) == key or any(name_key(a) == key for a in aliases_of(meta)):
                return habit
        return None

    # -- writes ----------------------------------------------------------

    def _body(self, name: str, today: date) -> str:
        try:
            template = self._vault._load_template(TEMPLATE)
        except FileNotFoundError:
            logger.warning("No habit template in the vault; using the built-in sections")
            return _DEFAULT_BODY.format(name=name)
        processed = self._vault._process_template(
            template, {"title": name, "date": today.isoformat()}
        )
        return processed["content"]

    def create(
        self,
        name: str,
        *,
        frequency: str,
        tags: Iterable[str] = (),
        difficulty: str,
        tokens_per_completion: int,
        scheduled_at: str | None = None,
        duration_minutes: int | None = None,
        today: date,
    ) -> dict:
        legacy = self._legacy_holder(name)
        if legacy is not None:
            # A new card would replace it in every list and hide its streak.
            raise CardWriteError(
                ErrorCode.STATE_CONFLICT,
                f"{name.strip()!r} is the habit {legacy['metadata'].get('name')!r} in {legacy['path']}, "
                "not yet moved to a card. Use that habit, or give the new one another name.",
            )
        # `tags` is the category, already through the tag list (`VaultService.create_habit`):
        # a category becomes a tag only that way (tags spec §10 call 3).
        card_tags = [HABIT_TAG]
        for tag in tags or ():
            tag = str(tag).strip().lstrip("#")
            if tag and tag not in card_tags:
                card_tags.append(tag)
        fields: dict = {
            "tags": card_tags,
            "frequency": frequency,
            "daily_target": 1,
            "difficulty": difficulty,
            "tokens_per_completion": tokens_per_completion,
            "streak": 0,
            "longest_streak": 0,
            "last_completed": None,
        }
        if scheduled_at is not None:
            fields["scheduled_at"] = scheduled_at
        if duration_minutes is not None:
            fields["duration_minutes"] = duration_minutes
        card = self._store.create("activity", name, fields, self._body(name.strip(), today), today=today)
        return self._as_dict(card)

    def set_google_event_id(self, path: str, event_id: str, *, today: date) -> None:
        """Record a habit card's Google Calendar event through the store, so the card is validated."""
        card = self.at_path(path)
        if card is None:
            raise CardWriteError(ErrorCode.PATH_NOT_FOUND, f"No habit card at {path}.")
        self._store.update(card.name, set_fields={"google_event_id": event_id}, today=today)
