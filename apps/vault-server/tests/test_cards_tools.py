"""Card tools: read_card, create_card, update_card, delete_card (memory cards, step 1, task 4)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.services.agent_service import AgentService
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.fast_lane import places as places_mod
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
    seed(vault, "people/Robin.md", person("Robin", aliases=["D"]))
    result = handlers.update_card(store, {"name": "D", "fields": {"relation": "x"}}, TODAY)
    assert result["ok"] is False
    assert result["error"]["code"] == "AMBIGUOUS_MATCH"
    assert "Dani" in result["error"]["message"] and "Robin" in result["error"]["message"]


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


def test_create_card_tool_cannot_set_place_id(vault, store):
    result = handlers.create_card(
        store, {"category": "place", "name": "Cafe", "fields": {"place_id": "cafe"}}, TODAY)
    assert result["ok"] is False and result["error"]["code"] == "SCHEMA_INVALID"
    created = handlers.create_card(store, {"category": "place", "name": "Cafe"}, TODAY)
    assert created["ok"] is True
    result = handlers.update_card(store, {"name": "Cafe", "fields": {"place_id": "cafe"}}, TODAY)
    assert result["ok"] is False and result["error"]["code"] == "SCHEMA_INVALID"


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


# -- task 5: card links on ledger blocks, facts in read_card, ledger count in the preview --------

def _real_events(tmp_path):
    from src.services.events_service import EventsService
    return EventsService(tmp_path / "events-data")


def _agent_with_events(vault, index, store, events):
    return AgentService(
        claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=None,
        events=events, cards=index, card_store=store,
    )


def test_read_card_includes_facts(vault, index, tmp_path):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani"))
    events = _real_events(tmp_path)
    past = (TODAY - timedelta(days=2)).isoformat()
    events.save_events(past, [{"id": "e1", "name": "Working", "start_time": f"{past}T10:00:00",
                               "end_time": f"{past}T11:30:00", "source": "manual",
                               "card": "[[Work with Dani]]"}])
    vault.write_daily_note(TODAY.isoformat(), "- [ ] Email [[Work with Dani]]\n")

    result = handlers.read_card(index, events, vault, {"name": "Work with Dani"}, TODAY)
    facts = result["data"]["facts"]
    assert facts == {"last_seen": past, "next_plans": [], "open_todos": ["Email [[Work with Dani]]"],
                     "time_spent_30d_min": 90}


def test_read_card_without_ledger_has_empty_facts(vault, index):
    seed(vault, "people/Dani.md", person("Dani"))
    facts = read(index, "Dani")["data"]["facts"]
    assert facts == {"last_seen": None, "next_plans": [], "open_todos": [], "time_spent_30d_min": 0}


def test_create_event_with_unknown_card_is_path_not_found(vault, index, store, tmp_path):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani"))
    events = _real_events(tmp_path)
    agent = _agent_with_events(vault, index, store, events)
    date = TODAY.isoformat()
    result = agent._tool_create_event({"name": "Working", "date": date, "start_time": f"{date}T10:00:00",
                                       "end_time": f"{date}T11:00:00", "card": "Nonesuch"})
    assert result["ok"] is False and result["error"]["code"] == "PATH_NOT_FOUND"
    assert "no card named" in result["error"]["message"] and "create_card" in result["error"]["message"]
    assert events.get_events(date) == []


def test_create_event_stores_the_card_link_and_update_event_changes_and_clears_it(vault, index, store, tmp_path):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani", aliases=["Dani sessions"]))
    seed(vault, "activities/Band.md", activity("Band"))
    events = _real_events(tmp_path)
    agent = _agent_with_events(vault, index, store, events)
    date = TODAY.isoformat()

    created = agent._tool_create_event({"name": "Working", "date": date, "start_time": f"{date}T10:00:00",
                                        "end_time": f"{date}T11:00:00", "card": "dani sessions"})
    assert created["ok"] is True
    event_id = created["data"]["event_id"]
    assert events.get_events(date)[0]["card"] == "[[Work with Dani]]"

    moved = agent._tool_update_event({"event_id": event_id, "date": date, "card": "Band"})
    assert moved["ok"] is True
    assert events.get_events(date)[0]["card"] == "[[Band]]"

    bad = agent._tool_update_event({"event_id": event_id, "date": date, "card": "Nonesuch"})
    assert bad["error"]["code"] == "PATH_NOT_FOUND"
    assert events.get_events(date)[0]["card"] == "[[Band]]"

    cleared = agent._tool_update_event({"event_id": event_id, "date": date, "card": None})
    assert cleared["ok"] is True
    assert "card" not in events.get_events(date)[0]


def test_event_card_param_is_ignored_without_a_card_index(vault, tmp_path):
    events = _real_events(tmp_path)
    agent = AgentService(claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=None, events=events)
    date = TODAY.isoformat()
    created = agent._tool_create_event({"name": "Working", "date": date, "start_time": f"{date}T10:00:00",
                                        "end_time": f"{date}T11:00:00", "card": "Anything"})
    assert created["ok"] is True
    assert "card" not in events.get_events(date)[0]
    updated = agent._tool_update_event({"event_id": created["data"]["event_id"], "date": date, "card": "X"})
    assert updated["ok"] is True


def test_event_tool_schemas_offer_card(agent):
    for tool in ("create_event", "update_event"):
        prop = agent.tools[tool]["schema"]["input_schema"]["properties"]["card"]
        assert prop["type"] == "string" or prop["type"] == ["string", "null"]


def test_delete_preview_counts_ledger_blocks(vault, index, store, tmp_path):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani"))
    seed(vault, "activities/Rehearsal.md", activity("Rehearsal", belongs_to="[[Work with Dani]]"))
    events = _real_events(tmp_path)
    date = TODAY.isoformat()
    events.save_events(date, [
        {"id": "a", "name": "x", "start_time": f"{date}T10:00:00", "end_time": f"{date}T11:00:00",
         "source": "manual", "card": "[[Work with Dani]]"},
        {"id": "b", "name": "y", "start_time": f"{date}T12:00:00", "end_time": f"{date}T13:00:00",
         "source": "manual", "card": "[[Work with Dani]]"},
    ])
    agent = _agent_with_events(vault, index, store, events)
    ctx = {"vault": vault, "events": events, "cards": index}
    for context in (agent, ctx):
        text = render_preview("delete_card", {"name": "Work with Dani"}, context)
        assert "Still linked from: 2 ledger blocks, Rehearsal. Those links will point at nothing; " \
               "retiring keeps them working." in text
    # only blocks: no card list
    seed(vault, "activities/Solo.md", activity("Solo"))
    events.save_events(date, [{"id": "c", "name": "z", "start_time": f"{date}T10:00:00",
                               "end_time": f"{date}T11:00:00", "source": "manual", "card": "[[Solo]]"}])
    assert "Still linked from: 1 ledger block. " in render_preview("delete_card", {"name": "Solo"}, ctx)


# -- memory cards step 3: a place card the agent creates gets its place --------------------------


@pytest.fixture
def placed(vault, index, store, tmp_path):
    places_mod.attach_cards(index, store, lambda: TODAY)
    yield tmp_path / "places.json"
    places_mod.detach_cards()


def entries(path):
    return {e["id"]: e for e in json.loads(path.read_text(encoding="utf-8"))["places"]}


def test_create_card_place_gets_a_place_id(vault, index, store, placed):
    result = handlers.create_card(
        store, {"category": "place", "name": "Dog park", "fields": {"aliases": ["the park"]}}, TODAY,
        places_path=placed)
    assert result["ok"] is True, result
    assert result["data"] == {"name": "Dog park", "path": "20-cards/places/Dog park.md"}
    entry = entries(placed)["dog-park"]
    assert "name" not in entry and "lat" not in entry                # the words are the card's
    card = index.get("Dog park")
    assert card.meta["place_id"] == "dog-park" and card.aliases == ("the park",)
    assert places_mod.match_place("the park", places_mod.load_places(placed)).id == "dog-park"


def test_create_card_place_for_a_place_named_in_the_json_links_it(vault, index, store, placed):
    """Before the migration a place may hold its name in places.json: the new card becomes its card,
    and takes its JSON aliases first, so the save that strips them from the JSON loses nothing."""
    placed.write_text(json.dumps({"places": [
        {"id": "gym", "name": "gym", "aliases": ["the gym", "Gym"], "kind": None, "lat": 10.5, "lng": 20.5}]}))
    assert handlers.create_card(store, {"category": "place", "name": "Gym"}, TODAY, places_path=placed)["ok"]
    card = index.get("Gym")
    assert card.meta["place_id"] == "gym" and card.aliases == ("the gym",)
    places_mod.add_place(placed, "Corner Café")                       # a later save strips the JSON names
    assert set(entries(placed)) == {"gym", "corner-café"}
    gym = entries(placed)["gym"]
    assert "name" not in gym and "aliases" not in gym and gym["lat"] == 10.5
    assert places_mod.match_place("the gym", places_mod.load_places(placed)).id == "gym"


def test_create_card_place_never_links_by_an_alias(vault, index, store, placed):
    """ "Dog park" is an alias of "Dog park Bramble", not its name: the new card gets a place of its own."""
    placed.write_text(json.dumps({"places": [
        {"id": "dog-park-bramble", "name": "Dog park Bramble", "aliases": ["dog park"], "kind": None,
         "lat": 10.5, "lng": 20.5}]}))
    assert handlers.create_card(store, {"category": "place", "name": "Dog park"}, TODAY, places_path=placed)["ok"]
    assert index.get("Dog park").meta["place_id"] == "dog-park"
    places_mod.add_place(placed, "Corner Café")                       # a later save
    bramble = entries(placed)["dog-park-bramble"]
    assert (bramble["name"], bramble["aliases"], bramble["lat"]) == ("Dog park Bramble", ["dog park"], 10.5)
    assert "name" not in entries(placed)["dog-park"]
    by_id = {p.id: p for p in places_mod.load_places(placed)}
    assert by_id["dog-park-bramble"].name == "Dog park Bramble" and by_id["dog-park"].name == "Dog park"


def test_a_json_alias_another_card_holds_keeps_the_entry_named(vault, index, store, placed):
    """Carrying an alias the cards refuse would lose it: the card is not linked, the JSON keeps every name."""
    store.create("person", "Sam", {}, today=TODAY)
    placed.write_text(json.dumps({"places": [
        {"id": "gym", "name": "Gym", "aliases": ["Sam"], "kind": None, "lat": 10.5, "lng": 20.5}]}))
    assert handlers.create_card(store, {"category": "place", "name": "Gym"}, TODAY, places_path=placed)["ok"]
    assert "place_id" not in index.get("Gym").meta
    places_mod.add_place(placed, "Corner Café")
    assert (entries(placed)["gym"]["name"], entries(placed)["gym"]["aliases"]) == ("Gym", ["Sam"])


def test_create_card_place_refused_writes_no_place(vault, store, placed):
    store.create("person", "Sam", {}, today=TODAY)
    result = handlers.create_card(store, {"category": "place", "name": "Sam"}, TODAY, places_path=placed)
    assert result["ok"] is False and not placed.exists()
    result = handlers.create_card(
        store, {"category": "place", "name": "Cafe", "fields": {"place_id": "cafe"}}, TODAY, places_path=placed)
    assert result["error"]["code"] == "SCHEMA_INVALID" and not placed.exists()


def test_create_card_place_without_places_is_the_card_alone(vault, index, store, tmp_path):
    assert handlers.create_card(store, {"category": "place", "name": "Dog park"}, TODAY)["ok"]
    assert "place_id" not in index.get("Dog park").meta and not (tmp_path / "places.json").exists()


def test_agent_create_card_place_uses_its_places_path(vault, index, store, placed):
    agent = AgentService(claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=MagicMock(),
                         events=MagicMock(), cards=index, card_store=store, places_path=placed)
    assert "place" in agent.tools["create_card"]["schema"]["description"]
    assert agent.tools["create_card"]["handler"]({"category": "place", "name": "Dog park"})["ok"]
    assert index.get("Dog park").meta["place_id"] == "dog-park"
