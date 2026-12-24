"""Places you name, so a block can say where it happened (fast-lane spec §7.3).

`data/places.json`, gitignored:

    {"places": [{"id": "gym", "name": "Gym", "aliases": ["the gym"], "kind": "sport"}]}

A known place puts `place_id` on the block; an unknown one is kept as
`place_text`, and the receipt offers to add it.

Location trips (docs/specs/2026-11-10-location-trips-design.md §7) give a
place optional coordinates and a radius, learned from your answers. This file
is gitignored and stays on this machine: coordinates never go into the vault.
Two kinds are special: `home`, found from where you spend nights, and
`pause`, a spot you called "just a pause", which names nothing and is never
matched by name.

Memory cards step 3: with a card index attached (`attach_cards`, at startup),
a place's name and aliases come from its place card (`place_id` = the entry's
id) and the JSON keeps only id, kind, coordinates, radius and map id. An entry
with no card keeps the JSON name it has (before the migration); one with no
name either is unnamed, left out of every read and never deleted. A place card
with no entry is a place known by name, with no coordinates.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Iterator

from src.services.cards import place_cards
from src.services.geo import haversine_m

if TYPE_CHECKING:
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore

logger = logging.getLogger(__name__)

_LEADING = re.compile(r"^(?:at|the|in|to|в|на)\s+")

PLACE_RADIUS_CAP_M = 150.0
NEW_PLACE_RADIUS_M = 60.0
HOME_RADIUS_M = 40.0
PAUSE_KIND = "pause"
HOME_ID = "home"
HOME_NAME = "Home"

# One writer at a time for this module's read-modify-writes of places.json
# (the trip worker and request threads both learn places).
_write_lock = threading.RLock()


@dataclass(frozen=True)
class Place:
    id: str
    name: str
    aliases: tuple[str, ...] = ()
    kind: str | None = None
    lat: float | None = None
    lng: float | None = None
    radius_m: float | None = None
    osm: str | None = None           # the OpenStreetMap entry this place was picked from (map spec §5.5)
    # A place card with no entry in places.json yet: known by name, no coordinates.
    card_only: bool = field(default=False, compare=False, repr=False)


def _norm(text: str) -> str:
    text = re.sub(r"\s+", " ", text.strip().casefold())
    while (stripped := _LEADING.sub("", text)) != text:   # "at the gym" → "gym"
        text = stripped
    return text


def slug(name: str) -> str:
    return re.sub(r"[^\w]+", "-", name.strip().casefold()).strip("-") or "place"


def attach_cards(index: CardIndex, store: CardStore, today: Callable[[], dt.date]) -> None:
    """From now on a place's name and aliases come from its place card."""
    place_cards.attach(index, store, today)


def detach_cards() -> None:
    place_cards.detach()


def cards_attached() -> bool:
    return place_cards.attached() is not None


