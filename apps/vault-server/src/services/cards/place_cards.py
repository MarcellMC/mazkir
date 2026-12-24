"""Place cards: the words of a place (memory cards spec §6, step 3).

A place's name and aliases live on a place card whose `place_id` is its id in
`data/places.json`; the JSON keeps only the id, kind, coordinates, radius and
map id, which never enter the vault. `fast_lane.places` is the only caller that
reads through here, and every function is a no-op returning None until
`attach` is called at startup.

The attachment is one immutable object behind one module global: `attach`
and `detach` rebind it in a single assignment, and every function reads it
once into a local, so a request thread and the trip worker never see half of
one. Card writes are serialised by the store's own lock.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from .index import CardIndex
from .model import Card, name_key, normal_place_id
from .store import CardStore

logger = logging.getLogger(__name__)

_LIVE = ("active", "paused")


@dataclass(frozen=True)
class Attached:
    index: CardIndex
    store: CardStore
    today: Callable[[], date]
    # Ids of unnamed entries already logged, so a read on every point logs each once.
    orphans_logged: set[str] = field(default_factory=set)


_attached: Attached | None = None


def attach(index: CardIndex, store: CardStore, today: Callable[[], date]) -> None:
    global _attached
    _attached = Attached(index, store, today)


def detach() -> None:
    global _attached
    _attached = None


def attached() -> Attached | None:
    return _attached


def place_id_of(card: Card) -> str | None:
    return normal_place_id(card.meta.get("place_id"))


def linked_cards(att: Attached) -> dict[str, Card]:
    """Active and paused place cards by `place_id`; the first by path wins, as in `CardIndex.place_card`."""
    out: dict[str, Card] = {}
    for card in att.index.place_cards():
        pid = place_id_of(card)
        if pid is not None:
            out.setdefault(pid, card)
    return out


def _card(place_id: str) -> tuple[Attached, Card] | tuple[None, None]:
    att = _attached
    if att is None:
        return None, None
    card = att.index.place_card(place_id)
    return (att, card) if card is not None else (None, None)


def card_for(place_id: str) -> Card | None:
    """The active or paused place card linked to `place_id`; None when there is none or cards are off."""
    return _card(place_id)[1]


def json_names(name: str, entry: dict | None) -> list[str]:
    """What an uncarded `places.json` entry would lose once a card named `name` supplies its words.

    Its JSON name when it differs from `name`, then its JSON aliases; each once,
    none equal to `name`. A pause entry names nothing and carries nothing.
    """
    if not entry or entry.get("kind") == "pause":
        return []
    out: list[str] = []
    seen = {name_key(name)}
    for text in (entry.get("name"), *(entry.get("aliases") or ())):
        text = str(text or "").strip()
        if text and name_key(text) not in seen:
            seen.add(name_key(text))
            out.append(text)
    return out


def ensure_card(name: str, place_id: str, entry: dict | None = None) -> Card | None:
    """The place card for `place_id`: the one already linked, a hand-made one of this name, or a new one.

    `entry` is the place's raw `places.json` entry when it has one. Linking it
    to a card means the next save strips its JSON name and aliases, so they are
    put on the card first, in the same write that links it (`json_names`): the
    JSON name, when it differs, as an alias. Every path that links a card to an
    existing entry passes it here, the migration included.

    None, with a warning, when the name (or one carried) belongs to another
    card (a person "Sam", a retired place) or the card cannot be written: the
    caller then keeps the names in `places.json`, so a place never loses one.
    """
    att = _attached
    if att is None:
        return None
    name = (name or "").strip()
    try:
        linked = att.index.place_card(place_id)
        if linked is not None:
            return linked
        carry = json_names(name, entry)
        holders = att.index.candidates(name)
        if not holders:
            fields = {"aliases": carry} if carry else {}
            return att.store.create("place", name, fields, f"# {name}\n", today=att.today(),
                                    system_fields={"place_id": place_id})
        mine = holders[0]
        if (len(holders) == 1 and mine.category == "place" and mine.status in _LIVE
                and place_id_of(mine) is None):
            had = {name_key(t) for t in (mine.name, *mine.aliases)}
            new = [t for t in carry if name_key(t) not in had]
            fields = {"aliases": [*mine.aliases, *new]} if new else {}
            return att.store.update(mine.name, set_fields=fields, system_fields={"place_id": place_id},
                                    today=att.today())
        held = ", ".join(f"{c.name!r} ({c.category}, {c.status})" for c in holders)
        logger.warning("Place %r keeps its name in places.json: the name belongs to the card %s", name, held)
    except Exception as e:  # a card that cannot be written must never cost the place its name
        logger.warning("Place %r keeps its name in places.json: no place card (%s: %s)",
                       name, type(e).__name__, e)
    return None


def rename(place_id: str, new_name: str) -> None:
    """The card takes the new name; `CardStore.rename` keeps the old one as an alias."""
    att, card = _card(place_id)
    if card is None:
        return None
    att.store.rename(card.name, new_name, today=att.today())
    return None


def add_alias(place_id: str, alias: str) -> None:
    att, card = _card(place_id)
    alias = (alias or "").strip()
    if card is None or not alias:
        return None
    if name_key(alias) in {name_key(t) for t in (card.name, *card.aliases)}:
        return None
    att.store.update(card.name, set_fields={"aliases": [*card.aliases, alias]}, today=att.today())
    return None


def retire(place_id: str) -> None:
    """A place forgotten: its card ends with `status: retired`, the old status kept in History."""
    att, card = _card(place_id)
    if card is None:
        return None
    att.store.update(card.name, set_fields={"status": "retired"},
                     history=f"status was {card.status}; the place was forgotten", today=att.today())
    return None


def _as_created(card: Card) -> bool:
    """Still exactly what `ensure_card` writes: no words added since, by the owner or the agent.

    The store stamps `created`; a card made by hand in Obsidian usually has none.
    """
    added = any(card.meta.get(k) for k in ("aliases", "tags", "people", "belongs_to", "inferred"))
    return (not added and card.status == "active" and bool(card.meta.get("created"))
            and card.body.strip() in ("", f"# {card.name}"))


def delete_created(place_id: str) -> None:
    """Undo of a place Mazkir just created: delete its card.

    A card with anything added since (an alias, a body, a rename) or a
    hand-made card the place was linked to is left alone; it reads as a known
    place with no coordinates again.
    """
    att, card = _card(place_id)
    if card is None:
        return None
    if not _as_created(card):
        logger.info("Kept the place card %s on undo: it has been edited or was made by hand", card.path)
        return None
    att.store.delete(card.name)
    return None
