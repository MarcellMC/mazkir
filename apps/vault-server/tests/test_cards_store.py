"""Card store (memory cards, step 1, task 3)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import frontmatter
import pytest

from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore, CardWriteError
from src.services.tool_response import ErrorCode
from src.services.vault_service import VaultService

TODAY = datetime.now(ZoneInfo("Asia/Jerusalem")).date()


@pytest.fixture
def vault(tmp_path):
    (tmp_path / "AGENTS.md").write_text("# agents")
    return VaultService(tmp_path, "Asia/Jerusalem")


@pytest.fixture
def index(vault):
    return CardIndex(vault.vault_path)


@pytest.fixture
def store(vault, index):
    return CardStore(vault, index)


def seed(vault, rel, meta, body=""):
    vault.write_file(f"20-cards/{rel}", dict(meta), body)


def person(name, **extra):
    return {"type": "card", "category": "person", "name": name, "status": "active", **extra}


def activity(name, **extra):
    return {"type": "card", "category": "activity", "name": name, "status": "active", **extra}


def code_of(exc_info) -> ErrorCode:
    return exc_info.value.code


def test_create_writes_title_named_file(store, vault, index):
    card = store.create("person", "Dani", {"relation": "friend"}, today=TODAY)
    assert card.path == "20-cards/people/Dani.md"
    meta = frontmatter.load(vault.vault_path / card.path).metadata
    assert meta["type"] == "card" and meta["status"] == "active"
    assert str(meta["created"]) == str(meta["updated"]) == TODAY.isoformat()
    assert index.get("Dani").path == card.path


def test_create_rejects_unknown_field(store):
    with pytest.raises(CardWriteError) as e:
        store.create("person", "Dani", {"streak": 3}, today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID and "streak" in e.value.message


def test_create_rejects_store_owned_field(store):
    with pytest.raises(CardWriteError) as e:
        store.create("person", "Dani", {"created": "2020-01-01"}, today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID and "created" in e.value.message


def test_store_creates_a_place_card_with_system_place_id(store, vault, index):
    card = store.create(
        "place", "Corner Café", {"aliases": ["the café"]}, "# Corner Café\n",
        today=TODAY, system_fields={"place_id": "corner-cafe"},
    )
    assert card.path == "20-cards/places/Corner Café.md"
    assert card.meta["place_id"] == "corner-cafe"
    text = (vault.vault_path / card.path).read_text()
    assert "lat" not in text and "lng" not in text
    assert index.place_card("corner-cafe").path == card.path


def test_store_refuses_place_id_from_fields(store, vault):
    with pytest.raises(CardWriteError) as e:
        store.create("place", "X", {"place_id": "x"}, today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID and "managed by Mazkir" in e.value.message
    store.create("place", "X", {}, today=TODAY, system_fields={"place_id": "x"})
    with pytest.raises(CardWriteError) as e:
        store.update("X", set_fields={"place_id": "y"}, today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID
    with pytest.raises(CardWriteError) as e:
        store.update("X", unset=["place_id"], today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID


def test_store_update_takes_place_id_only_as_system_field(store):
    store.create("place", "X", {}, today=TODAY)
    card = store.update("X", today=TODAY, system_fields={"place_id": "x"})
    assert card.meta["place_id"] == "x"


def test_system_field_must_fit_the_category(store):
    with pytest.raises(CardWriteError) as e:
        store.create("person", "Dani", {}, today=TODAY, system_fields={"place_id": "x"})
    assert code_of(e) == ErrorCode.SCHEMA_INVALID


def test_create_rejects_taken_name_and_alias(store, vault):
    seed(vault, "people/Dani.md", person("Dani", aliases=["LCD guy"]))
    with pytest.raises(CardWriteError) as e:
        store.create("person", "Robin", {"aliases": ["LCD guy"]}, today=TODAY)
    assert code_of(e) == ErrorCode.STATE_CONFLICT
    with pytest.raises(CardWriteError) as e:
        store.create("group", "dani", {}, today=TODAY)
    assert code_of(e) == ErrorCode.STATE_CONFLICT


def test_create_rejects_existing_file(store, vault):
    seed(vault, "people/Dani.md", {"type": "note"})  # not a card, so the name is free
    with pytest.raises(CardWriteError) as e:
        store.create("person", "Dani", {}, today=TODAY)
    assert code_of(e) == ErrorCode.STATE_CONFLICT


@pytest.mark.parametrize("bad", ["", "   ", "...", "Band [practice]", "a#b", "a^b", "a|b"])
def test_create_rejects_unlinkable_names(store, bad):
    with pytest.raises(CardWriteError) as e:
        store.create("person", bad, {}, today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID


def test_unlinkable_name_message_names_character(store):
    with pytest.raises(CardWriteError) as e:
        store.create("person", "a|b", {}, today=TODAY)
    assert "'|'" in e.value.message


def test_create_sanitises_file_name_keeps_name(store):
    card = store.create("activity", "Gym / Pool", {}, today=TODAY)
    assert card.path == "20-cards/activities/Gym - Pool.md" and card.name == "Gym / Pool"


def test_update_owner_value_clears_inferred(store, vault):
    seed(vault, "activities/Band practice.md",
         activity("Band practice", inferred=["usually", "place"], usually={"weekday": "tue"}))
    card = store.update("Band practice", set_fields={"usually": {"weekday": "wed"}}, today=TODAY)
    assert card.meta["inferred"] == ["place"] and card.meta["usually"] == {"weekday": "wed"}
    card = store.update("Band practice", set_fields={"place": "Studio"}, today=TODAY)
    assert card.meta["inferred"] == []


def test_update_can_write_a_guess_explicitly(store, vault):
    seed(vault, "activities/Band practice.md", activity("Band practice"))
    card = store.update(
        "Band practice", set_fields={"usually": {"weekday": "tue"}, "inferred": ["usually"]}, today=TODAY
    )
    assert card.meta["inferred"] == ["usually"]


def test_unset_removes_field_and_inferred_entry(store, vault):
    seed(vault, "activities/Band practice.md",
         activity("Band practice", place="[[Studio]]", inferred=["place"]))
    card = store.update("Band practice", unset=["place"], today=TODAY)
    assert "place" not in card.meta and card.meta["inferred"] == []


def test_unset_refuses_required_field(store, vault):
    seed(vault, "people/Dani.md", person("Dani"))
    with pytest.raises(CardWriteError) as e:
        store.update("Dani", unset=["status"], today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID


def test_update_rejects_name_and_category_changes(store, vault):
    seed(vault, "people/Dani.md", person("Dani"))
    for field, value in (("name", "Robin"), ("category", "group")):
        with pytest.raises(CardWriteError) as e:
            store.update("Dani", set_fields={field: value}, today=TODAY)
        assert code_of(e) == ErrorCode.SCHEMA_INVALID and field in e.value.message


def test_update_rejects_bad_status(store, vault):
    seed(vault, "people/Dani.md", person("Dani"))
    with pytest.raises(CardWriteError) as e:
        store.update("Dani", set_fields={"status": "gone"}, today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID


def test_update_rejects_taken_alias_but_keeps_own(store, vault):
    seed(vault, "people/Dani.md", person("Dani", aliases=["LCD guy"]))
    seed(vault, "people/Robin.md", person("Robin"))
    with pytest.raises(CardWriteError) as e:
        store.update("Robin", set_fields={"aliases": ["LCD guy"]}, today=TODAY)
    assert code_of(e) == ErrorCode.STATE_CONFLICT
    store.update("Dani", set_fields={"aliases": ["LCD guy", "Dan"]}, today=TODAY)


def test_history_appends_dated_line(store, vault):
    seed(vault, "people/Dani.md", person("Dani"), "Friend.")
    card = store.update("Dani", history="moved studio", today=TODAY)
    assert f"## History\n- {TODAY.isoformat()}: moved studio" in card.body
    card = store.update("Dani", history="new phone", today=TODAY)
    assert card.body.count("## History") == 1
    assert card.body.endswith(f"- {TODAY.isoformat()}: moved studio\n- {TODAY.isoformat()}: new phone")


def test_history_dates_use_given_today(store, vault):
    from datetime import date
    seed(vault, "people/Dani.md", person("Dani"))
    card = store.update("Dani", history="moved studio", today=date(2026, 12, 19))
    assert "## History\n- 2026-12-19: moved studio" in card.body


def test_append_body_goes_before_history(store, vault):
    seed(vault, "people/Dani.md", person("Dani"), "Friend.\n\n## History\n- 2026-12-01: met")
    card = store.update("Dani", append_body="Plays bass.", today=TODAY)
    assert card.body == "Friend.\n\nPlays bass.\n\n## History\n- 2026-12-01: met"


def test_append_body_without_history_goes_last(store, vault):
    seed(vault, "people/Dani.md", person("Dani"), "Friend.")
    card = store.update("Dani", append_body="Plays bass.", today=TODAY)
    assert card.body == "Friend.\n\nPlays bass."


def test_history_goes_inside_section_before_next_heading(store, vault):
    seed(vault, "people/Dani.md", person("Dani"), "## History\n- 2026-12-01: met\n\n## Other\nx")
    card = store.update("Dani", history="called", today=TODAY)
    assert card.body == f"## History\n- 2026-12-01: met\n- {TODAY.isoformat()}: called\n\n## Other\nx"


def test_rename_keeps_old_name_as_alias(store, vault, index):
    seed(vault, "people/Dani.md", person("Dani", aliases=["LCD guy"]))
    card = store.rename("Dani", "Daniel", today=TODAY)
    assert not (vault.vault_path / "20-cards/people/Dani.md").exists()
    assert (vault.vault_path / "20-cards/people/Daniel.md").exists()
    assert index.get("Dani").name == "Daniel"
    assert card.name == "Daniel" and card.aliases == ("LCD guy", "Dani")


def test_rename_refuses_existing_target(store, vault):
    seed(vault, "people/Dani.md", person("Dani"))
    seed(vault, "people/Daniel.md", person("Daniel"))
    with pytest.raises(CardWriteError) as e:
        store.rename("Dani", "Daniel", today=TODAY)
    assert code_of(e) == ErrorCode.STATE_CONFLICT


def test_rename_refuses_unlinkable_name(store, vault):
    seed(vault, "people/Dani.md", person("Dani"))
    with pytest.raises(CardWriteError) as e:
        store.rename("Dani", "Dani [old]", today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID and "'['" in e.value.message


def test_rename_to_own_alias_drops_it_from_aliases(store, vault):
    seed(vault, "people/Dani.md", person("Dani", aliases=["Daniel"]))
    card = store.rename("Dani", "Daniel", today=TODAY)
    assert card.aliases == ("Dani",)


def test_update_ambiguous_lists_candidates(store, vault):
    seed(vault, "people/Dani.md", person("Dani", aliases=["LCD guy"]))
    seed(vault, "people/Robin.md", person("Robin", aliases=["LCD guy"]))
    with pytest.raises(CardWriteError) as e:
        store.update("LCD guy", history="x", today=TODAY)
    assert code_of(e) == ErrorCode.AMBIGUOUS_MATCH
    assert "Dani" in e.value.message and "Robin" in e.value.message


def test_link_fields_normalised(store):
    card = store.create("activity", "Band practice", {"with": "Dani", "place": "Studio"}, today=TODAY)
    assert card.meta["with"] == ["[[Dani]]"] and card.meta["place"] == "[[Studio]]"
    card = store.update("Band practice", set_fields={"with": ["Dani", "[[Robin]]"]}, today=TODAY)
    assert card.meta["with"] == ["[[Dani]]", "[[Robin]]"]
    assert card.links["with"] == ("Dani", "Robin")


def test_delete_removes_file_and_index_entry(store, vault, index):
    seed(vault, "people/Dani.md", person("Dani"))
    assert index.get("Dani") is not None
    assert store.delete("Dani") == "20-cards/people/Dani.md"
    assert not (vault.vault_path / "20-cards/people/Dani.md").exists()
    assert index.get("Dani") is None


def test_delete_unknown_and_ambiguous(store, vault):
    seed(vault, "people/Dani.md", person("Dani", aliases=["x"]))
    seed(vault, "people/Robin.md", person("Robin", aliases=["x"]))
    with pytest.raises(CardWriteError) as e:
        store.delete("x")
    assert code_of(e) == ErrorCode.AMBIGUOUS_MATCH
    with pytest.raises(CardWriteError) as e:
        store.delete("Nobody")
    assert code_of(e) == ErrorCode.PATH_NOT_FOUND


def test_not_found_message_lists_suggestions(store, vault):
    seed(vault, "activities/Band practice.md", activity("Band practice"))
    with pytest.raises(CardWriteError) as e:
        store.update("Band practise", history="x", today=TODAY)
    assert code_of(e) == ErrorCode.PATH_NOT_FOUND
    assert e.value.message.endswith("Did you mean: Band practice?")


def test_not_found_without_suggestions(store):
    with pytest.raises(CardWriteError) as e:
        store.update("Nobody", history="x", today=TODAY)
    assert code_of(e) == ErrorCode.PATH_NOT_FOUND and "Did you mean" not in e.value.message


def test_works_with_no_cards_folder(store, vault):
    assert not (vault.vault_path / "20-cards").exists()
    card = store.create("group", "Band", {"kind": "band"}, today=TODAY)
    assert card.path == "20-cards/groups/Band.md"
