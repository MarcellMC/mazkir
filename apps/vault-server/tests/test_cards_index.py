"""Card index (memory cards, step 1, task 2)."""
from __future__ import annotations

import logging
import os
import time

import frontmatter

from src.services.cards.index import CardIndex


def write_card(root, rel, meta, body=""):
    path = root / "20-cards" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(frontmatter.dumps(frontmatter.Post(body, **meta)))


def person(name, **extra):
    return {"type": "card", "category": "person", "name": name, "status": "active", **extra}


def activity(name, **extra):
    return {"type": "card", "category": "activity", "name": name, "status": "active", **extra}


def test_no_folder_is_empty(tmp_path):
    idx = CardIndex(tmp_path)
    assert idx.all() == [] and idx.index_lines() == [] and idx.mentioned_in("anything") == []
    assert idx.names() == [] and idx.problems == {} and idx.get("x") is None
    assert idx.suggestions("x") == [] and idx.belonging_to("x") == [] and idx.linked_from("x") == []


def test_empty_folder_is_empty(tmp_path):
    (tmp_path / "20-cards").mkdir()
    assert CardIndex(tmp_path).all() == []


def test_get_by_alias_and_ambiguity(tmp_path):
    write_card(tmp_path, "people/Dani.md", person("Dani", aliases=["דני", "LCD guy"]))
    write_card(tmp_path, "people/Robin.md", person("Robin", aliases=["LCD guy"]))
    idx = CardIndex(tmp_path)
    assert idx.get("dani").name == "Dani" and idx.get("דני").name == "Dani"
    assert idx.get("LCD guy") is None and len(idx.candidates("lcd guy")) == 2


def test_ambiguous_alias_loads_both_from_text(tmp_path):
    write_card(tmp_path, "people/Dani.md", person("Dani", aliases=["LCD guy"]))
    write_card(tmp_path, "people/Robin.md", person("Robin", aliases=["LCD guy"]))
    idx = CardIndex(tmp_path)
    assert sorted(c.name for c in idx.mentioned_in("called the LCD guy")) == ["Dani", "Robin"]


def test_mentions_whole_words_and_hebrew_prefix(tmp_path):
    write_card(tmp_path, "people/Avi.md", person("Avi", aliases=["אבי"]))
    idx = CardIndex(tmp_path)
    assert [c.name for c in idx.mentioned_in("heading to Avi now")] == ["Avi"]
    assert idx.mentioned_in("aviation news") == []
    assert [c.name for c in idx.mentioned_in("נוסע לאבי")] == ["Avi"]


def test_hebrew_two_letter_prefix_and_limits(tmp_path):
    write_card(tmp_path, "groups/Band.md",
               {"type": "card", "category": "group", "name": "Band", "status": "active",
                "aliases": ["להקה"]})
    idx = CardIndex(tmp_path)
    assert [c.name for c in idx.mentioned_in("ובלהקה")] == ["Band"]
    assert [c.name for c in idx.mentioned_in("להקה")] == ["Band"]
    assert idx.mentioned_in("ולבשלהקה") == []  # three prefix letters is not a prefix
    assert idx.mentioned_in("הלהקות") == []  # not a whole word


def test_latin_alias_takes_no_hebrew_prefix(tmp_path):
    write_card(tmp_path, "people/Avi.md", person("Avi"))
    assert CardIndex(tmp_path).mentioned_in("לAvi") == []


def test_mentions_order_dedup_and_longer_alias_wins(tmp_path):
    write_card(tmp_path, "activities/Mazkir.md", activity("Mazkir"))
    write_card(tmp_path, "activities/Mazkir dev.md", activity("Mazkir dev"))
    write_card(tmp_path, "people/Tal.md", person("Tal"))
    idx = CardIndex(tmp_path)
    names = [c.name for c in idx.mentioned_in("tal and Mazkir dev, then Mazkir, then tal")]
    assert names == ["Tal", "Mazkir dev", "Mazkir"]
    assert [c.name for c in idx.mentioned_in("working on mazkir dev")] == ["Mazkir dev"]


def test_short_aliases_never_match_in_text(tmp_path):
    write_card(tmp_path, "people/Al.md", person("Al", aliases=["אל"]))
    idx = CardIndex(tmp_path)
    assert idx.mentioned_in("Al said hi, אל") == []
    assert idx.get("Al").name == "Al"


def test_malformed_card_is_skipped_not_fatal(tmp_path, caplog):
    write_card(tmp_path, "people/Good.md", person("Good"))
    (tmp_path / "20-cards/people/Bad.md").write_text("---\nname: [unclosed\n---\n")
    idx = CardIndex(tmp_path)
    with caplog.at_level(logging.WARNING):
        assert [c.name for c in idx.all()] == ["Good"]
        idx.all()
    assert "20-cards/people/Bad.md" in idx.problems
    warned = [r for r in caplog.records if "20-cards/people/Bad.md" in r.getMessage()]
    assert len(warned) == 1  # once per rebuild, not once per call


