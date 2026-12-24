"""Migration of place names from places.json onto place cards (memory cards step 3, task 5).

Every place and coordinate here is made up.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import frontmatter
import pytest

from src.services.cards.index import CardIndex
from src.services.fast_lane.places import Place, load_places, match_place
from src.services.vault_service import VaultService

LAT, LNG = 10.123456, 20.654321


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "places_to_cards.py"
    spec = importlib.util.spec_from_file_location("places_to_cards", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    return type("Env", (), {"vault": VaultService(root, "Asia/Jerusalem"), "root": root,
                            "places": tmp_path / "places.json"})()


def entry(pid, name=None, **kw):
    e = {"id": pid, "kind": kw.pop("kind", None), "lat": LAT, "lng": LNG, "radius_m": 60.0,
         "osm": f"node/{abs(hash(pid)) % 1000}"}
    if name is not None:
        e["name"] = name
        e["aliases"] = kw.pop("aliases", [])
    e.update(kw)
    return e


def seed(env, *entries):
    env.places.write_text(json.dumps({"places": list(entries)}, ensure_ascii=False, indent=2), encoding="utf-8")


def run(env, *args):
    return _script().main(["--vault", str(env.root), "--places", str(env.places), *args])


def raw(env):
    return {e["id"]: e for e in json.loads(env.places.read_text(encoding="utf-8"))["places"]}


def card(env, name, folder="places"):
    return frontmatter.load(env.root / "20-cards" / folder / f"{name}.md")


def card_files(env):
    return sorted(p.relative_to(env.root).as_posix() for p in (env.root / "20-cards").rglob("*.md")) \
        if (env.root / "20-cards").exists() else []


def backups(env):
    return sorted(env.places.parent.glob("places.json.bak-*"))


def test_dry_run_writes_nothing(env, capsys):
    seed(env, entry("cafe", "Corner Café", aliases=["the café"]), entry("pause-1", "pause", kind="pause"))
    before = env.places.read_bytes()

    assert run(env) == 0

    out = capsys.readouterr().out
    assert "cafe → card  Corner Café  aliases=the café" in out
    assert "pause-1 → skip (pause)" in out
    assert env.places.read_bytes() == before
    assert card_files(env) == [] and backups(env) == []


def test_write_creates_cards_and_strips_names(env):
    seed(env, entry("cafe", "Corner Café", aliases=["the café"], kind="food"),
         entry("park", "Dog park"))
    original = env.places.read_bytes()

    assert run(env, "--write") == 0

    c = card(env, "Corner Café")
    assert c["category"] == "place" and c["place_id"] == "cafe" and c["aliases"] == ["the café"]
    assert card(env, "Dog park")["place_id"] == "park"
    after = raw(env)
    for pid in ("cafe", "park"):
        assert "name" not in after[pid] and "aliases" not in after[pid]
        assert (after[pid]["lat"], after[pid]["lng"], after[pid]["radius_m"]) == (LAT, LNG, 60.0)
        assert after[pid]["osm"].startswith("node/")
    assert after["cafe"]["kind"] == "food"
    assert len(backups(env)) == 1 and backups(env)[0].read_bytes() == original


def test_the_card_layer_reads_the_names_back(env):
    from src.services.fast_lane.places import attach_cards, detach_cards
    from src.services.cards.store import CardStore
    seed(env, entry("cafe", "Corner Café", aliases=["the café"]))
    run(env, "--write")
    index = CardIndex(env.root)
    attach_cards(index, CardStore(env.vault, index), lambda: __import__("datetime").date(2026, 12, 24))
    try:
        places = load_places(env.places)
        assert match_place("at the café", places).id == "cafe"
        assert places[0].lat == LAT
    finally:
        detach_cards()


def test_home_becomes_a_card_named_home(env):
    seed(env, entry("home", "My flat", kind="home"))
    run(env, "--write")
    c = card(env, "Home")
    assert c["place_id"] == "home" and c["aliases"] == ["My flat"]
    assert "name" not in raw(env)["home"]


def test_home_without_a_json_name(env):
    seed(env, entry("home", None, kind="home"))
    run(env, "--write")
    assert card(env, "Home")["place_id"] == "home"
    assert "aliases" not in card(env, "Home").metadata or not card(env, "Home")["aliases"]


def test_home_keeps_the_old_name_only_when_free(env):
    env.vault.write_file("20-cards/people/Flat.md", {"type": "card", "category": "person", "name": "Flat",
                                                      "status": "active"}, "# Flat\n")
    seed(env, entry("home", "Flat", kind="home"))
    run(env, "--write")
    c = card(env, "Home")
    assert c["place_id"] == "home" and not c.metadata.get("aliases")


def test_pause_spots_untouched(env):
    seed(env, entry("pause-1", "pause", kind="pause"), entry("cafe", "Corner Café"))
    run(env, "--write")
    assert raw(env)["pause-1"]["name"] == "pause" and raw(env)["pause-1"]["kind"] == "pause"
    assert card_files(env) == ["20-cards/places/Corner Café.md"]


def test_an_entry_with_no_name_is_reported_and_left(env, capsys):
    seed(env, entry("ghost", None), entry("cafe", "Corner Café"))
    run(env, "--write")
    out = capsys.readouterr().out
    assert "ghost → skip (no name)" in out
    assert "ghost" in raw(env) and raw(env)["ghost"]["lat"] == LAT
    assert card_files(env) == ["20-cards/places/Corner Café.md"]


def _person(env, name, aliases=()):
    env.vault.write_file(f"20-cards/people/{name}.md", {"type": "card", "category": "person", "name": name,
                                                         "aliases": list(aliases), "status": "active"},
                         f"# {name}\n")


def test_clash_is_reported_and_kept(env, capsys):
    _person(env, "Sam")
    seed(env, entry("sam", "Sam", aliases=["Sam's"]), entry("cafe", "Corner Café"))
    before = raw(env)["sam"]

    run(env)
    assert "sam → clash Sam (person)  Sam" in capsys.readouterr().out

    run(env, "--write")
    assert raw(env)["sam"] == before                    # names untouched
    assert "Corner Café.md" in " ".join(card_files(env))
    assert not any("places/Sam" in f for f in card_files(env))


def test_a_held_alias_is_a_clash_too(env, capsys):
    _person(env, "Sam", aliases=["the sports club"])
    seed(env, entry("club", "Sports club", aliases=["the sports club"]))
    run(env, "--write")
    assert "club → clash Sam (person)" in capsys.readouterr().out
    assert raw(env)["club"]["name"] == "Sports club"
    assert card_files(env) == [f for f in card_files(env) if "people" in f]


def test_rename_resolves_a_clash(env, capsys):
    _person(env, "Sam")
    seed(env, entry("sam", "Sam", aliases=["the pool"]))
    run(env, "--write", "--rename", "Sam=Sam's pool")
    c = card(env, "Sam's pool")
    assert c["place_id"] == "sam" and c["aliases"] == ["the pool"]   # Old is held, so not kept
    assert "name" not in raw(env)["sam"]


def test_rename_keeps_the_old_name_when_free(env):
    seed(env, entry("cafe", "Corner Café"))
    run(env, "--write", "--rename", "Corner Café=The Café")
    assert card(env, "The Café")["aliases"] == ["Corner Café"]


def test_rename_matching_nothing_is_reported(env, capsys):
    seed(env, entry("cafe", "Corner Café"))
    run(env, "--rename", "Nowhere=Somewhere")
    assert "no entry is called 'nowhere'" in capsys.readouterr().out


def test_two_entries_with_the_same_name_do_not_both_get_it(env, capsys):
    seed(env, entry("a", "Dog park"), entry("b", "dog  park"))
    run(env, "--write")
    out = capsys.readouterr().out
    assert "b → clash Dog park (place)" in out
    assert "name" not in raw(env)["a"] and raw(env)["b"]["name"] == "dog  park"


def test_rerun_is_a_no_op(env, capsys):
    seed(env, entry("cafe", "Corner Café", aliases=["the café"]), entry("pause-1", "pause", kind="pause"))
    run(env, "--write")
    capsys.readouterr()
    json_after, cards_after = env.places.read_bytes(), {f: (env.root / f).read_bytes() for f in card_files(env)}
    n_backups = len(backups(env))

    assert run(env, "--write") == 0

    out = capsys.readouterr().out
    assert "cafe → has card" in out and "nothing to do" in out
    assert env.places.read_bytes() == json_after
    assert {f: (env.root / f).read_bytes() for f in card_files(env)} == cards_after
    assert len(backups(env)) == n_backups


def test_rerun_after_an_interrupted_run_strips_what_is_left(env):
    """A card made but the JSON not yet stripped: the next run finishes the strip, names already on the card."""
    seed(env, entry("cafe", "Corner Café", aliases=["the café"]))
    run(env, "--write")
    seed(env, entry("cafe", "Corner Café", aliases=["the café"]))     # the save never happened
    run(env, "--write")
    assert "name" not in raw(env)["cafe"] and card(env, "Corner Café")["aliases"] == ["the café"]


def test_a_hand_linked_card_keeps_json_aliases(env):
    env.vault.write_file("20-cards/places/Corner Café.md",
                         {"type": "card", "category": "place", "name": "Corner Café", "status": "active",
                          "place_id": "cafe"}, "# Corner Café\n")
    seed(env, entry("cafe", "Corner Café", aliases=["the café"]))
    run(env, "--write")
    assert card(env, "Corner Café")["aliases"] == ["the café"]
    assert "aliases" not in raw(env)["cafe"]


def test_an_unlinked_hand_made_place_card_is_linked(env):
    env.vault.write_file("20-cards/places/Corner Café.md",
                         {"type": "card", "category": "place", "name": "Corner Café", "status": "active"},
                         "# Corner Café\n\nI like it.\n")
    seed(env, entry("cafe", "Corner Café"))
    run(env, "--write")
    c = card(env, "Corner Café")
    assert c["place_id"] == "cafe" and "I like it." in c.content
    assert len(card_files(env)) == 1


def test_output_has_no_coordinates(env, capsys):
    seed(env, entry("cafe", "Corner Café", osm="node/424242"), entry("ghost", None))
    run(env)
    run(env, "--write")
    out = capsys.readouterr().out
    for secret in (str(LAT), str(LNG), "424242", "radius", "lat", "lng"):
        assert secret not in out


def test_no_backup_when_nothing_is_written(env):
    _person(env, "Sam")
    seed(env, entry("sam", "Sam"))
    run(env, "--write")                                   # only a clash: nothing to write
    assert backups(env) == []


def _linked_card(env, name="Corner Café", pid="cafe", **meta):
    env.vault.write_file(f"20-cards/places/{name}.md",
                         {"type": "card", "category": "place", "name": name, "status": "active",
                          "place_id": pid, **meta}, f"# {name}\n")


def test_a_strip_only_write_is_backed_up_first(env):
    _linked_card(env, aliases=["the café"])
    seed(env, entry("cafe", "Corner Café", aliases=["the café"]))
    original = env.places.read_bytes()
    run(env, "--write")
    assert "name" not in raw(env)["cafe"]
    assert len(backups(env)) == 1 and backups(env)[0].read_bytes() == original


def test_two_writes_in_one_second_never_replace_a_backup(env, monkeypatch):
    mod = _script()
    seed(env, entry("cafe", "Corner Café"))
    first = mod._backup(env.places)
    class Frozen:
        @staticmethod
        def now():
            return __import__("datetime").datetime.strptime(first.name.rsplit("bak-")[1], "%Y%m%d-%H%M%S-%f")
    monkeypatch.setattr(mod, "datetime", Frozen)
    with pytest.raises(SystemExit):
        mod._backup(env.places)


def test_fields_the_save_would_drop_are_listed_and_refused(env, capsys):
    seed(env, entry("cafe", "Corner Café", extra_note="secret value"))
    before = env.places.read_bytes()
    assert run(env) == 0
    out = capsys.readouterr().out
    assert "extra_note" in out and "secret value" not in out

    assert run(env, "--write") == 1
    assert "refused" in capsys.readouterr().out
    assert env.places.read_bytes() == before and card_files(env) == [] and backups(env) == []


def test_drop_unknown_fields_goes_on_with_a_backup(env):
    seed(env, entry("cafe", "Corner Café", extra_note="x"))
    original = env.places.read_bytes()
    assert run(env, "--write", "--drop-unknown-fields") == 0
    assert "extra_note" not in raw(env)["cafe"]
    assert backups(env)[0].read_bytes() == original


def test_a_name_the_card_cannot_take_stays_in_the_json(env, capsys):
    _person(env, "Sam", aliases=["the pool"])
    _linked_card(env, "Pool", "pool")
    seed(env, entry("pool", "Pool", aliases=["the pool"]), entry("cafe", "Corner Café"))
    run(env)
    assert "held by Sam (person)" in capsys.readouterr().out

    assert run(env, "--write") == 1
    after = raw(env)
    assert after["pool"]["name"] == "Pool" and after["pool"]["aliases"] == ["the pool"]
    assert "name" not in after["cafe"]                    # the others are stripped as usual
    assert len(backups(env)) == 1


def test_a_failed_alias_add_keeps_that_entry_named(env, monkeypatch, capsys):
    _linked_card(env)
    seed(env, entry("cafe", "Corner Café", aliases=["the café"]))
    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(_script().place_cards, "add_alias", boom)
    assert run(env, "--write") == 1
    assert raw(env)["cafe"]["aliases"] == ["the café"] and raw(env)["cafe"]["name"] == "Corner Café"
    assert "keeps its names" in capsys.readouterr().out
    assert len(backups(env)) == 1


def test_an_alias_shared_with_its_own_unlinked_card_is_not_a_clash(env):
    env.vault.write_file("20-cards/places/Corner Café.md",
                         {"type": "card", "category": "place", "name": "Corner Café", "status": "active",
                          "aliases": ["the café"]}, "# Corner Café\n")
    seed(env, entry("cafe", "Corner Café", aliases=["the café"]))
    run(env, "--write")
    c = card(env, "Corner Café")
    assert c["place_id"] == "cafe" and c["aliases"] == ["the café"]
    assert "aliases" not in raw(env)["cafe"]


def test_fields_the_save_would_drop_are_reported(env, capsys):
    seed(env, entry("cafe", "Corner Café", extra_note="x"))
    run(env)
    assert "extra_note" in capsys.readouterr().out
