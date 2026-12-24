"""In-memory card index: loads `20-cards/`, resolves names and aliases.

Rebuilt whenever the folder's signature (path, mtime, size of every file) changes, so
a hand edit in Obsidian is seen on the next call with no restart. A card that
fails to parse is skipped and recorded in `problems`; it never raises.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path
from zoneinfo import ZoneInfo

import frontmatter

from .model import Card, CardError, name_key, normal_place_id, parse_card
from .task_rules import DONE_IN_INDEX_DAYS, as_date

logger = logging.getLogger(__name__)

MIN_MENTION_CHARS = 3
SUGGESTION_RATIO = 0.75
_HEBREW = re.compile(r"[֐-׿]")
_HEBREW_PREFIXES = "והבלמשכ"
_INACTIVE = ("retired",)


def _alias_pattern(alias: str) -> re.Pattern:
    words = r"\s+".join(re.escape(w) for w in alias.split())
    prefix = f"[{_HEBREW_PREFIXES}]{{0,2}}" if _HEBREW.search(alias) else ""
    return re.compile(rf"(?<!\w){prefix}{words}(?!\w)", re.IGNORECASE)


def _stem(key: str) -> str:
    words = []
    for word in key.split():
        for suffix in ("ing", "s"):
            if word.endswith(suffix) and len(word) > len(suffix):
                word = word[: -len(suffix)]
                break
        words.append(word)
    return " ".join(words)


class CardIndex:
    def __init__(self, vault_path: Path, folder: str = "20-cards", timezone: str | None = None):
        self._vault = Path(vault_path)
        self._folder = folder
        self._timezone = timezone
        self._root = self._vault / folder
        self._lock = threading.RLock()
        self._signature: tuple | None = None
        self._cards: list[Card] = []
        self._by_key: dict[str, list[Card]] = {}
        self._mention_patterns: list[tuple[str, re.Pattern, list[Card]]] = []
        self._problems: dict[str, list[str]] = {}

    # -- loading ---------------------------------------------------------

    def _files(self) -> list[Path]:
        if not self._root.is_dir():
            return []
        return sorted(
            p for p in self._root.rglob("*.md")
            if not any(part.startswith(".") for part in p.relative_to(self._root).parts)
        )

    def _scan_signature(self, files: list[Path]) -> tuple:
        """(relpath, mtime_ns, size) per file: catches renames and edits that keep an older mtime."""
        sig = []
        for p in files:
            try:
                st = p.stat()
            except OSError:
                continue
            sig.append((p.relative_to(self._root).as_posix(), st.st_mtime_ns, st.st_size))
        return tuple(sig)

    def refresh(self, force: bool = False) -> bool:
        """Rescan if the folder changed (or when forced). True when it rebuilt."""
        with self._lock:
            files = self._files()
            signature = self._scan_signature(files)
            if not force and signature == self._signature:
                return False
            self._rebuild(files)
            self._signature = signature
            return True

    def _rebuild(self, files: list[Path]) -> None:
        cards: list[Card] = []
        problems: dict[str, list[str]] = {}
        for path in files:
            rel = path.relative_to(self._vault).as_posix()
            try:
                post = frontmatter.load(path)
                cards.append(parse_card(rel, dict(post.metadata), post.content))
            except CardError as e:
                problems[rel] = e.problems
            except Exception as e:  # bad YAML, unreadable file: skip the card, keep the rest
                problems[rel] = [f"could not read card: {type(e).__name__}: {e}"]
        for rel, issues in problems.items():
            logger.warning("Skipping card %s: %s", rel, "; ".join(issues))

        by_key: dict[str, list[Card]] = {}
        for card in cards:
            for key in {name_key(t) for t in (card.name, *card.aliases)}:
                by_key.setdefault(key, []).append(card)

        mention: dict[str, list[Card]] = {}
        for card in cards:
            if card.status in _INACTIVE:
                continue
            for text in {t.strip() for t in (card.name, *card.aliases)}:
                if len(text) >= MIN_MENTION_CHARS:
                    mention.setdefault(name_key(text), []).append(card)
        patterns = [(key, _alias_pattern(key), owners) for key, owners in mention.items()]

        self._cards = sorted(cards, key=lambda c: c.path)
        self._by_key = by_key
        self._mention_patterns = patterns
        self._problems = problems

    @property
    def problems(self) -> dict[str, list[str]]:
        self.refresh()
        return dict(self._problems)

    # -- lookup ----------------------------------------------------------

    def all(self, include_retired: bool = False) -> list[Card]:
        self.refresh()
        return [c for c in self._cards if include_retired or c.status not in _INACTIVE]

    def candidates(self, name: str) -> list[Card]:
        self.refresh()
        return list(self._by_key.get(name_key(name), []))

    def get(self, name: str) -> Card | None:
        found = self.candidates(name)
        return found[0] if len(found) == 1 else None

    def place_cards(self) -> list[Card]:
        """Active and paused place cards, with or without a `place_id`."""
        return [c for c in self.all() if c.category == "place" and c.status in ("active", "paused")]

    def place_card(self, place_id: str) -> Card | None:
        """The active or paused place card with this `place_id`; the first by path wins."""
        want = normal_place_id(place_id)
        if want is None:
            return None
        found = [c for c in self.place_cards() if normal_place_id(c.meta.get("place_id")) == want]
        if len(found) > 1:
            logger.warning(
                "place_id %r is on %d cards, using %s; also: %s",
                place_id, len(found), found[0].path, ", ".join(c.path for c in found[1:]),
            )
        return found[0] if found else None

    def names(self) -> list[str]:
        """Each name once, from the cards `index_lines` shows: the router's card enum.

        A duplicate enum value can make the API refuse the schema, so two files
        with one name give one entry (`get` then refuses it as ambiguous).
        """
        return sorted({c.name for c in self._shown()})

    def _today(self) -> date:
        if self._timezone is None:
            from src.config import settings

            self._timezone = settings.vault_timezone
        return datetime.now(ZoneInfo(self._timezone)).date()

    def _shown(self) -> list[Card]:
        """Active and paused cards, plus a task done within DONE_IN_INDEX_DAYS (spec §9.2)."""
        today = self._today()
        shown = []
        for card in self.all():
            if card.status in ("active", "paused"):
                shown.append(card)
            elif card.status == "done":
                done = as_date(card.meta.get("done"))
                if done is not None and 0 <= (today - done).days <= DONE_IN_INDEX_DAYS:
                    shown.append(card)
        return shown

    def mentioned_in(self, text: str) -> list[Card]:
        self.refresh()
        if not text:
            return []
        hits: list[tuple[int, int, list[Card]]] = []
        for _key, pattern, owners in self._mention_patterns:
            for m in pattern.finditer(text):
                hits.append((m.start(), m.end(), owners))
        # Longer match wins an overlap; ties go to the earlier one.
        hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
        taken: list[tuple[int, int]] = []
        kept: list[tuple[int, int, list[Card]]] = []
        for start, end, owners in hits:
            same_span = (start, end) in taken
            if same_span or not any(start < e and s < end for s, e in taken):
                taken.append((start, end))
                kept.append((start, end, owners))
        kept.sort(key=lambda h: h[0])
        out: list[Card] = []
        seen: set[str] = set()
        for _s, _e, owners in kept:
            for card in owners:
                if card.path not in seen:
                    seen.add(card.path)
                    out.append(card)
        return out

    # -- links -----------------------------------------------------------

    def _link_keys(self, name: str) -> set[str]:
        """Keys a link may use for this card: the asked name, plus the card's own names."""
        keys = {name_key(name)}
        card = self.get(name)
        if card is not None:
            keys.update(name_key(t) for t in (card.name, *card.aliases))
        return keys

    def linked_from(self, name: str) -> list[tuple[str, Card]]:
        keys = self._link_keys(name)
        out: list[tuple[str, Card]] = []
        for card in self._cards:
            for field, targets in card.links.items():
                if any(name_key(t) in keys for t in targets):
                    out.append((field, card))
        return out

    def belonging_to(self, name: str) -> list[Card]:
        return [c for field, c in self.linked_from(name) if field == "belongs_to"]

    # -- rendering -------------------------------------------------------

    def index_line(self, card: Card) -> str:
        head = card.name
        if card.aliases:
            head += f" ({', '.join(card.aliases)})"
        parts = [head, card.category]
        if card.tags:
            parts.append(" ".join(f"#{t}" for t in card.tags))
        # The index keeps done and paused cards, so the line must say which they are:
        # "did I send the invoice?" is answered from it (spec §9.2).
        if card.status == "done":
            done = as_date(card.meta.get("done"))
            parts.append(f"done {done.isoformat()}" if done else "done")
        elif card.status == "paused":
            parts.append("paused")
        return " · ".join(parts)

    def index_lines(self) -> list[str]:
        shown = self._shown()
        shown.sort(key=lambda c: (c.category, name_key(c.name)))
        return [self.index_line(c) for c in shown]

    # -- near misses -----------------------------------------------------

    def suggestions(self, name: str, limit: int = 3) -> list[Card]:
        """"Did you mean": near-miss cards for a lookup that matched nothing.

        Only ever listed to the user; never used to pick a card.
        """
        self.refresh()
        want = name_key(name)
        want_stem = _stem(want)
        scored: list[tuple[float, str, Card]] = []
        for card in self._cards:
            best = 0.0
            for text in (card.name, *card.aliases):
                key = name_key(text)
                ratio = SequenceMatcher(None, want, key).ratio()
                if ratio >= SUGGESTION_RATIO:
                    best = max(best, ratio)
                if want_stem and _stem(key) == want_stem:
                    best = max(best, 1.0)
            if best:
                scored.append((best, name_key(card.name), card))
        scored.sort(key=lambda s: (-s[0], s[1]))
        return [c for _r, _n, c in scored[:limit]]
