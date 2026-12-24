"""Migration of 40-tasks/active/ files into task cards (memory cards, step 4, task 8)."""
from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path

import frontmatter
import pytest

from src.services.cards.index import CardIndex
from src.services.cards.taskbook import TaskBook
from src.services.vault_service import VaultService


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "tasks_to_cards.py"
    spec = importlib.util.spec_from_file_location("tasks_to_cards", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod            # a dataclass looks its module up here
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    return VaultService(root, "Asia/Jerusalem")


def old_task(vault, slug, **meta):
    base = {"type": "task", "name": slug.replace("-", " ").title(), "status": "active", "priority": 3,
            "category": "personal", "created": "2026-01-02", "updated": "2026-01-03"}
    base.update(meta)
    body = base.pop("body", "## Description\n\nDo the thing.\n\n## Change Log\n- 2026-01-02 created\n")
    vault.write_file(f"40-tasks/active/{slug}.md", base, body)


def run(vault, *args):
    return _script().main(["--vault", str(vault.vault_path), *args])


def card(vault, name):
    return frontmatter.load(vault.vault_path / "20-cards" / "activities" / f"{name}.md")


def test_dry_run_writes_nothing(vault, capsys):
    old_task(vault, "pay-rent", due_date="2026-03-01", scheduled_at="2026-03-01T09:00", due_soft="2026-02-27")
    before = sorted(p.relative_to(vault.vault_path) for p in vault.vault_path.rglob("*") if p.is_file())

    assert run(vault) == 0

    out = capsys.readouterr().out
    assert "40-tasks/active/pay-rent.md → task  Pay Rent" in out
    assert "due=2026-03-01 priority=3 tags=task,personal" in out
    assert "dropped: due_soft, scheduled_at" in out
    after = sorted(p.relative_to(vault.vault_path) for p in vault.vault_path.rglob("*") if p.is_file())
    assert after == before


def test_write_maps_fields_and_moves_original(vault):
    old_task(vault, "pay-rent", priority=5, due_date="2026-03-01", category="finance",
             tokens_on_completion=8, google_event_id="evt123",
             scheduled_at="2026-03-01T09:00", due_soft="2026-02-27")
    original = (vault.vault_path / "40-tasks/active/pay-rent.md").read_text()

    assert run(vault, "--write") == 0

    meta = card(vault, "Pay Rent").metadata
    assert meta["type"] == "card" and meta["category"] == "activity" and meta["status"] == "active"
    assert meta["tags"] == ["task", "finance"]
    assert meta["due"] == date(2026, 3, 1)
    assert meta["priority"] == 5 and meta["tokens_on_completion"] == 8
    assert meta["google_event_id"] == "evt123"
    assert not {"scheduled_at", "due_soft", "due_date"} & set(meta)
    assert "## Change Log\n- 2026-01-02 created" in card(vault, "Pay Rent").content
    assert not (vault.vault_path / "40-tasks/active/pay-rent.md").exists()
    assert (vault.vault_path / "40-tasks/migrated/pay-rent.md").read_text() == original

    found = TaskBook.legacy(CardIndex(vault.vault_path).candidates("Pay Rent")[0])
    assert found["metadata"]["due_date"] == "2026-03-01"
    assert found["metadata"]["google_event_id"] == "evt123"


def test_skip_and_as_activity(vault, capsys):
    old_task(vault, "pay-rent", due_date="2026-03-01")
    old_task(vault, "old-idea")
    old_task(vault, "learn-guitar", category="learning", priority=4, due_date="2026-06-01")

    assert run(vault, "--write", "--skip", "Old Idea", "--as-activity", "Learn Guitar") == 0

    assert (vault.vault_path / "40-tasks/active/old-idea.md").exists()
    assert not (vault.vault_path / "20-cards/activities/Old Idea.md").exists()
    meta = card(vault, "Learn Guitar").metadata
    assert meta["tags"] == ["learning"]
    assert not {"due", "priority", "tokens_on_completion"} & set(meta)
    assert (vault.vault_path / "40-tasks/migrated/learn-guitar.md").exists()
    assert "task" in card(vault, "Pay Rent").metadata["tags"]
    assert "→ skip  Old Idea" in capsys.readouterr().out


def test_existing_card_is_not_overwritten(vault, capsys):
    vault.write_file("20-cards/activities/Pay Rent.md",
                     {"type": "card", "category": "activity", "name": "Pay Rent", "status": "active"},
                     "mine")
    old_task(vault, "pay-rent", due_date="2026-03-01")

    assert run(vault, "--write") == 0

    assert card(vault, "Pay Rent").content == "mine"
    assert (vault.vault_path / "40-tasks/active/pay-rent.md").exists()
    assert not (vault.vault_path / "40-tasks/migrated").exists()
    assert "a card of that name exists" in capsys.readouterr().out


def test_bad_values_fall_back_and_unsafe_name_is_reported(vault, capsys):
    old_task(vault, "odd", priority="high", due_date="soon", tokens_on_completion="x")
    old_task(vault, "bad-name", name="Fix [this] #now")

    assert run(vault, "--write") == 0

    meta = card(vault, "Odd").metadata
    assert meta["priority"] == 3 and meta["tokens_on_completion"] == 5 and "due" not in meta
    assert (vault.vault_path / "40-tasks/active/bad-name.md").exists()
    assert "not migrated 40-tasks/active/bad-name.md" in capsys.readouterr().out


def test_as_activity_drops_a_task_tag_the_old_file_already_had(vault):
    old_task(vault, "side-gig", category="dev", tags=["task", "dev"])

    assert run(vault, "--write", "--as-activity", "Side Gig") == 0

    assert card(vault, "Side Gig").metadata["tags"] == ["dev"]
