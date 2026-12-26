"""The owner's tag list (00-system/tags.yaml)."""
import logging
import os

import pytest

from src.services.tags import SYSTEM_TAGS, TagList

LIST = """\
# my tags
version: 1
tags:
  dev:           { about: "software work", variants: [development] }
  learn:         { variants: [learning] }
  task:          { variants: [tasks] }
  piano:         { variants: [keys] }
  music:         {}
  explore:       { about: "input" }
  explore/watch: {}
  explore/read:  {}
  עברית:         {}
  Obsidian:      {}
"""

MATRIX = """\
activities:
  dev: {share: 60}
  piano: {share: 40}
categories:
  work: {share: 100}
"""


def make(tmp_path, text=LIST):
    (tmp_path / "00-system").mkdir(parents=True, exist_ok=True)
    if text is not None:
        (tmp_path / "00-system" / "tags.yaml").write_text(text, encoding="utf-8")
    return TagList(tmp_path)


def test_normalize_keys_variants_and_hash(tmp_path):
    tags = make(tmp_path)
    assert tags.active()
    assert tags.normalize("#Development") == "dev"
    assert tags.normalize("tasks") == "task"
    assert tags.normalize("piano") == "piano"
    assert tags.normalize("cooking") is None
    assert tags.normalize("habit") == "habit"
    assert tags.normalize("") is None


def test_missing_or_malformed_file_passes_through(tmp_path, caplog):
    tags = make(tmp_path, None)
    assert not tags.active()
    assert tags.normalize("piano") is None
    assert tags.prompt_lines() == []
    assert tags.closest("piano") == []

    bad = tmp_path / "bad"
    clash = make(bad, "version: 1\ntags:\n  a: {variants: [b]}\n  b: {}\n")
    with caplog.at_level(logging.ERROR):
        assert not clash.active()
    assert any(r.levelno == logging.ERROR for r in caplog.records)

    caplog.clear()
    junk = make(tmp_path / "junk", "tags: [unclosed\n  - : :")
    with caplog.at_level(logging.ERROR):
        assert not junk.active()
        assert junk.normalize("anything") is None
    assert any(r.levelno == logging.ERROR for r in caplog.records)


def test_case_and_script(tmp_path):
    tags = make(tmp_path)
    assert tags.normalize("OBSIDIAN") == "Obsidian"
    assert tags.normalize("#obsidian") == "Obsidian"
    assert tags.normalize("עברית") == "עברית"
    assert tags.normalize("#עברית") == "עברית"


def test_children_and_parent_of_slash_tags(tmp_path):
    tags = make(tmp_path)
    assert tags.children("explore") == ["explore/watch", "explore/read"]
    assert tags.children("#Explore") == ["explore/watch", "explore/read"]
    assert tags.children("dev") == []
    assert tags.children("nothing") == []


def test_children_match_parent_case_and_variant_insensitively(tmp_path):
    tags = make(tmp_path, LIST + "  Explore/listen: {}\n  development/x: {}\n")
    assert tags.children("explore") == ["explore/watch", "explore/read", "Explore/listen"]
    assert tags.children("EXPLORE") == tags.children("explore")
    assert tags.children("dev") == ["development/x"]
    assert tags.children("development") == ["development/x"]


def test_closest_by_spelling_and_prefix(tmp_path):
    tags = make(tmp_path)
    assert tags.closest("pianno") == ["piano"]
    assert tags.closest("dev-session") == ["dev"]
    assert tags.closest("cooking") == []
    assert tags.closest("piano") == []  # known: nothing to suggest
    assert len(tags.closest("explor", n=3)) <= 3 and tags.closest("explor")[0] == "explore"


def test_prompt_lines(tmp_path):
    lines = make(tmp_path).prompt_lines()
    assert lines[0] == "dev — software work"
    assert "learn" in lines
    assert "explore — input" in lines


def test_add_appends_with_parent_and_is_idempotent(tmp_path):
    tags = make(tmp_path)
    path = tmp_path / "00-system" / "tags.yaml"
    assert tags.add("#create/write") == "create/write"
    assert tags.normalize("create") == "create"
    assert tags.normalize("create/write") == "create/write"
    after = path.read_text(encoding="utf-8")
    assert after.startswith(LIST)  # existing text, comment and order untouched
    assert after.index("  create:") < after.index("  create/write:")

    assert tags.add("create/write") == "create/write"
    assert tags.add("Development") == "dev"
    assert tags.add("habit") == "habit"
    assert path.read_text(encoding="utf-8") == after
    assert list(tags.prompt_lines())[:2] == ["dev — software work", "learn"]
    assert not list(tmp_path.glob("00-system/.*tmp"))


def test_add_falls_back_to_dump_for_flow_style(tmp_path):
    tags = make(tmp_path, "version: 1\ntags: {dev: {}, learn: {}}\n")
    assert tags.add("explore/listen") == "explore/listen"
    fresh = TagList(tmp_path)
    assert list(fresh._refresh().entries) == ["dev", "learn", "explore", "explore/listen"]


def test_add_without_a_list_writes_nothing(tmp_path):
    tags = make(tmp_path, None)
    assert tags.add("#piano") == "piano"
    assert not (tmp_path / "00-system" / "tags.yaml").exists()


def test_hand_edit_is_seen_without_restart(tmp_path):
    tags = make(tmp_path)
    assert tags.normalize("cooking") is None
    path = tmp_path / "00-system" / "tags.yaml"
    st = path.stat()
    path.write_text(LIST + "  cooking: {}\n", encoding="utf-8")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))  # same mtime: the size still differs
    assert tags.normalize("cooking") == "cooking"
    path.unlink()
    assert not tags.active()


def test_owner_typed_matches_hashtag_or_whole_word(tmp_path):
    tags = make(tmp_path)
    assert tags.owner_typed("piano", "played #piano tonight")
    assert tags.owner_typed("piano", "Piano practice")
    assert not tags.owner_typed("piano", "two pianos in the hall")
    assert tags.owner_typed("piano", "some keys time")  # a variant word counts for its key
    assert tags.owner_typed("dev", "started development early")
    assert not tags.owner_typed("music", "played #piano")
    assert not tags.owner_typed("piano", None)
    assert not tags.owner_typed("piano", "")
    assert tags.owner_typed("cooking", "#cooking dinner")  # unlisted tags work too


def test_time_matrix_keys_missing_from_list_warn(tmp_path, caplog):
    tags = make(tmp_path)
    (tmp_path / "00-system" / "time-matrix.yaml").write_text(MATRIX, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert tags.activity_keys() == frozenset({"dev", "piano"})
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1 and "work" in warned[0] and "dev" not in warned[0]

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        tags.activity_keys()  # unchanged: no repeat warning
    assert not caplog.records


def test_activity_keys_without_matrix_is_empty(tmp_path):
    assert make(tmp_path).activity_keys() == frozenset()


def test_system_tags_constant():
    assert SYSTEM_TAGS == frozenset({"habit", "task", "daily", "goal", "moc"})
