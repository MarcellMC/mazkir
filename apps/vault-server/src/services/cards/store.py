"""Card store: validated writes to `20-cards/`.

The only code that writes a card. Every write checks the field names against the
card's category, normalises link fields to wikilinks, keeps `inferred` honest and
refreshes the index, so a card the store wrote always loads.
"""
from __future__ import annotations

import re
import threading
from datetime import date
from typing import Any

from ..tool_response import ErrorCode
from .index import CardIndex
from .model import (
    ACTIVITY_FIELDS,
    CATEGORIES,
    FOLDER_FOR,
    GROUP_FIELDS,
    LINK_FIELDS,
    PERSON_FIELDS,
    PLACE_FIELDS,
    Card,
    card_filename,
    name_key,
    parse_card,
    validate_metadata,
)

CARDS_FOLDER = "20-cards"
HISTORY_HEADING = "## History"
# Fields only Mazkir sets: a caller passes them as `system_fields`, never as `fields`.
_SYSTEM_FIELDS: dict[str, frozenset[str]] = {"place": frozenset({"place_id"})}
_ALL_SYSTEM_FIELDS = frozenset().union(*_SYSTEM_FIELDS.values())

# Fields of every card that a caller may set. `type`, `path`, `created`, `updated`
# belong to the store; `name` changes only through rename and `category` never.
_CORE_SETTABLE = frozenset({"aliases", "status", "belongs_to", "tags", "inferred"})
_STORE_OWNED = frozenset({"type", "path", "created", "updated", "name", "category"})
_REQUIRED = frozenset({"type", "category", "name", "status"})
_CATEGORY_FIELDS: dict[str, frozenset[str]] = {
    "activity": ACTIVITY_FIELDS,
    "person": PERSON_FIELDS,
    "group": GROUP_FIELDS,
    "place": PLACE_FIELDS - _ALL_SYSTEM_FIELDS,
}
# Link fields that name several cards: a lone string is stored as a one-item list.
_MANY_LINKS = frozenset({"with", "people", "member_of"})
_WIKILINK = re.compile(r"^\s*\[\[.*\]\]\s*$")
_BAD_NAME_CHARS = "[]#^|"
_HISTORY_RE = re.compile(rf"^{re.escape(HISTORY_HEADING)}[ \t]*$", re.MULTILINE)
_HEADING_RE = re.compile(r"^## ", re.MULTILINE)


