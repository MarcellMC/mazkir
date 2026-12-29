"""Memory card tool handlers: read_card, create_card, update_card, delete_card.

Free functions returning the normalized {ok, data|error, _items} shape.
AgentService delegates by binding the index / store as the first argument.
`CardWriteError` carries a stable error code and maps straight to `err`.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import logging
from pathlib import Path
from typing import Any

from src.services.cards.facts import card_facts, linked_block_count
from src.services.cards.index import CardIndex
from src.services import tag_questions
from src.services.cards.store import CardStore, CardWriteError
from src.services.tool_response import ErrorCode, err, ok

logger = logging.getLogger(__name__)

# A list field handed over as one string would be stored as its characters.
_LIST_FIELDS = ("aliases", "tags")


def _json_safe(value: Any) -> Any:
    """Frontmatter dates arrive as date objects; the tool result must be plain JSON."""
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _string_lists(fields: Any) -> dict | None:
    """SCHEMA_INVALID response when `aliases` or `tags` is a bare string, else None."""
    if not isinstance(fields, dict):
        return None
    for key in _LIST_FIELDS:
        if isinstance(fields.get(key), str):
            return err(ErrorCode.SCHEMA_INVALID, f"{key} must be a list")
    return None


def read_card(index: CardIndex, events: Any, vault: Any, params: dict, today: dt.date) -> dict:
    name = params["name"]
    found = index.candidates(name)
    if not found:
        message = f"No card named {name!r}."
        near = index.suggestions(name)
        if near:
            message += f" Did you mean: {', '.join(c.name for c in near)}?"
        return err(ErrorCode.PATH_NOT_FOUND, message)
    if len(found) > 1:
        return err(
            ErrorCode.AMBIGUOUS_MATCH,
            f"{name!r} matches more than one card: {', '.join(c.name for c in found)}.",
        )
    card = found[0]

    parent = None
    for target in card.links.get("belongs_to", ()):
        parent_card = index.get(target)
        if parent_card is not None:
            parent = index.index_line(parent_card)
            break

    data = {
        "name": card.name,
        "category": card.category,
        "status": card.status,
        "path": card.path,
        "fields": _json_safe({k: v for k, v in card.meta.items() if k != "type"}),
        "body": card.body,
        "guessed": list(card.meta.get("inferred") or []),
        "belongs_to": parent,
        "belonging": [c.name for c in index.belonging_to(card.name) if c.status != "retired"],
        "linked_from": [{"field": f, "name": c.name} for f, c in index.linked_from(card.name)],
        "facts": _json_safe(dataclasses.asdict(card_facts(card, index, events, vault, today))),
    }
    return ok(data)


def _sorted_tags(fields: dict, tag_list: Any, message: str | None, keep=()) -> tuple[dict, list]:
    """`fields` with its `tags` through the owner's tag list (tags spec §5), and the questions
    to ask once the card's path is known. `keep`: the card's tags now."""
    if not isinstance(fields.get("tags"), list):
        return fields, []
    write, asks = tag_questions.sort_tags(fields["tags"], tag_list=tag_list, message=message, keep=keep)
    tag_questions.place(write, tag_list)   # on an item this turn (ruling R12)
    return {**fields, "tags": write}, asks


def create_card(store: CardStore, params: dict, today: dt.date, places_path: Path | None = None,
                *, tag_list: Any = None, message: str | None = None) -> dict:
    """A new card. A place card also gets its place in `places.json` (`places_path`), whose id it is linked to.

    The card is written first, so a refused field or a name another card holds
    writes nothing. With no places file, or place cards not attached, a place
    card is written alone, with no `place_id`; learning the place links it later.
    Its tags go through the owner's tag list; `message` is the owner's message.
    """
    fields = params.get("fields") or {}
    bad = _string_lists(fields)
    if bad:
        return bad
    fields, asks = _sorted_tags(fields, tag_list, message)
    try:
        card = store.create(
            params["category"], params["name"], fields, params.get("body") or "", today=today
        )
    except CardWriteError as e:
        return err(e.code, e.message)
    asks = tag_questions.ask(asks, tag_list=tag_list, item_ref={"kind": "file", "path": card.path})
    if card.category == "place" and places_path is not None:
        _give_place_an_entry(card, places_path)
    data = {"name": card.name, "path": card.path}
    if "tags" in fields:
        data.update(tag_questions.tag_report(card.tags, asks))
    return ok(data, items=[card.path])


def _give_place_an_entry(card: Any, places_path: Path) -> None:
    """The place for a new place card (`places.place_for_card`): linked to its id, which is Mazkir's."""
    from src.services.fast_lane import places as places_mod

    try:
        places_mod.place_for_card(places_path, card.name)
    except Exception as e:  # the card is written; its place gets an entry when it is first learned
        logger.warning("Place card %s has no entry in places.json yet: %s", card.path, type(e).__name__)


