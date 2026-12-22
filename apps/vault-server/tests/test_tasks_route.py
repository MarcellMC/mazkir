"""Tests for /tasks slug resolution and the PATCH completion's name fallback.

The routes run on task cards (tests/test_tasks_routes_cards.py covers each route);
this file pins the slug rule: a whole filename stem or name, never a prefix.
"""
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src.services.cards.model import parse_card


def by_slug(cards, slug):
    # Lazy import: importing src.main at module level would initialize tracing
    # during pytest collection and leak a global TracerProvider into other tests.
    import src.main  # noqa: F401 — break circular import (main imports route modules)
    from src.api.routes.tasks import _by_slug
    return _by_slug(cards, slug)


def card(name, status="active"):
    meta = {"type": "card", "category": "activity", "name": name, "status": status, "tags": ["task"]}
    return parse_card(f"20-cards/activities/{name}.md", meta, "")


LONG = card("Write the long quarterly overview of every open supplier contract")
GROCERIES = card("Buy groceries")
GROCERIES_LIST = card("Buy groceries list")


class TestBySlug:
    def test_exact_stem_match(self):
        assert by_slug([LONG, GROCERIES], "Buy groceries") is GROCERIES

    def test_case_is_ignored(self):
        assert by_slug([LONG, GROCERIES], "buy groceries") is GROCERIES

    def test_a_prefix_is_no_match(self):
        # The bot sends whole slugs; a long one is keyed by a hash it resolves itself.
        assert by_slug([LONG, GROCERIES], "Write the long quarterly overview of every") is None
        assert by_slug([GROCERIES, GROCERIES_LIST], "Buy grocerie") is None

    def test_exact_match_wins_over_a_longer_stem(self):
        assert by_slug([GROCERIES_LIST, GROCERIES], "Buy groceries") is GROCERIES

    def test_name_when_no_stem_matches(self):
        renamed = parse_card("20-cards/activities/groceries.md", {
            "type": "card", "category": "activity", "name": "Weekly shop", "status": "active",
            "tags": ["task"]}, "")
        assert by_slug([renamed, GROCERIES], "weekly shop") is renamed

    def test_no_match_returns_none(self):
        assert by_slug([GROCERIES], "nonexistent") is None
        assert by_slug([GROCERIES], "") is None


@pytest.fixture
def client(tmp_path):
    from src.main import app  # lazy: see by_slug note above
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.cards.taskbook import TaskBook
    from src.services.vault_service import VaultService

    (tmp_path / "AGENTS.md").write_text("# agents")
    vault = VaultService(tmp_path, "Asia/Jerusalem")
    vault.write_file("00-system/motivation-tokens.md", {"total_tokens": 0, "all_time_tokens": 0}, "")
    index = CardIndex(tmp_path)
    vault.attach_task_book(TaskBook(vault, index, CardStore(vault, index), "Asia/Jerusalem"))
    vault.write_file(
        "20-cards/activities/Buy groceries.md",
        {"type": "card", "category": "activity", "name": "Buy groceries", "status": "active",
         "tags": ["task"], "aliases": ["groceries run"]},
        "",
    )
    with patch("src.api.routes.tasks.get_vault", return_value=vault), \
         patch("src.api.routes.tasks.get_calendar", return_value=None):
        yield TestClient(app)


class TestCompleteTask:
    def test_patch_resolves_slug(self, client):
        resp = client.patch("/tasks/Buy groceries", json={"completed": True})
        assert resp.status_code == 200
        assert resp.json() == {
            "task_name": "Buy groceries",
            "tokens_earned": 5,
            "archive_path": "20-cards/activities/Buy groceries.md",
        }

    def test_patch_falls_back_to_name(self, client):
        resp = client.patch("/tasks/groceries run", json={"completed": True})
        assert resp.status_code == 200
        assert resp.json()["task_name"] == "Buy groceries"

    def test_patch_only_completes(self, client):
        assert client.patch("/tasks/Buy groceries", json={"completed": False}).status_code == 400
