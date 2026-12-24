"""Fixing a place of the user's (repair spec §7.5): forget, move, rename, add an alias.

With place cards (memory cards step 3) the words are the card's: a rename or
an alias goes on the card, and forgetting a place drops its entry from
`places.json`, then retires its card. Moving it touches only the JSON, which
holds the coordinates. A place with no card yet (before the migration) is
edited in the JSON, as before.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from src.services.cards import place_cards
from src.services.cards.model import name_key
from src.services.fast_lane.places import (
    PAUSE_KIND,
    add_place,
    places_for_write,
    save_places,
)
from src.services.geo import haversine_m
from src.services.location.edits import trip_of

OPS = ("forget", "move_to", "rename", "add_alias")
_PROTECTED = ("home",)


def _m(metres: float) -> int:
    return int(round(metres / 10) * 10)


def _find(places, pid: str | None):
    return next((p for p in places if p.id == pid and p.id not in _PROTECTED and p.kind != PAUSE_KIND), None)


def edit_place(deps, handles, chat_id: int, ref: str, op: str, value: str | None = None) -> dict[str, Any]:
    """Act on a place of the user's (`place:<id>`). KeyError("search again") for one that is not.

    A card's refusal (a name another card holds) is raised as `CardWriteError`
    with no change to the place's names. A hand-made card with no entry has
    already been given one by then, as learning the place would give it.
    """
    if op not in OPS:
        raise ValueError(f"unknown op {op!r}")
    pid = ref[len("place:"):] if ref.startswith("place:") else None
    path = deps.places_path
    with places_for_write(path) as places:
        place = _find(places, pid)
        if place is None:
            raise KeyError("search again")
        out: dict[str, Any] = {"ref": ref, "op": op, "label": place.name}
        if op != "forget":
            if not (value or "").strip():
                raise ValueError(f"{op} needs a value")
            value = value.strip()
        stop = None
        if op == "move_to":
            trip_id, _, stop_id = value.partition(":")
            rec = deps.records.get(trip_id)
            stop = trip_of(rec).stop(stop_id) if rec is not None else None
            if stop is None:
                raise KeyError("search again")

        if place.card_only:
            # A hand-made place card with no `place_id` cannot be reached by
            # its id: give it an entry first, which links the card to it.
            place = add_place(path, place.name)
            if place.id != pid:
                raise KeyError("search again")
            places = [place if p.id == pid else p for p in places]
        carded = place_cards.card_for(place.id) is not None

        if op == "forget":
            # The JSON first: a crash before the card is retired leaves a card
            # pointing at nothing, never an entry with no name.
            save_places(path, [p for p in places if p.id != place.id], drop={place.id})
            if carded:
                place_cards.retire(place.id)
            return out
        if op == "rename":
            out["label"] = value
            if carded:
                place_cards.rename(place.id, value)
                return out
            updated = replace(place, name=value)
        elif op == "add_alias":
            if carded:
                place_cards.add_alias(place.id, value)
                card = place_cards.card_for(place.id)
                out["aliases"] = list(card.aliases if card is not None else place.aliases)
                return out
            known = {name_key(t) for t in (place.name, *place.aliases)}
            updated = place if name_key(value) in known else replace(place, aliases=(*place.aliases, value))
            out["aliases"] = list(updated.aliases)
        else:
            if place.lat is not None and place.lng is not None:
                out["moved_m"] = _m(haversine_m(place.lat, place.lng, stop.lat, stop.lng))
            updated = replace(place, lat=stop.lat, lng=stop.lng)
        save_places(path, [updated if p.id == place.id else p for p in places], drop=())
        return out