def test_invalid_schema_is_skipped_with_problems(tmp_path):
    write_card(tmp_path, "people/Good.md", person("Good"))
    write_card(tmp_path, "people/NoName.md", {"type": "card", "category": "person", "status": "active"})
    write_card(tmp_path, "people/Odd.md", {"type": "card", "category": "alien", "name": "Odd",
                                           "status": "active"})
    idx = CardIndex(tmp_path)
    assert [c.name for c in idx.all()] == ["Good"]
    assert set(idx.problems) == {"20-cards/people/NoName.md", "20-cards/people/Odd.md"}
    assert all(idx.problems.values())


def test_hand_edit_is_seen_without_restart(tmp_path):
    write_card(tmp_path, "people/Tal.md", person("Tal"))
    idx = CardIndex(tmp_path)
    assert idx.get("Tal").aliases == ()
    time.sleep(0.01)
    write_card(tmp_path, "people/Tal.md", person("Tal", aliases=["טל"]))
    assert idx.get("טל").name == "Tal"


def test_new_and_deleted_files_are_seen(tmp_path):
    write_card(tmp_path, "people/Tal.md", person("Tal"))
    idx = CardIndex(tmp_path)
    assert idx.refresh() is True and idx.refresh() is False and idx.refresh(force=True) is True
    write_card(tmp_path, "people/Noa.md", person("Noa"))
    assert idx.get("Noa") is not None
    (tmp_path / "20-cards/people/Tal.md").unlink()
    assert idx.get("Tal") is None


def test_retired_leaves_index_but_resolves(tmp_path):
    write_card(tmp_path, "activities/Old job.md",
               {"type": "card", "category": "activity", "name": "Old job", "status": "retired"})
    idx = CardIndex(tmp_path)
    assert idx.index_lines() == [] and idx.mentioned_in("the old job") == []
    assert idx.names() == [] and idx.all() == [] and len(idx.all(include_retired=True)) == 1
    assert idx.get("Old job").status == "retired"


def test_suggestions_for_near_miss(tmp_path):
    write_card(tmp_path, "activities/Band practice.md", activity("Band practice"))
    idx = CardIndex(tmp_path)
    assert idx.get("band practise") is None
    assert [c.name for c in idx.suggestions("band practise")] == ["Band practice"]
    assert idx.suggestions("dentist") == []


def test_suggestions_by_stem_and_limit(tmp_path):
    write_card(tmp_path, "activities/Run.md", activity("Run"))
    write_card(tmp_path, "activities/Walk dogs.md", activity("Walk dogs"))
    idx = CardIndex(tmp_path)
    assert [c.name for c in idx.suggestions("runs")] == ["Run"]
    assert [c.name for c in idx.suggestions("walking dog")] == ["Walk dogs"]
    for n in ("Band a", "Band b", "Band c", "Band d"):
        write_card(tmp_path, f"activities/{n}.md", activity(n))
    assert len(idx.suggestions("Band", limit=2)) <= 2


def test_index_line_and_reverse_links(tmp_path):
    write_card(tmp_path, "activities/Mazkir dev.md", activity("Mazkir dev", tags=["dev", "personal"]))
    write_card(tmp_path, "activities/Image sending.md",
               activity("Image sending", belongs_to="[[Mazkir dev]]"))
    idx = CardIndex(tmp_path)
    assert idx.index_line(idx.get("Mazkir dev")) == "Mazkir dev · activity · #dev #personal"
    assert [c.name for c in idx.belonging_to("Mazkir dev")] == ["Image sending"]
    assert idx.linked_from("Mazkir dev")[0][0] == "belongs_to"
    assert idx.linked_from("Mazkir dev")[0][1].name == "Image sending"


def test_index_line_with_aliases_and_dropped_parts(tmp_path):
    write_card(tmp_path, "people/Dani.md", person("Dani", aliases=["דני", "LCD guy"], tags=["work"]))
    write_card(tmp_path, "people/Noa.md", person("Noa"))
    idx = CardIndex(tmp_path)
    assert idx.index_line(idx.get("Dani")) == "Dani (דני, LCD guy) · person · #work"
    assert idx.index_line(idx.get("Noa")) == "Noa · person"


def test_index_lines_sorted_and_skip_done_retired(tmp_path):
    write_card(tmp_path, "people/Zed.md", person("Zed"))
    write_card(tmp_path, "activities/Beta.md", activity("Beta"))
    write_card(tmp_path, "activities/Alpha.md", activity("Alpha", status="paused"))
    write_card(tmp_path, "activities/Gone.md", activity("Gone", status="done"))
    idx = CardIndex(tmp_path)
    assert idx.index_lines() == ["Alpha · activity · paused", "Beta · activity", "Zed · person"]
    assert idx.names() == ["Alpha", "Beta", "Zed"]       # the same set the router is shown


