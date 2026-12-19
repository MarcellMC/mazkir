"""Card tools: read_card, create_card, update_card, delete_card (memory cards, step 1, task 4)."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.services.agent_service import AgentService
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.preview import render_preview
from src.services.tool_handlers import cards as handlers
from src.services.vault_service import VaultService

TODAY = datetime.now(ZoneInfo("Asia/Jerusalem")).date()
CARD_TOOLS = ("read_card", "create_card", "update_card", "delete_card")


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


@pytest.fixture
def agent(vault, index, store):
    return AgentService(
        claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=MagicMock(),
        events=MagicMock(), cards=index, card_store=store,
    )


def seed(vault, rel, meta, body=""):
    vault.write_file(f"20-cards/{rel}", dict(meta), body)


def person(name, **extra):
    return {"type": "card", "category": "person", "name": name, "status": "active", **extra}


def activity(name, **extra):
    return {"type": "card", "category": "activity", "name": name, "status": "active", **extra}


def read(index, name):
    return handlers.read_card(index, None, None, {"name": name}, TODAY)


def test_read_card_unknown_is_path_not_found_with_suggestion(vault, index):
    seed(vault, "people/Dani.md", person("Dani"))
    result = read(index, "Danni")
    assert result["ok"] is False
    assert result["error"]["code"] == "PATH_NOT_FOUND"
    assert "Dani" in result["error"]["message"]


def test_read_card_returns_links_and_guessed(vault, index):
    seed(vault, "groups/Band.md", {"type": "card", "category": "group", "name": "Band",
                                   "status": "active", "kind": "band"})
    seed(vault, "people/Dani.md", person("Dani", member_of=["[[Band]]"], inferred=["relation"],
                                         relation="friend"), "Plays drums.")
    seed(vault, "activities/Rehearsal.md",
         activity("Rehearsal", belongs_to="[[Band]]", **{"with": ["[[Dani]]"]}))

    band = read(index, "Band")["data"]
    assert band["category"] == "group"
    assert band["belongs_to"] is None
    assert band["belonging"] == ["Rehearsal"]
    assert {"field": "member_of", "name": "Dani"} in band["linked_from"]

    dani = read(index, "dani")
    assert dani["ok"] is True
    d = dani["data"]
    assert d["name"] == "Dani" and d["path"] == "20-cards/people/Dani.md"
    assert d["guessed"] == ["relation"]
    assert d["body"].strip() == "Plays drums."
    assert "type" not in d["fields"] and d["fields"]["relation"] == "friend"
    assert {"field": "with", "name": "Rehearsal"} in d["linked_from"]
    assert dani["_items"] == []

    rehearsal = read(index, "Rehearsal")["data"]
    assert rehearsal["belongs_to"] == "Band · group"


def test_create_then_update_roundtrip(vault, index, store):
    created = handlers.create_card(store, {
        "category": "person", "name": "Dani", "fields": {"relation": "friend", "aliases": ["Dan"]},
        "body": "Met at work.",
    }, TODAY)
    assert created["ok"] is True
    assert created["data"] == {"name": "Dani", "path": "20-cards/people/Dani.md"}
    assert created["_items"] == ["20-cards/people/Dani.md"]

    updated = handlers.update_card(store, {
        "name": "Dan", "fields": {"relation": "colleague"}, "unset": ["aliases"],
        "body": "Now at a new studio.", "history": "moved studio",
    }, TODAY)
    assert updated["ok"] is True
    assert updated["data"]["name"] == "Dani"
    assert set(updated["data"]["changed"]) >= {"relation", "aliases"}
    assert updated["_items"] == ["20-cards/people/Dani.md"]

    card = index.get("Dani")
    assert card.meta["relation"] == "colleague" and "aliases" not in card.meta
    assert "Now at a new studio." in card.body
    assert f"- {TODAY.isoformat()}: moved studio" in card.body


def test_update_ambiguous_maps_to_error_code(vault, index, store):
    seed(vault, "people/Dani.md", person("Dani", aliases=["D"]))
    seed(vault, "people/Dana.md", person("Dana", aliases=["D"]))
    result = handlers.update_card(store, {"name": "D", "fields": {"relation": "x"}}, TODAY)
    assert result["ok"] is False
    assert result["error"]["code"] == "AMBIGUOUS_MATCH"
    assert "Dani" in result["error"]["message"] and "Dana" in result["error"]["message"]


def test_update_rename_keeps_alias(vault, index, store):
    seed(vault, "people/Dani.md", person("Dani"))
    result = handlers.update_card(store, {"name": "Dani", "new_name": "Daniel"}, TODAY)
    assert result["ok"] is True
    assert result["data"]["name"] == "Daniel"
    assert result["data"]["path"] == "20-cards/people/Daniel.md"
    assert "name" in result["data"]["changed"]
    assert index.get("Dani").name == "Daniel"
    assert "Dani" in index.get("Daniel").aliases


def test_update_with_nothing_to_change_is_schema_invalid(vault, store):
    seed(vault, "people/Dani.md", person("Dani"))
    result = handlers.update_card(store, {"name": "Dani"}, TODAY)
    assert result["error"]["code"] == "SCHEMA_INVALID"


@pytest.mark.parametrize("field", ["aliases", "tags"])
def test_list_fields_given_as_string_are_schema_invalid(vault, store, field):
    created = handlers.create_card(
        store, {"category": "person", "name": "Dani", "fields": {field: "abc"}}, TODAY)
    assert created["error"]["code"] == "SCHEMA_INVALID"
    assert f"{field} must be a list" in created["error"]["message"]
    seed(vault, "people/Bo.md", person("Bo"))
    updated = handlers.update_card(store, {"name": "Bo", "fields": {field: "abc"}}, TODAY)
    assert updated["error"]["code"] == "SCHEMA_INVALID"


def test_create_place_card_is_refused(store):
    result = handlers.create_card(store, {"category": "place", "name": "Cafe"}, TODAY)
    assert result["error"]["code"] == "SCHEMA_INVALID"
    assert "places migration" in result["error"]["message"]


def test_delete_card_removes_card(vault, index, store):
    seed(vault, "people/Dani.md", person("Dani"))
    result = handlers.delete_card(store, {"name": "Dani"})
    assert result["ok"] is True
    assert result["data"] == {"name": "Dani", "path": "20-cards/people/Dani.md"}
    assert result["_items"] == ["20-cards/people/Dani.md"]
    assert index.get("Dani") is None
    assert not (vault.vault_path / "20-cards/people/Dani.md").exists()


def test_delete_unknown_card_is_path_not_found(store):
    assert handlers.delete_card(store, {"name": "Nobody"})["error"]["code"] == "PATH_NOT_FOUND"


def test_delete_card_is_destructive_with_preview(vault, agent):
    seed(vault, "people/Dani.md", person("Dani"))
    seed(vault, "activities/Rehearsal.md", activity("Rehearsal", **{"with": ["[[Dani]]"]}))
    assert agent.tools["delete_card"]["risk"] == "destructive"
    assert agent.tools["delete_card"]["preview"] is True
    text = render_preview("delete_card", {"name": "Dani"}, agent)
    assert text.startswith("Would delete card: **Dani** (person)")
    assert "Still linked from: Rehearsal." in text
    assert "retiring keeps them working" in text

    # the real confirmation flow passes a dict context
    ctx = {"vault": agent.vault, "events": agent.events, "cards": agent.cards}
    assert render_preview("delete_card", {"name": "Dani"}, ctx).startswith("Would delete card")


def test_delete_preview_without_links_or_card(vault, agent):
    seed(vault, "people/Dani.md", person("Dani"))
    text = render_preview("delete_card", {"name": "Dani"}, agent)
    assert text == "Would delete card: **Dani** (person)"
    assert render_preview("delete_card", {"name": "X"}, agent).startswith("Would delete card: **X**")


def test_tools_absent_without_cards(tmp_path):
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(),
                         media_path=tmp_path / "media")
    assert not any(name in agent.tools for name in CARD_TOOLS)


def test_tools_registered_with_cards(tmp_path):
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(),
                         media_path=tmp_path / "media", cards=CardIndex(tmp_path))
    assert [agent.tools[n]["risk"] for n in CARD_TOOLS] == ["safe", "write", "write", "destructive"]
    assert "validate_schema" in agent.tools["create_card"]["pre_hooks"]
    assert "memory card" in agent.tools["create_card"]["schema"]["description"]
    assert "memory cards" not in agent.tools["save_knowledge"]["schema"]["description"].split("Not for")[0]
    assert "create_card or update_card" in agent.tools["save_knowledge"]["schema"]["description"]


def test_agent_tool_wrappers_run_end_to_end(vault, index, agent):
    created = agent.tools["create_card"]["handler"](
        {"category": "person", "name": "Dani", "fields": {"relation": "friend"}})
    assert created["ok"] is True
    read_back = agent.tools["read_card"]["handler"]({"name": "Dani"})
    assert read_back["data"]["fields"]["relation"] == "friend"
    assert agent.tools["update_card"]["handler"]({"name": "Dani", "fields": {"relation": "x"}})["ok"]
    assert agent.tools["delete_card"]["handler"]({"name": "Dani"})["ok"]