def update_card(store: CardStore, params: dict, today: dt.date,
                *, tag_list: Any = None, message: str | None = None, current_tags=()) -> dict:
    """`current_tags`: the card's tags now, kept as they are if sent back."""
    fields = params.get("fields") or {}
    unset = params.get("unset") or []
    body = params.get("body")
    history = params.get("history")
    new_name = params.get("new_name")
    bad = _string_lists(fields)
    if bad:
        return bad
    if not (fields or unset or body or history or new_name):
        return err(ErrorCode.SCHEMA_INVALID, "Nothing to change: pass fields, unset, body, history or new_name.")
    fields, asks = _sorted_tags(fields, tag_list, message, current_tags)

    changed = [*fields, *unset]
    if body or history:
        changed.append("body")
    try:
        card = None
        if fields or unset or body or history:
            card = store.update(
                params["name"], set_fields=fields, unset=unset,
                append_body=body, history=history, today=today,
            )
        if new_name:
            card = store.rename(card.name if card else params["name"], new_name, today=today)
            changed.append("name")
    except CardWriteError as e:
        return err(e.code, e.message)
    asks = tag_questions.ask(asks, tag_list=tag_list, item_ref={"kind": "file", "path": card.path})
    data = {"name": card.name, "path": card.path, "changed": changed}
    if "tags" in fields:
        data.update(tag_questions.tag_report(card.tags, asks))
    return ok(data, items=[card.path])


def delete_card(store: CardStore, params: dict) -> dict:
    name = params["name"]
    try:
        path = store.delete(name)
    except CardWriteError as e:
        return err(e.code, e.message)
    return ok({"name": name, "path": path}, items=[path])


def preview_delete_card(params: dict, ctx: Any) -> str:
    """Confirmation text; `ctx` is the confirmation context dict or the AgentService."""
    name = params.get("name", "?")
    index = ctx.get("cards") if isinstance(ctx, dict) else getattr(ctx, "cards", None)
    card = index.get(name) if index is not None else None
    if card is None:
        return f"Would delete card: **{name}**"
    text = f"Would delete card: **{card.name}** ({card.category})"
    linking = list(dict.fromkeys(c.name for _field, c in index.linked_from(card.name)))
    blocks = _ledger_block_count(card, index, ctx)
    sources = []
    if blocks:
        sources.append(f"{blocks} ledger block{'' if blocks == 1 else 's'}")
    sources.extend(linking)
    if sources:
        text += (
            f"\nStill linked from: {', '.join(sources)}. "
            "Those links will point at nothing; retiring keeps them working."
        )
    return text


def _ledger_block_count(card: Any, index: CardIndex, ctx: Any) -> int:
    """Ledger blocks linking to the card, from the same window `card_facts` scans."""
    get = ctx.get if isinstance(ctx, dict) else lambda key, default=None: getattr(ctx, key, default)
    events, vault = get("events"), get("vault")
    tz = getattr(vault, "tz", None)
    today = dt.datetime.now(tz).date() if tz is not None else dt.date.today()
    return linked_block_count(card, index, events, today)
