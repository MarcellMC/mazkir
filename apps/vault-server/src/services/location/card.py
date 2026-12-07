"""The trip card: data for a stop's lettered places (trip card spec §5.3, §6)."""

from __future__ import annotations

from src.services.location.map_lookup import map_near

LETTERS = "ABCDE"


def near_places(deps, stop) -> list[tuple[str, str, float, float]]:
    """(letter, label, lat, lng) for the named map places around a stop, at most five, in map order.

    The same list lettered the map's pins and the card's name buttons, so the two agree.
    """
    mapped = map_near(deps.map_index, stop.lat, stop.lng, 20, radius_m=90)
    named = [p for p in mapped if getattr(p, "group", None) == "place" and p.name
             and p.lat is not None and p.lng is not None]
    return [(LETTERS[i], p.name, p.lat, p.lng) for i, p in enumerate(named[:5])]
