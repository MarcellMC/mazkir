"""The owner's tag list: `00-system/tags.yaml`.

    version: 1
    tags:
      dev:           { about: "software work", variants: [development] }
      explore/watch: {}

A key is the canonical tag, spelled as the owner writes it. Matching is case-insensitive
and ignores a leading `#`; a tag's parent is the part before its last `/`. Hebrew and
other scripts are fine.

No file, or a malformed one, means no list: `active()` is False, `normalize` returns None
and callers let tags pass through as given. A malformed file is logged at ERROR and never
raises. The file is re-read when its mtime or size changes, so a hand edit in Obsidian is
seen with no restart (as with the card index).

Writing is only `add`: it appends the tag, and its parent if missing, atomically. When
the file is plain block YAML ending in `tags:` the new entries are appended as text, so the
owner's comments and ordering survive; otherwise it re-dumps with PyYAML, which keeps
order but loses comments.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import yaml

from .cards.index import _alias_pattern
from .time_matrix import TimeMatrixError, load_time_matrix
from .vault_service import _replace_atomically

logger = logging.getLogger(__name__)

TAGS_FILE = "00-system/tags.yaml"
TIME_MATRIX_FILE = "00-system/time-matrix.yaml"

SYSTEM_TAGS = frozenset({"habit", "task", "daily", "goal", "moc"})

CLOSE_RATIO = 0.75
MIN_PREFIX_CHARS = 3


class TagListError(ValueError):
    """The tag file is malformed."""


def _clean(tag: str) -> str:
    return (tag or "").strip().lstrip("#").strip()


def _fold(tag: str) -> str:
    return _clean(tag).casefold()


@dataclass
class _Loaded:
    entries: dict[str, dict] = field(default_factory=dict)  # canonical -> {about, variants}
    lookup: dict[str, str] = field(default_factory=dict)  # folded key or variant -> canonical


def _entry_text(value, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TagListError(f"{where} must be text")
    return value.strip() or None


def _parse(raw) -> _Loaded:
    if not isinstance(raw, dict):
        raise TagListError("must be a YAML mapping")
    if raw.get("version") != 1:
        raise TagListError(f"unsupported version {raw.get('version')!r}")
    tags = raw.get("tags")
    if tags is None:
        tags = {}
    if not isinstance(tags, dict):
        raise TagListError("'tags' must be a mapping")

    loaded = _Loaded()
    for key, body in tags.items():
        if isinstance(key, bool) or not isinstance(key, (str, int)):
            raise TagListError(f"tag {key!r} must be text")
        name = _clean(str(key))
        if not name:
            raise TagListError("an empty tag name")
        folded = name.casefold()
        if folded in loaded.lookup:
            raise TagListError(f"'{name}' is listed twice")
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise TagListError(f"{name} must be a mapping")
        variants = body.get("variants") or []
        if not isinstance(variants, list):
            raise TagListError(f"{name}.variants must be a list")
        loaded.entries[name] = {
            "about": _entry_text(body.get("about"), f"{name}.about"),
            "variants": [],
        }
        loaded.lookup[folded] = name
        loaded.entries[name]["variants"] = [str(v) for v in variants]

    for name, entry in loaded.entries.items():
        for variant in entry["variants"]:
            folded = _fold(variant)
            if not folded:
                raise TagListError(f"{name} has an empty variant")
            owner = loaded.lookup.get(folded)
            if owner is not None and owner != name:
                raise TagListError(f"variant '{variant}' of {name} clashes with {owner}")
            if owner == name and folded == name.casefold():
                raise TagListError(f"variant '{variant}' of {name} is its own key")
            loaded.lookup[folded] = name
    return loaded


def _signature(path: Path) -> tuple | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _parent(tag: str) -> str | None:
    return tag.rsplit("/", 1)[0] if "/" in tag else None


class TagList:
    def __init__(self, vault_path: Path):
        self._vault = Path(vault_path)
        self._path = self._vault / TAGS_FILE
        self._matrix_path = self._vault / TIME_MATRIX_FILE
        self._lock = threading.RLock()
        self._signature: tuple | None = None
        self._loaded: _Loaded | None = None
        self._first_read = True
        self._matrix_state: tuple | None = None
        self._activity_keys: frozenset[str] = frozenset()

    # -- loading ---------------------------------------------------------

    def _refresh(self) -> _Loaded | None:
        with self._lock:
            signature = _signature(self._path)
            if not self._first_read and signature == self._signature:
                return self._loaded
            self._first_read = False
            self._signature = signature
            self._loaded = None
            if signature is None:
                return None
            try:
                raw = yaml.safe_load(self._path.read_text(encoding="utf-8"))
                self._loaded = _parse(raw)
            except (OSError, yaml.YAMLError, TagListError) as e:
                logger.error("Tag list %s ignored, tags pass through as given: %s", self._path, e)
            return self._loaded

    # -- reading ---------------------------------------------------------

    def active(self) -> bool:
        return self._refresh() is not None

    def normalize(self, tag: str) -> str | None:
        """The canonical key for `tag` (a variant, any case, with or without `#`), or None."""
        folded = _fold(tag)
        if not folded:
            return None
        loaded = self._refresh()
        if loaded is not None and folded in loaded.lookup:
            return loaded.lookup[folded]
        if folded in SYSTEM_TAGS:
            return folded
        return None

    def children(self, tag: str) -> list[str]:
        """Direct children of `tag` in the list's order."""
        loaded = self._refresh()
        parent = self.normalize(tag)
        if loaded is None or parent is None:
            return []
        return [name for name in loaded.entries if (p := _parent(name)) is not None and self.normalize(p) == parent]

    def closest(self, tag: str, n: int = 1) -> list[str]:
        """Listed tags near an unknown `tag`, best first: a close spelling or a prefix either way."""
        loaded = self._refresh()
        want = _fold(tag)
        if loaded is None or not want:
            return []
        scored: list[tuple[float, str]] = []
        for name, entry in loaded.entries.items():
            best = 0.0
            for text in (name, *entry["variants"]):
                key = _fold(text)
                if key == want:
                    best = 0.0
                    break
                ratio = SequenceMatcher(None, want, key).ratio()
                if ratio >= CLOSE_RATIO:
                    best = max(best, ratio)
                short, long_ = sorted((want, key), key=len)
                if len(short) >= MIN_PREFIX_CHARS and long_.startswith(short):
                    best = max(best, 0.9)
            if best:
                scored.append((best, name))
        scored.sort(key=lambda s: (-s[0], s[1]))
        return [name for _r, name in scored[: max(n, 0)]]

    def ending_in(self, segment: str) -> list[str]:
        """Listed tags, in the list's order, whose last `/` part is `segment` and that are
        nested (`explore/watch` for `watch`), any case: what a name like "watch list" means."""
        loaded = self._refresh()
        want = _fold(segment)
        if loaded is None or not want:
            return []
        return [name for name in loaded.entries if "/" in name and _fold(name.rsplit("/", 1)[1]) == want]

    def prompt_lines(self) -> list[str]:
        loaded = self._refresh()
        if loaded is None:
            return []
        return [
            f"{name} — {entry['about']}" if entry["about"] else name
            for name, entry in loaded.entries.items()
        ]

    def activity_keys(self) -> frozenset[str]:
        """The time matrix's activities. Warns once per change when a matrix key is not a tag."""
        loaded = self._refresh()
        state = (_signature(self._matrix_path), self._signature)
        with self._lock:
            if state == self._matrix_state:
                return self._activity_keys
            self._matrix_state = state
            self._activity_keys = frozenset()
            if state[0] is None:
                return self._activity_keys
            try:
                matrix = load_time_matrix(self._matrix_path)
            except (TimeMatrixError, OSError) as e:
                logger.warning("Time matrix unreadable, no activity keys: %s", e)
                return self._activity_keys
            self._activity_keys = frozenset(matrix.activities)
            if loaded is not None:
                missing = sorted(
                    key for key in (*matrix.activities, *matrix.categories)
                    if _fold(key) not in loaded.lookup
                )
                if missing:
                    logger.warning(
                        "Time matrix keys missing from the tag list: %s", ", ".join(missing)
                    )
            return self._activity_keys

    def _names(self, tag: str, texts, own_tags) -> bool:
        """Whether something called `texts` and tagged `own_tags` is about `tag`: it carries the
        tag (or a child), or its name holds the tag's last part or a variant as a whole word."""
        if any(t == tag or t.startswith(f"{tag}/") for t in (self.normalize(o) for o in own_tags or ()) if t):
            return True
        loaded = self._refresh()
        terms = {tag.rsplit("/", 1)[-1], *(loaded.entries[tag]["variants"] if loaded else ())}
        return any(_alias_pattern(term).search(str(text)) for term in terms if term for text in texts if text)

    def rival(self, tags, texts, own_tags=()) -> str | None:
        """The listed sibling of one of `tags` that a card or habit called `texts` is about
        instead: `music/guitar` for `#piano` against "Practice guitar". None when it is about
        one of `tags` too, or about no sibling of theirs. Only nested tags have siblings."""
        if not self.active():
            return None
        wanted = [key for key in (self.normalize(t) for t in tags or ()) if key]
        if any("/" in key and self._names(key, texts, own_tags) for key in wanted):
            return None
        for key in wanted:
            parent = _parent(key)
            for sibling in self.children(parent) if parent else ():
                if sibling not in wanted and self._names(sibling, texts, own_tags):
                    return sibling
        return None

    # -- provenance ------------------------------------------------------

    def owner_typed(self, tag: str, message: str | None) -> bool:
        """True when the tag, or one of its variants, is in the owner's message as a hashtag
        or a whole word, in any case. Any other tag in a tool argument is Mazkir's."""
        if not message:
            return False
        key = self.normalize(tag)
        terms = {_clean(tag)}
        loaded = self._refresh()
        if key is not None:
            terms.add(key)
            if loaded is not None and key in loaded.entries:
                terms.update(loaded.entries[key]["variants"])
        return any(t and _alias_pattern(t).search(message) for t in terms)

    # -- writing ---------------------------------------------------------

    def add(self, tag: str) -> str:
        """Add `tag`, and its parent if missing. Returns the canonical key; a no-op when
        the tag is already known (or when there is no list to add to)."""
        name = _clean(tag)
        with self._lock:
            known = self.normalize(name)
            if known is not None:
                return known
            if self._refresh() is None or not name:
                return name
            chain = []
            current: str | None = name
            while current:
                if self.normalize(current) is None:
                    chain.append(current)
                current = _parent(current)
            self._append(list(reversed(chain)))
            self._first_read = True  # force a reload from what was just written
            self._refresh()
            return name

    def _append(self, names: list[str]) -> None:
        text = self._path.read_text(encoding="utf-8")
        expected = yaml.safe_load(text)
        tags = expected.get("tags")
        if not isinstance(tags, dict):
            tags = expected["tags"] = {}
        for n in names:
            tags[n] = {}

        lines = "".join(
            "  " + yaml.safe_dump({n: {}}, allow_unicode=True, default_flow_style=False)
            for n in names
        )
        appended = text if text.endswith("\n") else text + "\n"
        appended += lines
        try:
            if yaml.safe_load(appended) == expected:
                _replace_atomically(self._path, appended)
                return
        except yaml.YAMLError:
            pass
        # Not appendable as text (flow style, `tags:` not last): re-dump, losing comments.
        _replace_atomically(
            self._path,
            yaml.safe_dump(expected, allow_unicode=True, sort_keys=False, default_flow_style=False),
        )


def normalize_or_keep(tags, tag_list: TagList | None) -> list[str]:
    """Each tag as its listed key when it has one, else as given; in order, each once.

    For reading tags (matching, routing), never for writing: an unknown tag is kept, not
    asked about. No list, or an inactive one, returns the tags as given."""
    if tag_list is None or not tag_list.active():
        return list(dict.fromkeys(tags or ()))
    return list(dict.fromkeys(tag_list.normalize(t) or t for t in tags or ()))
