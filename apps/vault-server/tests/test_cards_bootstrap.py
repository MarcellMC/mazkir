"""Seeding script for Me and people cards (memory cards, step 1, task 9)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import frontmatter
import pytest

from src.services.cards.index import CardIndex
from src.services.vault_service import VaultService


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "cards_bootstrap.py"
    spec = importlib.util.spec_from_file_location("cards_bootstrap", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    return VaultService(root, "Asia/Jerusalem")


@pytest.fixture
def events(tmp_path):
    path = tmp_path / "events"
    path.mkdir()
    return path


def note(vault, name, tags, body="x"):
    vault.write_file(f"60-knowledge/notes/{name}.md", {"type": "knowledge", "name": name, "tags": tags}, body)


def ledger(events, day, *names):
    (events / f"{day}.json").write_text(json.dumps([{"id": f"{day}-{i}", "name": n} for i, n in enumerate(names)]))


def as_map(cands):
    return {c.name: c for c in cands}


def test_candidates_from_notes_and_ledger(vault, events):
    note(vault, "Dana", ["people", "family"])
    note(vault, "Recipe", ["food"])
    note(vault, "Gil", ["person"])
    ledger(events, "2026-12-01", "Shabat at Tali's place", "Gym")
    ledger(events, "2026-12-05", "Visit with Alex", "Tali's place")
    ledger(events, "2026-12-09", "Coffee with Alex and Bob", "Dinner at Tali's Place")
    ledger(events, "2026-12-10", "Lunch with Alex")
    ledger(events, "2026-12-11", "Call with bob")  # lowercase: skipped

    got = as_map(_script().candidates(vault.vault_path, events))

    assert set(got) == {"Dana", "Gil", "Tali", "Alex"}
    assert all(c.category == "person" for c in got.values())
    assert got["Dana"].evidence == ["60-knowledge/notes/Dana.md"]
    assert got["Tali"].evidence == ["2026-12-01", "2026-12-05", "2026-12-09"]
    assert got["Alex"].evidence == ["2026-12-05", "2026-12-09", "2026-12-10"]


def test_ledger_name_needs_three_distinct_days(vault, events):
    # Three mentions, but on two days.
    ledger(events, "2026-12-01", "Lunch with Alex", "Coffee with Alex")
    ledger(events, "2026-12-02", "Lunch with Alex")
    # Same day twice does not make three.
    ledger(events, "2026-12-03", "Walk with Noa", "Dinner with Noa", "Tea with Noa")

    assert _script().candidates(vault.vault_path, events) == []


def test_name_extraction_rules(vault, events):
    for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
        ledger(events, day, "Visit with Éva Cohen", "Brunch with the team", "Dinner at Avi's place")

    got = as_map(_script().candidates(vault.vault_path, events))

    assert set(got) == {"Éva Cohen", "Avi"}


def test_existing_card_not_proposed(vault, events):
    vault.write_file(
        "20-cards/people/Alexander.md",
        {"type": "card", "category": "person", "name": "Alexander", "aliases": ["Alex"], "status": "active"},
        "",
    )
    vault.write_file(
        "20-cards/people/Dana.md",
        {"type": "card", "category": "person", "name": "Dana", "status": "active"},
        "",
    )
    note(vault, "Dana", ["people"])
    note(vault, "Gil", ["people"])
    for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
        ledger(events, day, "Lunch with Alex")

    got = as_map(_script().candidates(vault.vault_path, events))

    assert set(got) == {"Gil"}


def test_no_sources_means_no_candidates(vault, tmp_path):
    assert _script().candidates(vault.vault_path, tmp_path / "missing") == []


def _args(vault, events, *extra):
    return ["--vault", str(vault.vault_path), "--events", str(events), *extra]


def snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_dry_run_writes_nothing(vault, events, capsys):
    note(vault, "Dana", ["people"])
    before = snapshot(vault.vault_path)

    assert _script().main(_args(vault, events)) == 0

    assert snapshot(vault.vault_path) == before
    assert not (vault.vault_path / "20-cards").exists()
    out = capsys.readouterr().out
    assert "Dana" in out and "Me" in out


def test_write_creates_me_once(vault, events):
    script = _script()
    assert script.main(_args(vault, events, "--write")) == 0

    me = vault.vault_path / "20-cards" / "Me.md"
    post = frontmatter.load(me)
    assert post["type"] == "card" and post["category"] == "person"
    assert post["name"] == "Me" and post["status"] == "active"
    assert post["created"] and post["updated"]
    assert CardIndex(vault.vault_path).get("Me") is not None
    assert CardIndex(vault.vault_path).problems == {}

    me.write_text(me.read_text() + "\nHand-written line.\n")
    assert script.main(_args(vault, events, "--write")) == 0
    assert "Hand-written line." in me.read_text()
    assert [p.name for p in (vault.vault_path / "20-cards").rglob("Me*.md")] == ["Me.md"]


def test_write_creates_candidates_as_guesses(vault, events):
    note(vault, "Dana", ["people"])
    for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
        ledger(events, day, "Visit with Alex")

    assert _script().main(_args(vault, events, "--write")) == 0

    dana = frontmatter.load(vault.vault_path / "20-cards" / "people" / "Dana.md")
    assert dana["inferred"] == ["name"]
    assert dana["category"] == "person" and dana["status"] == "active"
    assert dana.content.strip() == "Seeded from: 60-knowledge/notes/Dana.md"
    alex = frontmatter.load(vault.vault_path / "20-cards" / "people" / "Alex.md")
    assert alex.content.strip() == "Seeded from: 2026-12-01, 2026-12-02, 2026-12-03"

    # A second run proposes nothing new and writes no duplicate.
    assert _script().main(_args(vault, events, "--write")) == 0
    assert sorted(p.name for p in (vault.vault_path / "20-cards" / "people").glob("*.md")) == ["Alex.md", "Dana.md"]
    assert CardIndex(vault.vault_path).problems == {}
