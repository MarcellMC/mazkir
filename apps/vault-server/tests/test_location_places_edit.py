"""Repair spec §7.5: fixing a place of the user's, and a street is never learned (plan Task 11)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.services.cards import place_cards
from src.services.cards.store import CardWriteError
from src.services.fast_lane.places import Place, learn_place, load_places, save_places
from src.services.geo import haversine_m
from src.services.location.handles import Handles
from src.services.location.map_index import build_index
from src.services.location.pipeline import apply_answer
from src.services.location.places_edit import edit_place
from tests.test_location_edits import TRIP, closed_trip
from tests.test_place_cards import (
    TODAY,
    attached_cards,
    hand_made_place,
    meta_of,
    place_card_files,
    raw,
    write_raw,
)

FIXTURE = Path(__file__).parent / "fixtures" / "map_small.osm"
CHAT = 156175834


def setup(tmp_path):
    deps, _ = closed_trip(tmp_path)
    save_places(deps.places_path, [*load_places(deps.places_path),
                                   Place("alex", "Alex's", ("alex",), None, 32.0, 34.0, 60.0)])
    return deps, Handles(tmp_path / "handles.json")


def no_coordinates(result) -> None:
    text = json.dumps(result, ensure_ascii=False)
    assert not re.search(r"\d+\.\d{4,}", text), text
    assert '"lat"' not in text and '"lng"' not in text and '"osm"' not in text


def alex(deps):
    return next(p for p in load_places(deps.places_path) if p.id == "alex")


def test_forget(tmp_path):
    deps, h = setup(tmp_path)
    out = edit_place(deps, h, CHAT, "place:alex", "forget", None)
    assert out["op"] == "forget" and out["label"] == "Alex's"
    assert all(p.id != "alex" for p in load_places(deps.places_path))
    no_coordinates(out)


def test_rename_and_alias(tmp_path):
    deps, h = setup(tmp_path)
    assert edit_place(deps, h, CHAT, "place:alex", "rename", "Alex Cafe")["label"] == "Alex Cafe"
    assert alex(deps).name == "Alex Cafe"
    out = edit_place(deps, h, CHAT, "place:alex", "add_alias", "the cafe")
    assert out["aliases"] == ["alex", "the cafe"] and alex(deps).aliases == ("alex", "the cafe")
    assert edit_place(deps, h, CHAT, "place:alex", "add_alias", "the cafe")["aliases"] == ["alex", "the cafe"]


def test_move_to_a_stop(tmp_path):
    deps, h = setup(tmp_path)
    stop = next(s for s in deps.records.get(TRIP)["trip"]["stops"] if s["id"] == "s2")
    out = edit_place(deps, h, CHAT, "place:alex", "move_to", f"{TRIP}:s2")
    moved = alex(deps)
    assert (moved.lat, moved.lng) == (stop["lat"], stop["lng"])
    assert out["moved_m"] % 10 == 0 and out["moved_m"] > 1000
    no_coordinates(out)
    with pytest.raises(KeyError, match="search again"):
        edit_place(deps, h, CHAT, "place:alex", "move_to", f"{TRIP}:s9")


def test_unknown_or_foreign_ref_is_search_again(tmp_path):
    deps, h = setup(tmp_path)
    for ref in ("place:nobody", "m3", "place:home"):
        with pytest.raises(KeyError, match="search again"):
            edit_place(deps, h, CHAT, ref, "forget", None)
    assert len(load_places(deps.places_path)) == 2           # home and alex survive


def test_a_value_is_needed(tmp_path):
    deps, h = setup(tmp_path)
    with pytest.raises(ValueError):
        edit_place(deps, h, CHAT, "place:alex", "rename", None)


def test_a_street_answer_is_not_learned(tmp_path):
    deps, _ = closed_trip(tmp_path)
    index = tmp_path / "index.sqlite"
    build_index(FIXTURE, index)
    deps.map_index = index
    rec = deps.records.get(TRIP)
    for s in rec["trip"]["stops"]:
        if s["id"] == "s1":
            s["lat"], s["lng"] = 32.03, 34.80                   # the fixture's address on Ha'Yarkon
    deps.records.save(rec)
    before = load_places(deps.places_path)
    out = apply_answer(TRIP, "s1", "Walk", "Ha'Yarkon", deps)
    assert out["street"] is True and out["conflict"] is None
    assert load_places(deps.places_path) == before
    info = deps.records.get(TRIP)["stops"]["s1"]
    assert info["place"] == "Ha'Yarkon" and info["street"] is True
    # a place that is not a street is still learned
    out = apply_answer(TRIP, "s2", "Visit", "Alex's", deps)
    assert "street" not in out
    assert any(p.name == "Alex's" for p in load_places(deps.places_path))


# -- memory cards step 3, task 3: with place cards attached, the words are the card's ----------

@pytest.fixture
def cards(tmp_path):
    return attached_cards(tmp_path)          # conftest detaches after every test


def carded(tmp_path, name="Corner Café"):
    """A trip, and a place learned with cards attached: an entry with no name, and its card."""
    deps, _ = closed_trip(tmp_path)
    place, _ = learn_place(deps.places_path, name, 32.0, 34.0, 10.0)
    assert "name" not in raw(deps.places_path)[place.id]
    return deps, Handles(tmp_path / "handles.json"), place


def test_edit_place_rename_renames_the_card(tmp_path, cards):
    deps, h, place = carded(tmp_path)
    out = edit_place(deps, h, CHAT, f"place:{place.id}", "rename", "Corner Coffee")
    assert out == {"ref": f"place:{place.id}", "op": "rename", "label": "Corner Coffee"}
    assert "Corner Coffee.md" in place_card_files(cards) and "Corner Café.md" not in place_card_files(cards)
    meta = meta_of(cards, "Corner Coffee")
    assert meta["place_id"] == place.id and meta["aliases"] == ["Corner Café"]
    entry = raw(deps.places_path)[place.id]
    assert "name" not in entry and "aliases" not in entry and entry["lat"] == 32.0
    assert next(p for p in load_places(deps.places_path) if p.id == place.id).name == "Corner Coffee"


def test_edit_place_add_alias_goes_on_the_card(tmp_path, cards):
    deps, h, place = carded(tmp_path)
    out = edit_place(deps, h, CHAT, f"place:{place.id}", "add_alias", "the café")
    assert out["aliases"] == ["the café"]
    assert meta_of(cards, "Corner Café")["aliases"] == ["the café"]
    assert "aliases" not in raw(deps.places_path)[place.id]
    assert edit_place(deps, h, CHAT, f"place:{place.id}", "add_alias", "The Café")["aliases"] == ["the café"]


def test_edit_place_forget_retires_the_card_and_drops_the_entry(tmp_path, cards):
    deps, h, place = carded(tmp_path)
    out = edit_place(deps, h, CHAT, f"place:{place.id}", "forget")
    assert out == {"ref": f"place:{place.id}", "op": "forget", "label": "Corner Café"}
    assert place.id not in raw(deps.places_path) and "home" in raw(deps.places_path)
    assert meta_of(cards, "Corner Café")["status"] == "retired"
    assert all(p.name != "Corner Café" for p in load_places(deps.places_path))


def test_forget_drops_the_entry_before_it_retires_the_card(tmp_path, cards, monkeypatch):
    deps, h, place = carded(tmp_path)

    def crash(pid):
        assert place.id not in raw(deps.places_path)        # the JSON is already saved
        raise RuntimeError("crash between the two writes")

    monkeypatch.setattr(place_cards, "retire", crash)
    with pytest.raises(RuntimeError):
        edit_place(deps, h, CHAT, f"place:{place.id}", "forget")
    # What is left is a card pointing at nothing: a place known by name, never an unnamed entry.
    assert meta_of(cards, "Corner Café")["status"] == "active"
    assert [p.card_only for p in load_places(deps.places_path) if p.name == "Corner Café"] == [True]


def test_edit_place_move_to_touches_only_the_json(tmp_path, cards):
    deps, h, place = carded(tmp_path)
    before = (cards.root / "places" / "Corner Café.md").read_text(encoding="utf-8")
    stop = next(s for s in deps.records.get(TRIP)["trip"]["stops"] if s["id"] == "s2")
    edit_place(deps, h, CHAT, f"place:{place.id}", "move_to", f"{TRIP}:s2")
    assert (raw(deps.places_path)[place.id]["lat"], raw(deps.places_path)[place.id]["lng"]) == (
        stop["lat"], stop["lng"])
    assert (cards.root / "places" / "Corner Café.md").read_text(encoding="utf-8") == before


def test_edit_place_on_an_uncarded_entry_edits_json(tmp_path, cards):
    """Before the migration: an entry with its name in the JSON and no card is edited there, as before."""
    deps, _ = closed_trip(tmp_path)
    home = raw(deps.places_path)["home"]
    write_raw(deps.places_path, home, {"id": "alex", "name": "Alex's", "aliases": ["alex"], "kind": None,
                                       "lat": 32.0, "lng": 34.0, "radius_m": 60.0})
    h = Handles(tmp_path / "handles.json")
    cards_before = place_card_files(cards)
    assert edit_place(deps, h, CHAT, "place:alex", "rename", "Alex Cafe")["label"] == "Alex Cafe"
    assert edit_place(deps, h, CHAT, "place:alex", "add_alias", "the cafe")["aliases"] == ["alex", "the cafe"]
    entry = raw(deps.places_path)["alex"]
    assert (entry["name"], entry["aliases"]) == ("Alex Cafe", ["alex", "the cafe"])
    edit_place(deps, h, CHAT, "place:alex", "forget")
    assert "alex" not in raw(deps.places_path) and "home" in raw(deps.places_path)
    assert place_card_files(cards) == cards_before                  # no card made, none retired


def test_edit_place_on_a_hand_made_card_gives_it_an_entry(tmp_path, cards):
    """A place card made in Obsidian, with no place_id: an edit first gives it an entry, then edits the card."""
    deps, _ = closed_trip(tmp_path)
    hand_made_place(cards, "Dog park")
    [park] = [p for p in load_places(deps.places_path) if p.name == "Dog park"]
    assert park.card_only
    out = edit_place(deps, Handles(tmp_path / "handles.json"), CHAT, f"place:{park.id}", "add_alias", "the park")
    assert out["aliases"] == ["the park"]
    meta = meta_of(cards, "Dog park")
    assert meta["place_id"] == park.id and meta["aliases"] == ["the park"]
    assert "name" not in raw(deps.places_path)[park.id]


def test_a_rename_the_cards_refuse_writes_nothing(tmp_path, cards):
    deps, h, place = carded(tmp_path)
    cards.store.create("person", "Sam", {}, today=TODAY)
    before = deps.places_path.read_text(encoding="utf-8")
    with pytest.raises(CardWriteError):
        edit_place(deps, h, CHAT, f"place:{place.id}", "rename", "Sam")
    assert deps.places_path.read_text(encoding="utf-8") == before
    assert "Corner Café.md" in place_card_files(cards)


def test_the_edit_place_tool_reports_a_card_refusal(tmp_path, cards, monkeypatch):
    from types import SimpleNamespace

    from src.services.location import runtime as location_runtime

    deps, h, place = carded(tmp_path)
    cards.store.create("person", "Sam", {}, today=TODAY)
    monkeypatch.setattr(location_runtime, "get_runtime", lambda: SimpleNamespace(deps=deps, handles=h))
    agent = deps.run_tool.__self__
    result = agent.tools["edit_place"]["handler"]({"ref": f"place:{place.id}", "op": "rename", "value": "Sam"})
    assert result["ok"] is False
    assert result["error"]["code"] in ("STATE_CONFLICT", "SCHEMA_INVALID") and "Sam" in result["error"]["message"]


def test_an_uncarded_alias_repeat_ignores_case(tmp_path, cards):
    deps, _ = closed_trip(tmp_path)
    write_raw(deps.places_path, raw(deps.places_path)["home"],
              {"id": "alex", "name": "Alex's", "aliases": ["alex"], "kind": None, "lat": 32.0, "lng": 34.0})
    h = Handles(tmp_path / "handles.json")
    assert edit_place(deps, h, CHAT, "place:alex", "add_alias", "ALEX")["aliases"] == ["alex"]
    assert edit_place(deps, h, CHAT, "place:alex", "add_alias", "alex's")["aliases"] == ["alex"]