def _raw_entries(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return list(raw.get("places", []))


def _place(e: dict, name: str, aliases) -> Place:
    return Place(str(e["id"]), name, tuple(str(a) for a in aliases or ()), e.get("kind"),
                 _float(e.get("lat")), _float(e.get("lng")), _float(e.get("radius_m")), e.get("osm"))


def _json_name(e: dict) -> str:
    return str(e.get("name") or "").strip()


def load_places(path: Path) -> list[Place]:
    entries = _raw_entries(path)
    att = place_cards.attached()
    if att is not None:
        try:
            return _load_with_cards(att, entries)
        except Exception as e:  # the card layer failing must not take places down
            logger.warning("Place cards unreadable, using names from places.json: %s", type(e).__name__)
    return _load_plain(entries)


def _load_plain(entries: list[dict]) -> list[Place]:
    # An entry with no name exists only after the migration: a script reading
    # without cards still gets its coordinates, under its id.
    return [_place(e, _json_name(e) or (HOME_NAME if str(e["id"]) == HOME_ID else str(e["id"])),
                   e.get("aliases")) for e in entries]


def _load_for_write(path: Path) -> list[Place]:
    """The read of a read-modify-write: a card-layer error propagates and nothing is written.

    `load_places`' fallback names an entry by its id, which a save would then
    write into the JSON as a matchable name.
    """
    entries = _raw_entries(path)
    att = place_cards.attached()
    return _load_with_cards(att, entries) if att is not None else _load_plain(entries)


@contextmanager
def places_for_write(path: Path) -> Iterator[list[Place]]:
    """A read-modify-write from outside this module: the places, read under the write lock.

    Hold it across the `save_places` and any card change that goes with it
    (lock order: places, then the card store), so the trip worker and a
    request never interleave. As in this module's own writers, a card-layer
    error during the read propagates and nothing is written.
    """
    with _write_lock:
        yield _load_for_write(path)


def _load_with_cards(att, entries: list[dict]) -> list[Place]:
    linked = place_cards.linked_cards(att)
    out: list[Place] = []
    for e in entries:
        pid = str(e["id"])
        card = linked.get(pid) if e.get("kind") != PAUSE_KIND else None
        if card is not None:
            out.append(_place(e, card.name, card.aliases))
        elif e.get("kind") == PAUSE_KIND or _json_name(e):
            out.append(_place(e, _json_name(e) or "pause", e.get("aliases")))
        elif pid == HOME_ID:
            out.append(_place(e, HOME_NAME, e.get("aliases")))
        elif pid not in att.orphans_logged:
            att.orphans_logged.add(pid)
            logger.warning("places.json entry %r has no name and no place card: left unnamed", pid)
    entry_ids = {str(e["id"]) for e in entries}
    taken = set(entry_ids)
    for card in att.index.place_cards():
        pid = place_cards.place_id_of(card)
        if card.status != "active" or (pid is not None and pid in entry_ids):
            continue                                   # read above from its entry (or another card won it)
        # A card whose place_id matches no entry keeps that id, so learning it links nothing new.
        new_id = pid if pid is not None and pid not in taken else _unique_id(card.name, taken)
        taken.add(new_id)
        out.append(Place(new_id, card.name, card.aliases, card_only=True))
    return out


def _float(value) -> float | None:
    return float(value) if value is not None else None


def _entry(p: Place, named: bool = True) -> dict:
    out = ({"id": p.id, "name": p.name, "aliases": list(p.aliases), "kind": p.kind} if named
           else {"id": p.id, "kind": p.kind})
    # Only when known: an entry the fast lane wrote stays exactly as it was.
    for key in ("lat", "lng", "radius_m", "osm"):
        if getattr(p, key) is not None:
            out[key] = getattr(p, key)
    return out


def _write(path: Path, entries: list[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"places": entries}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def save_places(path: Path, places: list[Place], *, drop: Iterable[str] | None = None,
                keep_named: Iterable[str] = ()) -> None:
    """Write `places`. With `drop`, every entry in the file that is neither passed nor dropped is kept.

    `drop` makes deletion explicit: an entry is removed only because its id is
    named, never because a read of the cards left it out (a card file caught
    mid-write reads as missing). This module's writers always pass it. Without
    it (the callers still moving to it) an entry not passed is deleted, except
    one that is unnamed now. `keep_named` lists ids whose JSON name and aliases
    stay even though a card is linked (the migration, when a card could not take
    all of them).
    """
    with _write_lock:
        att = place_cards.attached()
        raw = _raw_entries(path)
        if att is None:
            written, linked = [_entry(p) for p in places], None
        else:
            written, linked = _entries_with_cards(att, places, set(keep_named))
        passed = {p.id for p in places}
        if drop is not None:
            dropped = set(drop)
            kept = [e for e in raw if str(e["id"]) not in passed and str(e["id"]) not in dropped]
        elif linked is not None:
            # An entry no read returns (no name, no card) is never dropped because of that.
            kept = [e for e in raw if str(e["id"]) not in passed and _unnamed(e, linked)]
        else:
            kept = []
        _write(path, [*written, *kept])


def _unnamed(e: dict, linked: dict) -> bool:
    pid = str(e["id"])
    return e.get("kind") != PAUSE_KIND and pid != HOME_ID and not _json_name(e) and pid not in linked


def _entries_with_cards(att, places: list[Place], keep_named: set[str] = frozenset()) -> tuple[list[dict], dict]:
    """Names only for entries with no card; card-only places without coordinates skipped."""
    # A card-only place with no coordinates has nothing for the JSON; one that
    # gained them becomes an entry, and its card learns the place_id first.
    places = [p for p in places if not p.card_only or (p.lat is not None and p.lng is not None)]
    for p in places:
        if p.card_only:
            place_cards.ensure_card(p.name, p.id)
    linked = place_cards.linked_cards(att)
    return [_entry(p, named=p.kind == PAUSE_KIND or p.id not in linked or p.id in keep_named) for p in places], linked


def match_place(text: str | None, places: list[Place]) -> Place | None:
    """The place `text` names, by its name or an alias, ignoring case and "at the"."""
    if not text:
        return None
    wanted = _norm(text)
    named = [p for p in places if p.kind != PAUSE_KIND]
    # An exact name beats an alias whatever the file order: "Dog park" is the place called that,
    # not an older place that lists it as an alias.
    for place in named:
        if _norm(place.name) == wanted:
            return place
    for place in named:
        if wanted in {_norm(a) for a in place.aliases}:
            return place
    return None


def _unique_id(name: str, taken: set[str]) -> str:
    base = candidate = slug(name)
    n = 2
    while candidate in taken:
        candidate, n = f"{base}-{n}", n + 1
    return candidate


def _taken(path: Path, places: list[Place]) -> set[str]:
    """Every id in use, including entries no read returns: a new place never takes an unnamed one's id."""
    return {p.id for p in places} | {str(e["id"]) for e in _raw_entries(path)}


def add_place(path: Path, name: str, kind: str | None = None) -> Place:
    """Add `name` as a place, or return the one it already names."""
    with _write_lock:
        places = _load_for_write(path)
        existing = match_place(name, places)
        if existing is not None and not existing.card_only:
            return existing
        if existing is not None:
            return _give_entry(path, places, existing)
        place = Place(_unique_id(name, _taken(path, places)), name.strip(), (), kind)
        place_cards.ensure_card(place.name, place.id)
        save_places(path, [*places, place], drop=())
        return place


def _give_entry(path: Path, places: list[Place], card_only: Place) -> Place:
    """A place card with no entry gets one under its own id, and is linked to it. Under the write lock."""
    place_cards.ensure_card(card_only.name, card_only.id)    # no entry has this id: nothing to carry
    place = replace(card_only, card_only=False)
    save_places(path, [place if p.id == card_only.id else p for p in places], drop=())
    return place


def _raw_entry(path: Path, place_id: str) -> dict | None:
    return next((e for e in _raw_entries(path) if str(e["id"]) == place_id), None)


def place_for_card(path: Path, name: str) -> Place | None:
    """Give a new place card (no `place_id`) its place: the entry of the same name, else a new one.

    Only an exact name links an existing entry (normalised as `match_place`
    does, against the entry's name, never its aliases): "Dog park" is not "Dog
    park Electra" because the latter has the alias "dog park". The entry's
    JSON name and aliases go onto the card before the link (`ensure_card`), so
    the save that then strips them from the JSON loses nothing. Otherwise the
    card gets an entry of its own, under its own id. None when cards are not
    attached or the card is not found.
    """
    with _write_lock:
        att = place_cards.attached()
        if att is None:
            return None
        places = _load_for_write(path)
        linked = place_cards.linked_cards(att)
        want = _norm(name)
        same = next((p for p in places if not p.card_only and p.kind != PAUSE_KIND and p.id not in linked
                     and _norm(p.name) == want), None)
        if same is not None:
            place_cards.ensure_card(name, same.id, _raw_entry(path, same.id))
            return same
        mine = next((p for p in places if p.card_only and _norm(p.name) == want), None)
        return _give_entry(path, places, mine) if mine is not None else None


def nearest(lat: float, lng: float, places: list[Place]) -> Place | None:
    """The place whose radius contains this point, closest centre first."""
    best: tuple[float, Place] | None = None
    for place in places:
        if place.lat is None or place.lng is None:
            continue
        d = haversine_m(lat, lng, place.lat, place.lng)
        if d <= (place.radius_m or NEW_PLACE_RADIUS_M) and (best is None or d < best[0]):
            best = (d, place)
    return best[1] if best else None


def learn_place(path: Path, name: str, lat: float, lng: float, spread_m: float,
                osm: str | None = None) -> tuple[Place, bool]:
    """Give `name` this stop's centre (spec §7). Returns the place and whether it conflicts.

    A new name becomes a place; a named place without coordinates gains them.
    A place whose centre is farther than its radius is a conflict ("is this a
    different Alex's?") and nothing changes. Otherwise its radius grows to
    cover what was seen, up to the cap.
    """
    with _write_lock:
        return _learn_place(path, name, lat, lng, spread_m, osm)


def _learn_place(path: Path, name: str, lat: float, lng: float, spread_m: float,
                 osm: str | None) -> tuple[Place, bool]:
    places = _load_for_write(path)
    existing = match_place(name, places)
    if existing is None:
        radius = min(max(NEW_PLACE_RADIUS_M, spread_m), PLACE_RADIUS_CAP_M)
        place = Place(_unique_id(name, _taken(path, places)), name.strip(), (), None, lat, lng, radius, osm)
        place_cards.ensure_card(place.name, place.id)
        save_places(path, [*places, place], drop=())
        return place, False
    if existing.lat is None or existing.lng is None:
        # A place card with no entry gains one here; saving links the card (`place_id`).
        radius = min(max(NEW_PLACE_RADIUS_M, spread_m), PLACE_RADIUS_CAP_M)
        updated = replace(existing, lat=lat, lng=lng, radius_m=radius, osm=existing.osm or osm)
    else:
        distance = haversine_m(lat, lng, existing.lat, existing.lng)
        radius = existing.radius_m or NEW_PLACE_RADIUS_M
        if distance > radius:
            return existing, True
        updated = replace(existing, radius_m=min(max(radius, distance + spread_m), PLACE_RADIUS_CAP_M),
                          osm=existing.osm or osm)
    save_places(path, [updated if p.id == existing.id else p for p in places], drop=())
    return replace(updated, card_only=False), False


def add_pause_spot(path: Path, lat: float, lng: float, spread_m: float) -> Place:
    """A spot you called "just a pause": its stops are left unnamed, with no question."""
    with _write_lock:
        places = _load_for_write(path)
        taken = _taken(path, places)
        n = 1
        while f"pause-{n}" in taken:
            n += 1
        radius = min(max(NEW_PLACE_RADIUS_M, spread_m), PLACE_RADIUS_CAP_M)
        spot = Place(f"pause-{n}", "pause", (), PAUSE_KIND, lat, lng, radius)
        save_places(path, [*places, spot], drop=())     # a pause spot names nothing: no card
        return spot


def set_home(path: Path, lat: float, lng: float) -> Place:
    """Write home (id `home`, 40 m), replacing any earlier one."""
    with _write_lock:
        places = [p for p in _load_for_write(path) if p.id != HOME_ID]
        old = _raw_entry(path, HOME_ID)
        # The card home already has, else a new one, carrying what the old entry called it.
        place_cards.ensure_card(HOME_NAME, HOME_ID, old)
        aliases = tuple(str(a) for a in (old or {}).get("aliases") or ())
        home = Place(HOME_ID, HOME_NAME, aliases, "home", lat, lng, HOME_RADIUS_M)
        save_places(path, [*places, home], drop={HOME_ID})
        return home


def bootstrap_places(events, today: dt.date, days: int = 120, min_visits: int = 2) -> list[Place]:
    """Candidate places: location names already in the ledger, on `min_visits` blocks or more."""
    counts: Counter[str] = Counter()
    shown: dict[str, str] = {}
    for k in range(days):
        for e in events.get_events((today - dt.timedelta(days=k)).isoformat()):
            name = str((e.get("location") or {}).get("name") or "").strip()
            if name:
                counts[_norm(name)] += 1
                shown.setdefault(_norm(name), name)
    out: list[Place] = []
    for key, n in counts.most_common():
        if n >= min_visits:
            out.append(Place(_unique_id(shown[key], {p.id for p in out}), shown[key]))
    return out
