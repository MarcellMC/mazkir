"""Memory cards step 3, task 2: a place's name and aliases live on its place card.

`places.json` keeps the id, kind, coordinates, radius and map id; the card holds
the words. Every place here is made up, and so are the coordinates.
"""
from __future__ import annotations

import json
import logging
from datetime import date
from types import SimpleNamespace

import frontmatter
import pytest

from src.services.cards import place_cards
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.fast_lane.places import (
    PAUSE_KIND, Place, add_pause_spot, add_place, attach_cards, cards_attached, detach_cards, learn_place,
    load_places, match_place, save_places, set_home, slug,
)
from src.services.vault_service import VaultService

TODAY = date(2026, 12, 24)
LAT, LNG = 10.123456, 20.654321
LAT2, LNG2 = 11.987654, 21.345678
CAFE = slug("Corner Café")          # the id a new "Corner Café" gets


def attached_cards(tmp_path) -> SimpleNamespace:
    """A card vault under `tmp_path`, attached to the places module (conftest detaches after each test)."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    vault = VaultService(root, "Asia/Jerusalem")
    index = CardIndex(root, timezone="Asia/Jerusalem")
    store = CardStore(vault, index)
    attach_cards(index, store, lambda: TODAY)
    return SimpleNamespace(vault=vault, index=index, store=store, root=root / "20-cards",
                           path=tmp_path / "places.json")


@pytest.fixture
def cards(tmp_path):
    yield attached_cards(tmp_path)
    detach_cards()


def raw(path) -> dict[str, dict]:
    return {e["id"]: e for e in json.loads(path.read_text(encoding="utf-8"))["places"]}


def write_raw(path, *entries) -> None:
    path.write_text(json.dumps({"places": list(entries)}), encoding="utf-8")


def place_card_files(c) -> list[str]:
    folder = c.root / "places"
    return sorted(p.name for p in folder.glob("*.md")) if folder.is_dir() else []


def meta_of(c, name) -> dict:
    return frontmatter.load(c.root / "places" / f"{name}.md").metadata


def hand_made_place(c, name, **extra) -> None:
    c.vault.write_file(f"20-cards/places/{name}.md",
                       {"type": "card", "category": "place", "name": name, "status": "active", **extra},
                       f"# {name}\n")


# -- reading ----------------------------------------------------------------


def test_names_come_from_the_card(cards):
    write_raw(cards.path, {"id": "corner-cafe", "kind": None, "lat": LAT, "lng": LNG, "radius_m": 60})
    cards.store.create("place", "Corner Café", {"aliases": ["the café"]}, today=TODAY,
                       system_fields={"place_id": "corner-cafe"})
    places = load_places(cards.path)
    assert [(p.id, p.name, p.aliases, p.lat) for p in places] == [
        ("corner-cafe", "Corner Café", ("the café",), LAT)]
    assert match_place("at the café", places).id == "corner-cafe"


def test_entry_without_a_card_keeps_its_json_name(cards):
    # The server restarted on the new code before the migration ran.
    write_raw(cards.path, {"id": "gym", "name": "Gym", "aliases": ["the gym"], "kind": "sport",
                           "lat": LAT, "lng": LNG, "radius_m": 60})
    assert [(p.name, p.aliases) for p in load_places(cards.path)] == [("Gym", ("the gym",))]

    learn_place(cards.path, "Dog park", LAT2, LNG2, 20)

    gym = raw(cards.path)["gym"]
    assert gym["name"] == "Gym" and gym["aliases"] == ["the gym"] and gym["lat"] == LAT
    assert match_place("the gym", load_places(cards.path)).id == "gym"
    assert place_card_files(cards) == ["Dog park.md"]


def test_orphaned_entry_is_unnamed_and_relinks(cards, caplog):
    write_raw(cards.path, {"id": "corner-cafe", "kind": None, "lat": LAT, "lng": LNG, "radius_m": 60})
    cards.store.create("place", "Corner Café", {}, today=TODAY, system_fields={"place_id": "corner-cafe"})
    cards.store.delete("Corner Café")

    with caplog.at_level(logging.WARNING):
        assert load_places(cards.path) == []
        assert load_places(cards.path) == []
    assert sum("corner-cafe" in r.getMessage() for r in caplog.records) == 1
    assert raw(cards.path)["corner-cafe"]["lat"] == LAT

    # A write of another place never drops the unnamed entry.
    learn_place(cards.path, "Dog park", LAT2, LNG2, 20)
    assert raw(cards.path)["corner-cafe"]["lat"] == LAT

    cards.store.create("place", "The Corner", {}, today=TODAY, system_fields={"place_id": "corner-cafe"})
    back = next(p for p in load_places(cards.path) if p.id == "corner-cafe")
    assert back.name == "The Corner" and back.lat == LAT

    # Retired is gone the same way, coordinates kept.
    cards.store.update("The Corner", set_fields={"status": "retired"}, today=TODAY)
    assert [p.id for p in load_places(cards.path)] == ["dog-park"]
    assert raw(cards.path)["corner-cafe"]["lng"] == LNG
    assert match_place("The Corner", load_places(cards.path)) is None


def test_hand_made_place_card_is_known_and_learns_coordinates(cards):
    hand_made_place(cards, "Dog park", aliases=["the park"])
    places = load_places(cards.path)
    assert [(p.id, p.name, p.lat) for p in places] == [("dog-park", "Dog park", None)]
    assert match_place("at the park", places).id == "dog-park"
    assert not cards.path.exists()

    place, conflict = learn_place(cards.path, "Dog park", LAT, LNG, 20)

    assert (place.id, place.lat, conflict) == ("dog-park", LAT, False)
    entry = raw(cards.path)["dog-park"]
    assert "name" not in entry and entry["lat"] == LAT and entry["radius_m"] == 60
    assert meta_of(cards, "Dog park")["place_id"] == "dog-park"
    assert [(p.id, p.name, p.aliases, p.lat) for p in load_places(cards.path)] == [
        ("dog-park", "Dog park", ("the park",), LAT)]
    assert place_card_files(cards) == ["Dog park.md"]


def test_card_whose_place_id_has_no_entry_keeps_that_id(cards):
    cards.store.create("place", "Sports club", {}, today=TODAY, system_fields={"place_id": "club"})
    assert [(p.id, p.name) for p in load_places(cards.path)] == [("club", "Sports club")]
    place, _ = learn_place(cards.path, "Sports club", LAT, LNG, 20)
    assert place.id == "club" and "name" not in raw(cards.path)["club"]
    assert meta_of(cards, "Sports club")["place_id"] == "club"


def test_a_card_only_place_is_not_written_to_the_json(cards):
    hand_made_place(cards, "Dog park")
    write_raw(cards.path, {"id": "gym", "name": "Gym", "aliases": [], "kind": None})
    save_places(cards.path, load_places(cards.path))
    assert list(raw(cards.path)) == ["gym"]


# -- writing ----------------------------------------------------------------


def test_learn_place_creates_a_card_and_no_name_in_json(cards):
    place, conflict = learn_place(cards.path, "Sports club", LAT, LNG, 20, osm="node/1")
    assert (place.id, place.name, conflict) == ("sports-club", "Sports club", False)
    assert place_card_files(cards) == ["Sports club.md"]
    meta = meta_of(cards, "Sports club")
    assert meta["category"] == "place" and meta["place_id"] == "sports-club"
    entry = raw(cards.path)["sports-club"]
    assert "name" not in entry and "aliases" not in entry
    assert (entry["lat"], entry["lng"], entry["radius_m"], entry["osm"]) == (LAT, LNG, 60, "node/1")
    assert [p.name for p in load_places(cards.path)] == ["Sports club"]


def test_learn_place_keeps_the_name_in_json_when_a_card_holds_it(cards, caplog):
    cards.store.create("person", "Sam", {}, today=TODAY)
    with caplog.at_level(logging.WARNING):
        place, conflict = learn_place(cards.path, "Sam", LAT, LNG, 20)
    assert conflict is False and place.name == "Sam"
    assert raw(cards.path)["sam"]["name"] == "Sam"
    assert place_card_files(cards) == []
    assert any(r.levelno == logging.WARNING and "Sam" in r.getMessage() for r in caplog.records)
    assert match_place("Sam", load_places(cards.path)).id == "sam"


def test_add_place_creates_a_card(cards):
    place = add_place(cards.path, "Corner Café", kind="cafe")
    assert (place.id, place.name, place.kind) == (CAFE, "Corner Café", "cafe")
    assert raw(cards.path)[CAFE] == {"id": CAFE, "kind": "cafe"}
    assert meta_of(cards, "Corner Café")["place_id"] == CAFE
    assert add_place(cards.path, "corner café").id == CAFE
    assert place_card_files(cards) == ["Corner Café.md"]


def test_add_place_on_a_hand_made_card_gives_it_an_entry(cards):
    hand_made_place(cards, "Dog park")
    assert add_place(cards.path, "Dog park").id == "dog-park"
    assert raw(cards.path)["dog-park"] == {"id": "dog-park", "kind": None}
    assert meta_of(cards, "Dog park")["place_id"] == "dog-park"


def test_a_new_id_never_takes_an_unnamed_entrys_id(cards):
    write_raw(cards.path, {"id": "dog-park", "kind": None, "lat": LAT, "lng": LNG, "radius_m": 60})
    place, _ = learn_place(cards.path, "Dog park", LAT2, LNG2, 20)
    assert place.id == "dog-park-2"
    assert raw(cards.path)["dog-park"]["lat"] == LAT
    assert meta_of(cards, "Dog park")["place_id"] == "dog-park-2"


def test_set_home_gets_a_home_card_once(cards):
    set_home(cards.path, LAT, LNG)
    set_home(cards.path, LAT2, LNG2)
    assert place_card_files(cards) == ["Home.md"]
    assert meta_of(cards, "Home")["place_id"] == "home"
    entry = raw(cards.path)["home"]
    assert "name" not in entry and entry["lat"] == LAT2 and entry["kind"] == "home"
    assert [(p.id, p.name) for p in load_places(cards.path)] == [("home", "Home")]


def test_home_without_a_card_is_named_home(cards):
    write_raw(cards.path, {"id": "home", "kind": "home", "lat": LAT, "lng": LNG, "radius_m": 40})
    assert [(p.id, p.name) for p in load_places(cards.path)] == [("home", "Home")]


def test_pause_spots_get_no_card(cards):
    spot = add_pause_spot(cards.path, LAT, LNG, 20)
    assert spot.kind == PAUSE_KIND
    assert place_card_files(cards) == []
    assert raw(cards.path)[spot.id]["name"] == "pause"
    assert [p.id for p in load_places(cards.path)] == [spot.id]


def test_save_strips_names_only_from_carded_entries(cards):
    write_raw(cards.path,
              {"id": "corner-cafe", "name": "Corner Café", "aliases": ["the café"], "kind": None, "lat": LAT,
               "lng": LNG},
              {"id": "gym", "name": "Gym", "aliases": [], "kind": "sport"})
    cards.store.create("place", "Corner Café", {"aliases": ["the café"]}, today=TODAY,
                       system_fields={"place_id": "corner-cafe"})
    save_places(cards.path, load_places(cards.path))
    entries = raw(cards.path)
    assert entries["corner-cafe"] == {"id": "corner-cafe", "kind": None, "lat": LAT, "lng": LNG}
    assert entries["gym"]["name"] == "Gym"


# -- place_cards ------------------------------------------------------------


def test_place_card_edits_by_place_id(cards):
    learn_place(cards.path, "Corner Café", LAT, LNG, 20)
    place_cards.add_alias(CAFE, "the café")
    place_cards.add_alias(CAFE, "the café")
    place_cards.rename(CAFE, "Café Corner")
    assert place_card_files(cards) == ["Café Corner.md"]
    p = load_places(cards.path)[0]
    assert (p.name, p.aliases) == ("Café Corner", ("the café", "Corner Café"))

    place_cards.retire(CAFE)
    meta = meta_of(cards, "Café Corner")
    assert meta["status"] == "retired"
    assert "## History" in frontmatter.load(cards.root / "places" / "Café Corner.md").content
    assert load_places(cards.path) == [] and raw(cards.path)[CAFE]["lat"] == LAT


def test_delete_created_removes_only_an_untouched_card(cards):
    learn_place(cards.path, "Corner Café", LAT, LNG, 20)
    place_cards.delete_created(CAFE)
    assert place_card_files(cards) == []

    hand_made_place(cards, "Dog park", aliases=["the park"])
    hand_made_place(cards, "Sports club")              # bare, but made by hand: no `created`
    learn_place(cards.path, "Dog park", LAT2, LNG2, 20)
    learn_place(cards.path, "Sports club", LAT, LNG2, 20)
    place_cards.delete_created("dog-park")
    place_cards.delete_created("sports-club")
    assert place_card_files(cards) == ["Dog park.md", "Sports club.md"]


def test_place_cards_do_nothing_when_not_attached(tmp_path):
    assert not cards_attached()
    assert place_cards.ensure_card("Dog park", "dog-park") is None
    for fn in (place_cards.retire, place_cards.delete_created):
        assert fn("dog-park") is None
    assert place_cards.rename("dog-park", "Park") is None
    assert place_cards.add_alias("dog-park", "the park") is None


def test_without_cards_attached_nothing_changes(tmp_path):
    path = tmp_path / "places.json"
    assert not cards_attached()
    learn_place(path, "Dog park", LAT, LNG, 20)
    add_place(path, "Corner Café")
    set_home(path, LAT2, LNG2)
    entries = raw(path)
    assert entries["dog-park"]["name"] == "Dog park" and entries[CAFE]["name"] == "Corner Café"
    assert entries["home"]["name"] == "Home"
    assert [p.id for p in load_places(path)] == ["dog-park", CAFE, "home"]


def test_unattached_read_of_an_entry_without_a_name(tmp_path):
    # After the migration, a script that never attaches cards still reads every entry.
    path = tmp_path / "places.json"
    write_raw(path, {"id": "corner-cafe", "kind": None, "lat": LAT, "lng": LNG},
              {"id": "home", "kind": "home", "lat": LAT2, "lng": LNG2})
    assert [(p.id, p.name, p.lat) for p in load_places(path)] == [
        ("corner-cafe", "corner-cafe", LAT), ("home", "Home", LAT2)]


def test_no_coordinates_in_any_card_file(cards, caplog):
    cards.store.create("person", "Sam", {}, today=TODAY)
    hand_made_place(cards, "Dog park")
    with caplog.at_level(logging.DEBUG):
        learn_place(cards.path, "Dog park", LAT, LNG, 20, osm="node/77")
        learn_place(cards.path, "Sports club", LAT2, LNG2, 30, osm="way/88")
        learn_place(cards.path, "Sam", LAT2, LNG, 20)
        add_place(cards.path, "Corner Café")
        set_home(cards.path, LAT, LNG2)
        add_pause_spot(cards.path, LAT2, LNG2, 10)
        place_cards.rename("sports-club", "Club")
        place_cards.retire("sports-club")
        load_places(cards.path)
    files = [p for p in cards.root.rglob("*") if p.is_file()]
    assert len(files) >= 4
    numbers = [str(x) for x in (LAT, LNG, LAT2, LNG2)] + ["10.12", "20.65", "11.98", "21.34"]
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert not any(n in text for n in numbers), f.name
        assert not any(k in text for k in ("lat:", "lng:", "radius_m", "osm", "node/", "way/")), f.name
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert not any(n in logged for n in numbers)


# -- fix round 1 --------------------------------------------------------------


def _carded_cafe(c) -> None:
    write_raw(c.path, {"id": "corner-cafe", "kind": None, "lat": LAT, "lng": LNG, "radius_m": 60,
                       "osm": "node/5"})
    c.store.create("place", "Corner Café", {}, today=TODAY, system_fields={"place_id": "corner-cafe"})


def _blind_first_read(monkeypatch):
    """The card view misses every card on its first read (a card file caught mid-write), then sees them."""
    real = place_cards.linked_cards
    calls = {"n": 0}

    def flaky(att):
        calls["n"] += 1
        return {} if calls["n"] == 1 else real(att)

    monkeypatch.setattr(place_cards, "linked_cards", flaky)


@pytest.mark.parametrize("write", [
    lambda path: learn_place(path, "Dog park", LAT2, LNG2, 20),
    lambda path: add_place(path, "Dog park"),
    lambda path: add_pause_spot(path, LAT2, LNG2, 10),
    lambda path: set_home(path, LAT2, LNG2),
], ids=["learn_place", "add_place", "add_pause_spot", "set_home"])
def test_a_card_read_caught_mid_write_never_drops_an_entry(cards, monkeypatch, write):
    _carded_cafe(cards)
    _blind_first_read(monkeypatch)
    write(cards.path)
    entry = raw(cards.path)["corner-cafe"]
    assert (entry["lat"], entry["lng"], entry["radius_m"], entry["osm"]) == (LAT, LNG, 60, "node/5")
    assert [p.name for p in load_places(cards.path) if p.id == "corner-cafe"] == ["Corner Café"]


def test_a_card_error_inside_a_write_writes_nothing(cards, monkeypatch):
    _carded_cafe(cards)
    before = cards.path.read_bytes()

    real = place_cards.linked_cards
    calls = {"n": 0}

    def broken_once(att):
        # The card layer fails during the write's read and has recovered by its save.
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("cards unreadable")
        return real(att)

    monkeypatch.setattr(place_cards, "linked_cards", broken_once)
    with pytest.raises(OSError):
        learn_place(cards.path, "Dog park", LAT2, LNG2, 20)
    assert cards.path.read_bytes() == before
    assert "name" not in raw(cards.path)["corner-cafe"]

    # A plain read still answers, falling back to the JSON.
    calls["n"] = 0
    assert [p.id for p in load_places(cards.path)] == ["corner-cafe"]


def test_save_places_drops_only_the_ids_it_names(cards):
    _carded_cafe(cards)
    write_raw(cards.path, *raw(cards.path).values(), {"id": "gym", "name": "Gym", "aliases": [], "kind": None},
              {"id": "old", "kind": None, "lat": LAT2, "lng": LNG2})
    save_places(cards.path, [], drop={"gym"})
    assert sorted(raw(cards.path)) == ["corner-cafe", "old"]


def test_place_id_is_read_the_same_everywhere(cards):
    write_raw(cards.path, {"id": "2024", "kind": None, "lat": LAT, "lng": LNG},
              {"id": "dog-park", "kind": None, "lat": LAT2, "lng": LNG2})
    hand_made_place(cards, "Town hall", place_id=2024)            # a YAML int, as a hand edit leaves it
    hand_made_place(cards, "Dog park", place_id=" dog-park ")    # stray spaces
    assert [(p.id, p.name) for p in load_places(cards.path)] == [("2024", "Town hall"), ("dog-park", "Dog park")]
    assert cards.index.place_card("2024").name == "Town hall"
    assert cards.index.place_card(" dog-park").name == "Dog park"
    place_cards.add_alias("2024", "the hall")
    place_cards.rename("dog-park", "Park")
    assert [(p.name, p.aliases) for p in load_places(cards.path)] == [
        ("Town hall", ("the hall",)), ("Park", ("Dog park",))]


# -- task 3 fix round 1: linking a card to an existing entry carries its JSON names ------------


def test_set_home_carries_the_old_entry_names_onto_a_new_card(cards):
    write_raw(cards.path, {"id": "home", "name": "My flat", "aliases": ["the flat"], "kind": "home"})
    set_home(cards.path, LAT, LNG)
    assert meta_of(cards, "Home")["aliases"] == ["My flat", "the flat"]
    assert "name" not in raw(cards.path)["home"] and "aliases" not in raw(cards.path)["home"]
    home = next(p for p in load_places(cards.path) if p.id == "home")
    assert home.aliases == ("My flat", "the flat") and match_place("the flat", [home]) is home


def test_set_home_carries_onto_a_hand_made_card(cards):
    hand_made_place(cards, "Home", aliases=["the house"])
    write_raw(cards.path, {"id": "home", "name": "Home", "aliases": ["the flat", "The House"], "kind": "home"})
    set_home(cards.path, LAT, LNG)
    meta = meta_of(cards, "Home")
    assert meta["place_id"] == "home" and meta["aliases"] == ["the house", "the flat"]
    assert "aliases" not in raw(cards.path)["home"]


def test_json_names_carries_the_name_and_aliases_once():
    assert place_cards.json_names("Gym", {"name": "gym", "aliases": ["the gym", "Gym", " the GYM "]}) == [
        "the gym"]
    assert place_cards.json_names("Gym", {"name": "Sports club", "aliases": []}) == ["Sports club"]
    assert place_cards.json_names("pause", {"name": "pause", "kind": PAUSE_KIND, "aliases": ["x"]}) == []
    assert place_cards.json_names("Gym", None) == []