class CardWriteError(Exception):
    def __init__(self, code: ErrorCode, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _wikilink(value: Any) -> str:
    text = str(value).strip()
    return text if _WIKILINK.match(text) else f"[[{text}]]"


def _normalise_link(field: str, value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return [_wikilink(v) for v in value if str(v).strip()]
    if field in _MANY_LINKS:
        return [_wikilink(value)] if str(value).strip() else []
    return _wikilink(value)


def _append_before_history(body: str, text: str) -> str:
    text = text.strip()
    m = _HISTORY_RE.search(body)
    if m is None:
        return f"{body.rstrip()}\n\n{text}" if body.strip() else text
    head = body[: m.start()].rstrip()
    tail = body[m.start():]
    return f"{head}\n\n{text}\n\n{tail}" if head else f"{text}\n\n{tail}"


def _append_history(body: str, line: str) -> str:
    m = _HISTORY_RE.search(body)
    if m is None:
        base = body.rstrip()
        return f"{base}\n\n{HISTORY_HEADING}\n{line}" if base else f"{HISTORY_HEADING}\n{line}"
    after = body[m.end():]
    nxt = _HEADING_RE.search(after)
    end = m.end() + (nxt.start() if nxt else len(after))
    section = body[:end].rstrip()
    rest = body[end:]
    out = f"{section}\n{line}"
    return f"{out}\n\n{rest}" if rest.strip() else out


class CardStore:
    def __init__(self, vault, index: CardIndex):
        self._vault = vault
        self._index = index
        self._lock = threading.RLock()

    # -- helpers ---------------------------------------------------------

    @staticmethod
    def _fail(code: ErrorCode, message: str) -> CardWriteError:
        return CardWriteError(code, message)

    def _check_name(self, name: str) -> str:
        name = (name or "").strip()
        bad = next((ch for ch in _BAD_NAME_CHARS if ch in name), None)
        if bad is not None:
            raise self._fail(
                ErrorCode.SCHEMA_INVALID,
                f"A card name cannot contain {bad!r}: Obsidian links cannot point to it.",
            )
        if not name or card_filename(name) == ".md":
            raise self._fail(ErrorCode.SCHEMA_INVALID, "A card name needs at least one usable character.")
        return name

    def _check_fields(self, category: str, fields: dict) -> None:
        allowed = _CORE_SETTABLE | _CATEGORY_FIELDS.get(category, frozenset())
        for field in fields:
            if field in _ALL_SYSTEM_FIELDS:
                raise self._fail(ErrorCode.SCHEMA_INVALID, f"{field} is managed by Mazkir")
            if field in _STORE_OWNED:
                hint = " (use rename)" if field == "name" else ""
                raise self._fail(
                    ErrorCode.SCHEMA_INVALID, f"Field {field!r} is set by the store, not by the caller{hint}."
                )
            if field not in allowed:
                raise self._fail(
                    ErrorCode.SCHEMA_INVALID, f"Field {field!r} is not a field of {category} cards."
                )

    def _check_system_fields(self, category: str, system_fields: dict | None) -> dict:
        system_fields = dict(system_fields or {})
        for field, value in system_fields.items():
            if field not in _SYSTEM_FIELDS.get(category, frozenset()):
                raise self._fail(
                    ErrorCode.SCHEMA_INVALID, f"System field {field!r} does not apply to {category} cards."
                )
            if not isinstance(value, str) or not value.strip():
                raise self._fail(ErrorCode.SCHEMA_INVALID, f"{field} must be a non-empty string.")
        return system_fields

    def _normalised(self, fields: dict) -> dict:
        return {k: _normalise_link(k, v) if k in LINK_FIELDS else v for k, v in fields.items()}

    def _check_names_free(self, names: list[str], *, own_path: str | None = None) -> None:
        for name in names:
            others = [c for c in self._index.candidates(name) if c.path != own_path]
            if others:
                raise self._fail(
                    ErrorCode.STATE_CONFLICT,
                    f"{name!r} already names the card {', '.join(repr(c.name) for c in others)}.",
                )

    def _resolve(self, name: str) -> Card:
        found = self._index.candidates(name)
        if not found:
            message = f"No card named {name!r}."
            near = self._index.suggestions(name)
            if near:
                message += f" Did you mean: {', '.join(c.name for c in near)}?"
            raise self._fail(ErrorCode.PATH_NOT_FOUND, message)
        if len(found) > 1:
            raise self._fail(
                ErrorCode.AMBIGUOUS_MATCH,
                f"{name!r} matches more than one card: {', '.join(c.name for c in found)}.",
            )
        return found[0]

    def _check_schema(self, meta: dict, folder: str | None) -> None:
        problems = validate_metadata(meta, folder=folder)
        if problems:
            raise self._fail(ErrorCode.SCHEMA_INVALID, "; ".join(problems))

    def _commit(self, path: str, meta: dict, body: str) -> Card:
        self._vault.write_file(path, meta, body)
        self._index.refresh(force=True)
        data = self._vault.read_file(path)
        return parse_card(path, data["metadata"], data["content"])

    # -- writes ----------------------------------------------------------

    def create(
        self,
        category: str,
        name: str,
        fields: dict,
        body: str = "",
        *,
        today: date,
        system_fields: dict | None = None,
    ) -> Card:
        with self._lock:
            if category not in CATEGORIES:
                raise self._fail(
                    ErrorCode.SCHEMA_INVALID,
                    f"category must be one of {', '.join(CATEGORIES)}, got {category!r}",
                )
            name = self._check_name(name)
            fields = dict(fields or {})
            self._check_fields(category, fields)
            fields = self._normalised(fields)
            system_fields = self._check_system_fields(category, system_fields)

            aliases = list(fields.get("aliases") or [])
            self._check_names_free([name, *map(str, aliases)])

            path = f"{CARDS_FOLDER}/{FOLDER_FOR[category]}/{card_filename(name)}"
            if (self._vault.vault_path / path).exists():
                raise self._fail(ErrorCode.STATE_CONFLICT, f"The file {path} already exists.")

            stamp = today.isoformat()
            meta: dict = {"type": "card", "category": category, "name": name, "status": "active"}
            meta.update(fields)
            meta.update(system_fields)
            meta["created"] = stamp
            meta["updated"] = stamp
            self._check_schema(meta, FOLDER_FOR[category])
            return self._commit(path, meta, body)

    def update(
        self,
        name: str,
        *,
        set_fields: dict | None = None,
        unset: list[str] | None = None,
        append_body: str | None = None,
        history: str | None = None,
        body: str | None = None,
        today: date,
        system_fields: dict | None = None,
    ) -> Card:
        """`body` replaces the card's body before `append_body` and `history` apply."""
        with self._lock:
            card = self._resolve(name)
            set_fields = dict(set_fields or {})
            unset = list(unset or [])
            self._check_fields(card.category, set_fields)
            system_fields = self._check_system_fields(card.category, system_fields)
            for field in unset:
                if field in _ALL_SYSTEM_FIELDS:
                    raise self._fail(ErrorCode.SCHEMA_INVALID, f"{field} is managed by Mazkir")
                if field in _STORE_OWNED or field in _REQUIRED:
                    raise self._fail(ErrorCode.SCHEMA_INVALID, f"Field {field!r} cannot be removed.")
            set_fields = self._normalised(set_fields)

            data = self._vault.read_file(card.path)
            meta = dict(data["metadata"])
            body = data["content"] if body is None else body

            if "aliases" in set_fields:
                had = {name_key(a) for a in (meta.get("aliases") or [])}
                fresh = [str(a) for a in (set_fields["aliases"] or []) if name_key(a) not in had]
                self._check_names_free(fresh, own_path=card.path)

            touched = [f for f in (*set_fields, *unset) if f != "inferred"]
            meta.update(set_fields)
            meta.update(system_fields)
            for field in unset:
                meta.pop(field, None)
            if "inferred" in set_fields:
                pass  # the caller wrote a guess and said which fields it covers
            elif touched and meta.get("inferred"):
                meta["inferred"] = [f for f in meta["inferred"] if f not in touched]

            if append_body:
                body = _append_before_history(body, append_body)
            if history:
                body = _append_history(body, f"- {today.isoformat()}: {history.strip()}")

            self._check_schema(meta, None)
            return self._commit(card.path, meta, body)

    def rename(self, name: str, new_name: str, *, today: date) -> Card:
        with self._lock:
            card = self._resolve(name)
            new_name = self._check_name(new_name)
            self._check_names_free([new_name], own_path=card.path)

            # The card stays beside its siblings (Me.md stays at the top of the folder).
            parent = card.path.rsplit("/", 1)[0]
            new_path = f"{parent}/{card_filename(new_name)}"
            if new_path != card.path and (self._vault.vault_path / new_path).exists():
                raise self._fail(ErrorCode.STATE_CONFLICT, f"The file {new_path} already exists.")

            data = self._vault.read_file(card.path)
            meta, body = dict(data["metadata"]), data["content"]
            old_name = str(meta.get("name", card.name))
            aliases = [a for a in (meta.get("aliases") or []) if name_key(a) != name_key(new_name)]
            if name_key(old_name) != name_key(new_name) and not any(
                name_key(a) == name_key(old_name) for a in aliases
            ):
                aliases.append(old_name)
            meta["aliases"] = aliases
            meta["name"] = new_name
            self._check_schema(meta, None)

            if new_path == card.path:
                return self._commit(new_path, meta, body)
            self._vault.write_file(new_path, meta, body)
            (self._vault.vault_path / card.path).unlink()
            self._index.refresh(force=True)
            data = self._vault.read_file(new_path)
            return parse_card(new_path, data["metadata"], data["content"])

    def delete(self, name: str) -> str:
        with self._lock:
            card = self._resolve(name)
            (self._vault.vault_path / card.path).unlink()
            self._index.refresh(force=True)
            return card.path