def test_names_are_unique(tmp_path):
    write_card(tmp_path, "people/Dani.md", person("Dani"))
    write_card(tmp_path, "activities/Dani.md", activity("Dani"))
    write_card(tmp_path, "activities/Old.md", activity("Old", status="retired"))
    assert CardIndex(tmp_path).names() == ["Dani"]


def test_links_resolve_through_unquoted_yaml_and_aliases(tmp_path):
    (tmp_path / "20-cards/activities").mkdir(parents=True)
    (tmp_path / "20-cards/activities/Sub.md").write_text(
        "---\ntype: card\ncategory: activity\nname: Sub\nstatus: active\nbelongs_to: [[Mazkir dev]]\n---\n")
    write_card(tmp_path, "activities/Mazkir dev.md", activity("Mazkir dev", aliases=["mzk"]))
    idx = CardIndex(tmp_path)
    assert [c.name for c in idx.belonging_to("Mazkir dev")] == ["Sub"]
    assert [c.name for c in idx.belonging_to("mzk")] == ["Sub"]


def test_renamed_card_keeps_mtime_but_is_seen(tmp_path):
    write_card(tmp_path, "people/Tal.md", person("Tal"))
    idx = CardIndex(tmp_path)
    assert idx.get("Tal").path == "20-cards/people/Tal.md"
    (tmp_path / "20-cards/people").mkdir(exist_ok=True)
    os.rename(tmp_path / "20-cards/people/Tal.md", tmp_path / "20-cards/people/Tal Cohen.md")
    assert idx.get("Tal").path == "20-cards/people/Tal Cohen.md"


def test_edit_with_older_mtime_is_seen(tmp_path):
    write_card(tmp_path, "people/Tal.md", person("Tal"))
    path = tmp_path / "20-cards/people/Tal.md"
    old = path.stat().st_mtime_ns
    idx = CardIndex(tmp_path)
    assert idx.get("Tal").aliases == ()
    write_card(tmp_path, "people/Tal.md", person("Tal", aliases=["טל"]))
    os.utime(path, ns=(old, old))
    assert idx.get("טל").name == "Tal"


def test_index_line_says_done_with_its_date(tmp_path):
    from datetime import date, timedelta

    done = date.today() - timedelta(days=2)
    write_card(tmp_path, "activities/Send the March invoice.md",
               activity("Send the March invoice", status="done", tags=["task"], done=done))
    write_card(tmp_path, "activities/Undated.md", activity("Undated", status="done"))
    idx = CardIndex(tmp_path)
    assert idx.index_line(idx.get("Send the March invoice")) == (
        f"Send the March invoice · activity · #task · done {done.isoformat()}"
    )
    assert idx.index_line(idx.get("Undated")) == "Undated · activity · done"
    assert f"Send the March invoice · activity · #task · done {done.isoformat()}" in idx.index_lines()


def test_index_line_says_paused(tmp_path):
    write_card(tmp_path, "activities/Guitar.md", activity("Guitar", status="paused", tags=["task"]))
    write_card(tmp_path, "activities/Running.md", activity("Running"))
    idx = CardIndex(tmp_path)
    assert idx.index_line(idx.get("Guitar")) == "Guitar · activity · #task · paused"
    assert idx.index_line(idx.get("Running")) == "Running · activity"


def place(name, **extra):
    return {"type": "card", "category": "place", "name": name, "status": "active", **extra}


def test_index_finds_place_card_by_place_id(tmp_path, caplog):
    write_card(tmp_path, "places/Corner Café.md", place("Corner Café", place_id="corner-cafe"))
    write_card(tmp_path, "places/Old Café.md", place("Old Café", place_id="old-cafe", status="retired"))
    write_card(tmp_path, "places/Hand made.md", place("Hand made"))
    write_card(tmp_path, "places/Paused.md", place("Paused", place_id="paused", status="paused"))
    idx = CardIndex(tmp_path)
    assert idx.place_card("corner-cafe").name == "Corner Café"
    assert idx.place_card("old-cafe") is None
    assert idx.place_card("paused").name == "Paused"
    assert idx.place_card("nope") is None
    assert {c.name for c in idx.place_cards()} == {"Corner Café", "Hand made", "Paused"}


def test_duplicate_place_id_first_path_wins_and_logs(tmp_path, caplog):
    write_card(tmp_path, "places/B.md", place("B", place_id="same"))
    write_card(tmp_path, "places/A.md", place("A", place_id="same"))
    idx = CardIndex(tmp_path)
    with caplog.at_level(logging.WARNING):
        assert idx.place_card("same").name == "A"
    assert "same" in caplog.text and "places/B.md" in caplog.text
