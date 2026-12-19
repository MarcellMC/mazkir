"""Card model and schema (memory cards, step 1, task 1)."""
from __future__ import annotations

import pytest

from src.services.cards.model import (
    CardError,
    card_filename,
    name_key,
    parse_card,
    validate_metadata,
    wikilink_targets,
)


def test_parse_minimal_activity():
    card = parse_card("20-cards/activities/Band practice.md",
                      {"type": "card", "category": "activity", "name": "Band practice",
                       "status": "active", "aliases": ["rehearsal"], "tags": ["music"],
                       "with": ["[[The band]]"], "belongs_to": "[[Music]]"}, "Body.")
    assert card.name == "Band practice" and card.category == "activity"
    assert card.links["with"] == ("The band",) and card.links["belongs_to"] == ("Music",)
    assert card.aliases == ("rehearsal",) and card.tags == ("music",)


def test_validate_reports_each_problem():
    problems = validate_metadata({"type": "note", "category": "thing", "status": "gone"}, folder="people")
    assert any("type" in p for p in problems)
    assert any("category" in p for p in problems)
    assert any("name" in p for p in problems)
    assert any("status" in p for p in problems)


def test_category_must_match_folder():
    meta = {"type": "card", "category": "person", "name": "X", "status": "active"}
    assert validate_metadata(meta, folder="activities")
    assert validate_metadata(meta, folder="people") == []
    assert validate_metadata(meta, folder=None) == []      # top of 20-cards, e.g. Me.md


def test_habit_fields_only_on_activities():
    meta = {"type": "card", "category": "person", "name": "X", "status": "active", "streak": 3}
    assert any("streak" in p for p in validate_metadata(meta, folder="people"))


def test_wikilink_targets_forms():
    assert wikilink_targets("[[A]]") == ("A",)
    assert wikilink_targets(["[[A|alias]]", "[[B]]"]) == ("A", "B")
    assert wikilink_targets("A") == ("A",) and wikilink_targets(None) == ()


def test_card_filename_sanitises():
    assert card_filename("Work: day/night") == "Work- day-night.md"
    assert card_filename(".hidden") == "hidden.md"


def _meta(**extra):
    return {"type": "card", "category": "activity", "name": "X", "status": "active", **extra}


def test_missing_status_is_a_problem_not_a_default():
    meta = _meta()
    del meta["status"]
    assert any("status" in p for p in validate_metadata(meta, folder="activities"))


def test_list_fields_must_be_lists():
    for key in ("aliases", "tags", "inferred"):
        assert any(key in p for p in validate_metadata(_meta(**{key: "oops"}), folder=None))


def test_unknown_keys_pass():
    assert validate_metadata(_meta(favourite_colour="green"), folder="activities") == []


def test_task_fields_rejected_off_activities_and_allowed_on_them():
    person = {**_meta(due="2026-12-20"), "category": "person"}
    assert any("due" in p for p in validate_metadata(person, folder="people"))
    assert validate_metadata(_meta(due="2026-12-20", streak=2), folder="activities") == []


def test_parse_card_raises_with_problems():
    with pytest.raises(CardError) as exc:
        parse_card("20-cards/people/X.md", {"type": "card", "category": "place", "name": "X",
                                            "status": "active"}, "")
    assert exc.value.problems


def test_parse_card_top_level_and_unquoted_wikilinks():
    # `home: [[Flat]]` unquoted is parsed by YAML as a nested list.
    card = parse_card("20-cards/Me.md",
                      {"type": "card", "category": "person", "name": "Me", "status": "active",
                       "home": [["Flat"]]}, "")
    assert card.path == "20-cards/Me.md" and card.links["home"] == ("Flat",)
    assert card.meta["name"] == "Me" and card.body == ""


def test_name_key_folds_case_and_whitespace():
    assert name_key("  Band   PRACTICE ") == "band practice"
