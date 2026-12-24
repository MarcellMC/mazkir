"""Move place names and aliases from data/places.json onto place cards (memory cards, step 3).

    python scripts/places_to_cards.py                        # print what would happen, write nothing
    python scripts/places_to_cards.py --write                # back up places.json, create the cards, strip the names
    python scripts/places_to_cards.py --rename "Old=New"     # a clash resolved: the card is called New

Each entry of places.json becomes a place card in 20-cards/places/, linked by `place_id` (the
entry's id). The card takes the entry's name and aliases; places.json keeps only id, kind,
coordinates, radius and map id, which never enter the vault. `home` becomes a card named "Home"
(its old JSON name stays as an alias when that is free). Pause spots get no card.

Nothing is lost:
  * a name or alias another card already holds is a clash: it is reported with the holder, and
    the entry keeps its names in places.json untouched until you resolve it (--rename, or edit);
  * an entry with no name at all is reported (`skip (no name)`) and left as it is;
  * --rename "Old=New" names the card New and keeps Old as an alias only if Old is free;
  * with --write, places.json is first copied byte for byte to places.json.bak-<YYYYMMDD-HHMMSS-us>,
    before anything is changed, whenever the run will write at all (never on a dry run, nor when
    there is nothing to do; an earlier backup is never overwritten). An entry is never deleted;
  * an entry whose names could not all be put on its card keeps them in places.json (reported,
    exit status 1);
  * a places.json with fields this script does not know is refused on --write unless
    --drop-unknown-fields is given: saving rewrites every entry with only id, name, aliases,
    kind, lat, lng, radius_m and osm (a pause entry gains name "pause", a kindless one kind null).

Run it with nothing else writing places.json: stop the live server for the minute it runs (its
trip worker and its routes also save places.json and write cards, and the places lock is per
process, so a save between this script's read and write would be lost). If the server cannot be
stopped, run it while no location is being shared and no message or tap is sent. `--write` exits
1 when an entry kept its names because its card could not take one, or when it refuses unknown
fields; a clash is not an exit-1 case: the dry run lists it and `--write` leaves it named in
places.json, so read the dry run first. A dry run always exits 0. The dry run prints `card as 'X'` when a
--rename gives a new name.

Re-running finds "has card" for what is done and writes nothing new. The dry run prints names
only, never coordinates.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # apps/vault-server

from src.config import settings  # noqa: E402
from src.services.cards import place_cards  # noqa: E402
from src.services.cards.index import CardIndex  # noqa: E402
from src.services.cards.model import name_key  # noqa: E402
from src.services.cards.store import CardStore  # noqa: E402
from src.services.fast_lane.places import (  # noqa: E402
    HOME_ID, HOME_NAME, PAUSE_KIND, attach_cards, detach_cards, places_for_write, save_places,
)
from src.services.vault_service import VaultService  # noqa: E402

KNOWN_FIELDS = {"id", "name", "aliases", "kind", "lat", "lng", "radius_m", "osm"}
LIVE = ("active", "paused")


@dataclass
class Plan:
    id: str
    action: str                       # card | has card | skip (pause) | skip (no name) | clash
    name: str = ""                    # the JSON name, as shown
    aliases: list[str] = field(default_factory=list)
    card_name: str = ""               # what the card will be called (or is)
    holder: str = ""                  # on a clash: "<card name> (<category>)"
    entry: dict | None = None         # what `ensure_card` carries onto the card
    notes: list[str] = field(default_factory=list)


def describe(plan: Plan) -> str:
    action = plan.action if plan.action != "clash" else f"clash {plan.holder}"
    if plan.action == "card" and plan.card_name and name_key(plan.card_name) != name_key(plan.name):
        action = f"card as {plan.card_name!r}"
    aliases = ", ".join(plan.aliases)
    return f"{plan.id} → {action}  {plan.name}  aliases={aliases}"


def _holder(card) -> str:
    return f"{card.name} ({card.category})"


def parse_renames(items: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        old, sep, new = item.partition("=")
        if not sep or not old.strip() or not new.strip():
            raise SystemExit(f'--rename wants "Old=New", got {item!r}')
        out[name_key(old)] = new.strip()
    return out


def _linkable(holders) -> bool:
    """A hand-made, unlinked place card of that name: `ensure_card` links it instead of creating one."""
    return (len(holders) == 1 and holders[0].category == "place" and holders[0].status in LIVE
            and place_cards.place_id_of(holders[0]) is None)


def plan_entry(e: dict, index: CardIndex, claimed: dict[str, str], renames: dict[str, str],
               used: set[str]) -> Plan:
    pid = str(e["id"])
    json_name = str(e.get("name") or "").strip()
    aliases = [str(a).strip() for a in e.get("aliases") or () if str(a).strip()]
    shown = json_name or (HOME_NAME if pid == HOME_ID else "")
    plan = Plan(pid, "card", shown, aliases)
    if e.get("kind") == PAUSE_KIND:
        plan.action = "skip (pause)"
        return plan
    linked = index.place_card(pid)
    if linked is not None:
        plan.action, plan.card_name = "has card", linked.name
        card_keys = {name_key(t) for t in (linked.name, *linked.aliases)}
        # What the next save strips from the JSON must already be on the card.
        missing = [t for t in place_cards.json_names(linked.name, e) if name_key(t) not in card_keys]
        held = [(t, index.candidates(t)) for t in missing]
        held = [(t, cs) for t, cs in held if cs]
        # A name the card cannot take stays in places.json: the entry is not stripped.
        plan.entry = {"missing": missing, "strip": bool(json_name or aliases), "keep": bool(held)}
        for t, cs in held:
            plan.notes.append(f"{t!r} is held by {_holder(cs[0])}: this entry keeps its names in places.json")
        return plan
    if not shown:
        plan.action = "skip (no name)"
        return plan

    card_name = renames.get(name_key(json_name)) if json_name else None
    if card_name:
        used.add(name_key(json_name))
    card_name = card_name or (HOME_NAME if pid == HOME_ID else shown)
    plan.card_name = card_name

    # The name the card takes (and, on a rename or home, the JSON name it keeps as an alias if free).
    holders = index.candidates(card_name)
    if name_key(card_name) in claimed:
        return _clash(plan, claimed[name_key(card_name)])
    if holders and not _linkable(holders):
        return _clash(plan, _holder(holders[0]))
    entry: dict = {"id": pid, "aliases": []}
    if json_name and name_key(json_name) != name_key(card_name):
        if not index.candidates(json_name) and name_key(json_name) not in claimed:
            entry["name"] = json_name
        else:
            plan.notes.append(f"old name {json_name!r} is held by another card: not kept as an alias")
    for alias in aliases:
        if name_key(alias) == name_key(card_name):
            continue
        taken = [c for c in index.candidates(alias) if not (_linkable(holders) and c is holders[0])]
        if name_key(alias) in claimed:
            return _clash(plan, claimed[name_key(alias)])
        if taken:
            return _clash(plan, _holder(taken[0]))
        entry["aliases"].append(alias)
    plan.entry = entry
    for text in (card_name, *entry["aliases"], *([entry["name"]] if "name" in entry else [])):
        claimed[name_key(text)] = f"{card_name} (place)"
    return plan


def _clash(plan: Plan, holder: str) -> Plan:
    plan.action, plan.holder, plan.entry = "clash", holder, None
    return plan


def plan_all(entries: list[dict], index: CardIndex, renames: dict[str, str]) -> tuple[list[Plan], set[str]]:
    claimed: dict[str, str] = {}
    used: set[str] = set()
    return [plan_entry(e, index, claimed, renames, used) for e in entries], used


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).get("places", []))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--rename", action="append", default=[], metavar="OLD=NEW",
                    help="name the card NEW for the entry now called OLD (repeatable)")
    ap.add_argument("--drop-unknown-fields", action="store_true",
                    help="--write may drop fields of places.json this script does not know (the backup keeps them)")
    ap.add_argument("--vault", type=Path, default=None, help="vault root (default: VAULT_PATH)")
    ap.add_argument("--places", type=Path, default=None, help="places.json (default: beside the events data)")
    args = ap.parse_args(argv)

    places_path = args.places or settings.events_data_path.parent / "places.json"
    vault = VaultService(args.vault or settings.vault_path, settings.vault_timezone)
    index = CardIndex(vault.vault_path, timezone=settings.vault_timezone)
    entries = _read(places_path)
    plans, used = plan_all(entries, index, parse_renames(args.rename))

    for plan in plans:
        print(describe(plan))
        for note in plan.notes:
            print(f"    note: {note}")
    for old in sorted(set(parse_renames(args.rename)) - used):
        print(f"--rename: no entry is called {old!r}")
    extra = sorted({k for e in entries for k in e} - KNOWN_FIELDS)
    if extra:
        print(f"note: fields the save does not keep: {', '.join(extra)}")
    if not args.write:
        return 0
    if extra and not args.drop_unknown_fields:
        print("refused: --write would drop those fields; nothing was written. "
              "Pass --drop-unknown-fields to go on (the backup keeps them).")
        return 1

    to_create = [p for p in plans if p.action == "card"]
    if not to_create and not any(p.action == "has card" and p.entry["strip"] and not p.entry["keep"]
                                 for p in plans):
        print("nothing to do")
        return 0
    backup = _backup(places_path)          # before any card is made or the JSON touched
    print(f"backup: {backup}")
    today = datetime.now(ZoneInfo(settings.vault_timezone)).date()
    store = CardStore(vault, index)
    attach_cards(index, store, lambda: today)
    try:
        return _write(places_path, plans, to_create)
    finally:
        detach_cards()


def _backup(places_path: Path) -> Path:
    """A byte copy next to the file; never replaces an earlier backup."""
    backup = places_path.with_name(f"{places_path.name}.bak-{datetime.now():%Y%m%d-%H%M%S-%f}")
    if backup.exists():
        raise SystemExit(f"{backup} exists: not overwriting an earlier backup")
    shutil.copyfile(places_path, backup)
    return backup


def _json_words(places_path: Path, keep: set[str], places: list) -> list:
    """The places with, for each kept id, the name and aliases the JSON had (not the card's)."""
    by_id = {str(e["id"]): e for e in _read(places_path)}
    return [replace(p, name=str(by_id[p.id].get("name") or "").strip() or p.name,
                    aliases=tuple(str(a) for a in by_id[p.id].get("aliases") or ()))
            if p.id in keep and p.id in by_id else p for p in places]


def _write(places_path: Path, plans: list[Plan], to_create: list[Plan]) -> int:
    made = 0
    keep: set[str] = set()
    with places_for_write(places_path) as places:
        for plan in plans:
            if plan.action == "has card":
                if plan.entry["keep"]:
                    keep.add(plan.id)
                    continue
                for alias in plan.entry["missing"]:       # a hand-linked card: keep what the JSON held
                    try:
                        place_cards.add_alias(plan.id, alias)
                    except Exception as e:
                        keep.add(plan.id)
                        print(f"{plan.id}: could not put {alias!r} on its card, so this entry keeps its names "
                              f"in places.json ({type(e).__name__}: {e})")
                continue
            if plan.action != "card":
                continue
            card = place_cards.ensure_card(plan.card_name, plan.id, plan.entry)
            if card is None:
                plan.action = "clash"
                print(f"{plan.id} → not migrated, names kept in places.json  {plan.card_name}")
            else:
                made += 1
                print(f"{plan.id} → card {card.name}")
        # Only names of entries that now have a card are stripped; `drop=()` deletes nothing.
        save_places(places_path, _json_words(places_path, keep, places), drop=(), keep_named=keep)
    left = sum(p.action in ("clash", "skip (no name)") for p in plans) + len(keep)
    print(f"wrote {made} cards, left {left} entries named in {places_path.name}")
    return 1 if keep else 0


if __name__ == "__main__":
    raise SystemExit(main())
