"""scripts/tags_seed.py: a draft tag list from real usage, installed only on request (tags spec §8)."""
from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest
import yaml

from src.config import settings
from src.services.tags import SYSTEM_TAGS, TagList, _parse

MATRIX = """\
version: 2
activities:
  sleep:    { share: 40 }
  dev:      { share: 30 }
  meetings: { share: 20 }
  house:    { share: 10 }
categories:
  personal: { share: 60 }
  house:    { share: 40 }
"""


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "tags_seed.py"
    spec = importlib.util.spec_from_file_location("tags_seed", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def no_live_data(tmp_path, monkeypatch):
    """Even a forgotten --vault or --data must not reach the real vault or data folder."""
    monkeypatch.setattr(settings, "events_data_path", tmp_path / "default-data" / "events")
    monkeypatch.setattr(settings, "vault_path", tmp_path / "default-vault")


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    (root / "00-system").mkdir(parents=True)
    return root


def note(vault: Path, rel: str, body: str = "", **meta) -> Path:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    head = f"---\n{yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)}---\n" if meta else ""
    path.write_text(head + body, encoding="utf-8")
    return path


def draft(mod, vault: Path, capsys) -> tuple[str, dict]:
    assert mod.main(["--vault", str(vault)]) == 0
    text = capsys.readouterr().out
    raw = yaml.safe_load(text)
    _parse(raw)                     # the draft is a valid list as printed
    return text, raw["tags"]


def test_seed_groups_variants_under_first_used_form(vault, capsys):
    mod = _script()
    note(vault, "60-knowledge/notes/a.md", "x\n", created="2021-01-05", tags=["Recipe"])
    note(vault, "60-knowledge/notes/b.md", "x\n", created="2022-02-01", tags=["recipes"])
    note(vault, "60-knowledge/notes/c.md", "cooked #recipe again\n", created="2023-03-01")
    # The plural came first, but the group is still under the singular.
    note(vault, "60-knowledge/notes/d.md", "#books to get\n", created="2020-01-01")
    note(vault, "60-knowledge/notes/e.md", "a #book\n", created="2024-01-01")
    # -ing and -ment forms go under their stem when the stem is in use.
    note(vault, "60-knowledge/notes/f.md", "#reading and #read\n", created="2022-05-05")
    note(vault, "60-knowledge/notes/g.md", "#settlement #settle\n", created="2022-05-05")
    # No stem in use: its own tag.
    note(vault, "60-knowledge/notes/h.md", "#news today\n", created="2022-05-05")
    # Not read: conversation logs, templates, code, URLs.
    note(vault, "00-system/conversations/2026-01-01/1.md", "#chatonly\n")
    note(vault, "00-system/templates/t.md", "#templateonly\n")
    note(vault, "60-knowledge/notes/i.md", "```\n#codeonly\n```\nsee https://example.org/p#urlonly\n")

    text, tags = draft(mod, vault, capsys)

    assert tags["Recipe"] == {"variants": ["recipes"]}
    assert "recipe" not in tags and "recipes" not in tags
    assert tags["book"] == {"variants": ["books"]}
    assert tags["read"] == {"variants": ["reading"]}
    assert tags["settle"] == {"variants": ["settlement"]}
    assert tags["news"] in ({}, None)
    for absent in ("chatonly", "templateonly", "codeonly", "urlonly"):
        assert absent not in tags
    # Counts are comments: the Recipe group is used in three notes, one of them as "recipes".
    line = next(ln for ln in text.splitlines() if ln.startswith("  Recipe:"))
    assert "3 notes" in line and "recipes 1" in line


def test_seed_adds_parents_and_system_tags(vault, capsys):
    mod = _script()
    note(vault, "60-knowledge/notes/a.md", "a film #explore/film/noir\n", tags=["idea"])
    note(vault, "40-tasks/active/t.md", "x\n", tags=["task", "chores"])

    _text, tags = draft(mod, vault, capsys)

    assert "explore/film/noir" in tags and "explore/film" in tags and "explore" in tags
    for system in SYSTEM_TAGS:
        assert tags[system]["about"].startswith("system: ")
    assert tags["green"]["about"] == "reserved; kept on a block, never routed"
    assert tags["explore"]["about"].startswith("input")
    assert tags["idea"]["about"].startswith("processing")
    assert tags["create"]["about"].startswith("output")
    assert tags["dev"]["about"].startswith("software work")
    # The Explore board's column tags are listed, so the cleanup can write them.
    for column in ("watch", "read", "listen", "play"):
        assert f"explore/{column}" in tags
    # Each names the list it is, so "my watch list" finds explore/watch (ruling R11).
    assert tags["explore/watch"]["about"] == "the watch list: films, videos"
    assert tags["explore/read"]["about"] == "the reading list: books, articles"
    assert tags["explore/listen"]["about"] == "music and podcasts to listen to"
    assert tags["explore/play"]["about"] == "games to play"


def test_seed_includes_every_matrix_key(vault, capsys, caplog):
    mod = _script()
    (vault / "00-system" / "time-matrix.yaml").write_text(MATRIX, encoding="utf-8")
    # "meeting" is in use, but the matrix says "meetings": the matrix key stays the key.
    note(vault, "60-knowledge/notes/a.md", "#meeting notes, #sleeping badly, #meet up\n")

    text, tags = draft(mod, vault, capsys)

    for key in ("sleep", "dev", "meetings", "house", "personal"):
        assert key in tags
    assert tags["meetings"]["variants"] == ["meeting"]
    assert tags["sleep"]["variants"] == ["sleeping"]
    assert "meeting" not in tags
    assert tags["meet"] in ({}, None)            # not the parent of the matrix key's form

    # Installed, the Task 1 check finds every matrix key.
    src = vault.parent / "draft.yaml"
    src.write_text(text, encoding="utf-8")
    assert mod.main(["--vault", str(vault), "--write", "--from", str(src)]) == 0
    caplog.set_level(logging.WARNING, logger="src.services.tags")
    keys = TagList(vault).activity_keys()
    assert keys == {"sleep", "dev", "meetings", "house"}
    assert "missing from the tag list" not in caplog.text


def test_seed_refuses_to_overwrite(vault, tmp_path, capsys):
    mod = _script()
    target = vault / "00-system" / "tags.yaml"
    first = tmp_path / "first.yaml"
    first.write_text("# mine\nversion: 1\ntags:\n  dev: {}\n", encoding="utf-8")
    second = tmp_path / "second.yaml"
    second.write_text("version: 1\ntags:\n  dev: {}\n  music: {}\n", encoding="utf-8")
    data = tmp_path / "data"

    # --write needs a reviewed draft.
    assert mod.main(["--vault", str(vault), "--write"]) == 2
    assert not target.exists()

    # A malformed draft is refused.
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: 1\ntags:\n  a: {variants: [b]}\n  b: {}\n", encoding="utf-8")
    assert mod.main(["--vault", str(vault), "--write", "--from", str(bad)]) == 1
    assert not target.exists()

    # Installed byte for byte, comments kept.
    assert mod.main(["--vault", str(vault), "--data", str(data), "--write", "--from", str(first)]) == 0
    assert target.read_bytes() == first.read_bytes()

    # An existing list is never replaced without --force.
    assert mod.main(["--vault", str(vault), "--data", str(data), "--write", "--from", str(second)]) == 1
    assert target.read_bytes() == first.read_bytes()
    assert not (data / "backups").exists()

    # --out never writes over the installed list either.
    assert mod.main(["--vault", str(vault), "--out", str(target), "--force"]) == 2
    assert target.read_bytes() == first.read_bytes()

    # With --force, the old list is backed up first.
    capsys.readouterr()
    assert mod.main(["--vault", str(vault), "--data", str(data), "--write", "--from", str(second),
                     "--force"]) == 0
    assert target.read_bytes() == second.read_bytes()
    backups = list((data / "backups").glob("tags-seed-*/tags.yaml"))
    assert len(backups) == 1 and backups[0].read_bytes() == first.read_bytes()


def test_seed_out_writes_a_draft_and_refuses_to_overwrite_it(vault, tmp_path, capsys):
    mod = _script()
    note(vault, "60-knowledge/notes/a.md", "#piano\n")
    out = tmp_path / "drafts" / "tags-draft.yaml"
    assert mod.main(["--vault", str(vault), "--out", str(out)]) == 0
    assert "piano" in yaml.safe_load(out.read_text(encoding="utf-8"))["tags"]
    before = out.read_bytes()
    assert mod.main(["--vault", str(vault), "--out", str(out)]) == 1
    assert out.read_bytes() == before
    assert not (vault / "00-system" / "tags.yaml").exists()


# -- known variants and folds (ruling R14) -------------------------------------

def test_known_variants_go_under_their_tag(vault, capsys):
    mod = _script()
    note(vault, "60-knowledge/notes/a.md", "fixed it #development and #developing\n")
    note(vault, "60-knowledge/notes/b.md", "#learning a lot, #learn more\n")
    note(vault, "60-knowledge/notes/c.md", "#notes and #note, #reviews and #review\n")
    note(vault, "60-knowledge/notes/d.md", "#articles only\n")

    _text, tags = draft(mod, vault, capsys)

    assert "development" not in tags and "developing" not in tags
    assert {"development", "developing"} <= set(tags["dev"]["variants"])
    assert tags["learn"]["variants"] == ["learning"] and "learning" not in tags
    assert tags["note"]["variants"] == ["notes"]
    assert tags["review"]["variants"] == ["reviews"]
    # The canonical form is not in use: the variant stays its own tag.
    assert "articles" in tags and "article" not in tags


def test_fold_puts_children_under_a_parent(vault, capsys):
    mod = _script()
    note(vault, "60-knowledge/notes/a.md", "played #guitar, then #chords and #guitars\n")
    note(vault, "20-cards/activities/Guitar practice.md", "x\n", type="card", tags=["habit", "guitar"])
    note(vault, "60-knowledge/notes/b.md", "#band practice\n")

    fold = "music:guitar,piano,drums,bass,sound-engineering,chords,remix"
    assert mod.main(["--vault", str(vault), "--fold", fold, "--fold", "explore:podcast"]) == 0
    text = capsys.readouterr().out
    tags = yaml.safe_load(text)["tags"]
    _parse({"version": 1, "tags": tags})

    assert "music" in tags
    for child in ("guitar", "piano", "drums", "bass", "chords", "remix"):
        assert f"music/{child}" in tags, child
        assert child not in tags, child
    # A flat tag's own variants come along.
    assert tags["music/guitar"]["variants"] == ["guitar", "guitars"]
    assert tags["music/chords"]["variants"] == ["chords"]
    assert tags["music/piano"]["variants"] == ["piano"]
    assert tags["music/sound-engineering"]["variants"] == [
        "sound-engineering", "sound_engineering", "soundengineering"]
    assert "band" in tags                                # not folded: it names a group
    assert tags["explore/podcast"]["variants"] == ["podcast"]   # --fold repeats
    # The fold's tag loads as the list: #guitar is music/guitar.
    (vault / "00-system" / "tags.yaml").write_text(text, encoding="utf-8")
    from src.services.tags import TagList
    assert TagList(vault).normalize("#Guitar") == "music/guitar"


def test_a_bad_fold_is_a_wrong_argument(vault, capsys):
    mod = _script()
    assert mod.main(["--vault", str(vault), "--fold", "music"]) == 2
    assert mod.main(["--vault", str(vault), "--fold", ":guitar"]) == 2


def test_fold_is_for_a_draft_not_an_install(vault, tmp_path, capsys):
    mod = _script()
    src = tmp_path / "d.yaml"
    src.write_text("version: 1\ntags: {}\n", encoding="utf-8")
    assert mod.main(["--vault", str(vault), "--write", "--from", str(src), "--fold", "music:guitar"]) == 2
    assert not (vault / "00-system" / "tags.yaml").exists()
