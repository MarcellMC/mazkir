"""The router adds cards the message is about (memory cards, step 1, task 8)."""
from __future__ import annotations

import datetime as dt
import json
import logging
from unittest.mock import MagicMock, patch

import pytest

from src.services.agent_service import AgentService
from src.services.cards.index import CardIndex
from src.services.claude_service import ClaudeService
from src.services.memory_service import ConversationContext
from src.services.router_service import RouterService
from src.services.skill_executor import SkillExecutor
from src.services.skill_registry import Skill
from src.services.vault_service import VaultService

CATALOG = [{"name": "mazkir", "description": "d", "when_to_use": ""},
           {"name": "time-management", "description": "d", "when_to_use": ""}]


def _skill(name):
    return Skill(name=name, description=name, system_prompt=f"You are {name}.", tools=[],
                 model="claude-haiku-4-5", max_iterations=3, next_skills=[])


@pytest.fixture
def vault(tmp_path):
    (tmp_path / "AGENTS.md").write_text("# agents")
    return VaultService(tmp_path, "Asia/Jerusalem")


def seed(vault, rel, meta, body=""):
    vault.write_file(f"20-cards/{rel}", {"type": "card", "status": "active", **meta}, body)


def _claude(answer: str):
    with patch("src.services.claude_service.anthropic") as mock_anthropic:
        client = MagicMock()
        client.messages.create.return_value = MagicMock(content=[MagicMock(text=answer)])
        mock_anthropic.Anthropic.return_value = client
        return ClaudeService(api_key="k"), client


# -- the model call --------------------------------------------------------------


def test_router_schema_has_card_enum_only_when_cards_exist():
    service, client = _claude('{"skill": "mazkir", "reason": "r", "cards": ["Dani"]}')
    service.create_router_choice(
        user_msg="lunch with my drummer", recent_messages=[], skill_catalog=CATALOG,
        card_lines=["Dani · person"], card_names=["Dani", "Gym"])
    kwargs = client.messages.create.call_args.kwargs
    schema = kwargs["output_config"]["format"]["schema"]
    assert schema["properties"]["cards"] == {
        "type": "array", "items": {"type": "string", "enum": ["Dani", "Gym"]}}
    assert schema["required"] == ["skill", "reason", "cards"]
    assert kwargs["max_tokens"] == 192
    assert "Memory cards (pick up to 3 the message is about, directly or indirectly, or none):\nDani · person" \
        in kwargs["system"]

    for none in (None, []):
        service, client = _claude('{"skill": "mazkir", "reason": "r"}')
        service.create_router_choice(
            user_msg="hi", recent_messages=[], skill_catalog=CATALOG, card_lines=[], card_names=none)
        kwargs = client.messages.create.call_args.kwargs
        assert kwargs["output_config"]["format"]["schema"] == {
            "type": "object",
            "properties": {"skill": {"type": "string", "enum": ["mazkir", "time-management"]},
                           "reason": {"type": "string"}},
            "required": ["skill", "reason"],
            "additionalProperties": False,
        }
        assert kwargs["max_tokens"] == 128
        assert "Memory cards" not in kwargs["system"]


# -- the decision ----------------------------------------------------------------


def test_router_drops_unknown_and_caps_at_three(vault):
    for name in ("Dani", "Gym", "Reading", "Choir"):
        seed(vault, f"activities/{name}.md", {"category": "activity", "name": name})
    index = CardIndex(vault.vault_path)
    claude = MagicMock()
    claude.create_router_choice.return_value = {
        "skill": "mazkir", "reason": "r", "cards": ["Gym", "Stale", "Dani", "Reading", "Choir"]}
    router = RouterService(claude=claude)
    decision = router.pick("hi", recent_messages=[], skills=[_skill("mazkir")], cards=index)
    assert decision.cards == ("Gym", "Dani", "Reading")
    kwargs = claude.create_router_choice.call_args.kwargs
    assert kwargs["card_names"] == index.names() and kwargs["card_lines"] == index.index_lines()


def test_router_records_cards_on_the_span(vault):
    seed(vault, "people/Dani.md", {"category": "person", "name": "Dani"})
    claude = MagicMock()
    claude.create_router_choice.return_value = {"skill": "mazkir", "reason": "r", "cards": ["Dani"]}
    span = MagicMock()
    with patch("src.services.router_service._tracer") as tracer:
        tracer.start_as_current_span.return_value.__enter__.return_value = span
        RouterService(claude=claude).pick(
            "hi", recent_messages=[], skills=[_skill("mazkir")], cards=CardIndex(vault.vault_path))
    span.set_attribute.assert_any_call("router.cards", "Dani")


def test_router_without_an_index_asks_no_card_question():
    claude = MagicMock()
    claude.create_router_choice.return_value = {"skill": "mazkir", "reason": "r"}
    decision = RouterService(claude=claude).pick("hi", recent_messages=[], skills=[_skill("mazkir")])
    assert decision.cards == ()
    kwargs = claude.create_router_choice.call_args.kwargs
    assert kwargs.get("card_names") in (None, []) and not kwargs.get("card_lines")


def test_router_failure_still_falls_back_without_cards(vault):
    seed(vault, "people/Dani.md", {"category": "person", "name": "Dani"})
    claude = MagicMock()
    claude.create_router_choice.side_effect = RuntimeError("LLM down")
    decision = RouterService(claude=claude, fallback_skill="mazkir").pick(
        "hi", recent_messages=[], skills=[_skill("mazkir")], cards=CardIndex(vault.vault_path))
    assert decision.skill == "mazkir" and decision.cards == () and "fallback" in decision.reason

    claude = MagicMock()
    claude.create_router_choice.return_value = {"skill": "nonsense", "reason": "x", "cards": ["Dani"]}
    decision = RouterService(claude=claude, fallback_skill="mazkir").pick(
        "hi", recent_messages=[], skills=[_skill("mazkir")], cards=CardIndex(vault.vault_path))
    assert decision.skill == "mazkir" and decision.cards == ()


def test_router_retries_once_without_cards_when_the_card_call_fails(vault):
    """A card set the API refuses (a duplicate enum value, a schema too large) must
    never take routing down: one retry without cards, and its skill is used."""
    seed(vault, "people/Dani.md", {"category": "person", "name": "Dani"})
    claude = MagicMock()
    claude.create_router_choice.side_effect = [
        RuntimeError("schema rejected"), {"skill": "time-management", "reason": "r", "cards": ["Dani"]}]
    decision = RouterService(claude=claude, fallback_skill="mazkir").pick(
        "hi", recent_messages=[], skills=[_skill("mazkir"), _skill("time-management")],
        cards=CardIndex(vault.vault_path))
    assert decision.skill == "time-management" and decision.cards == ()
    first, second = claude.create_router_choice.call_args_list
    assert first.kwargs["card_names"] == ["Dani"]
    assert "card_names" not in second.kwargs and "card_lines" not in second.kwargs


def test_router_failing_on_the_retry_too_falls_back(vault):
    seed(vault, "people/Dani.md", {"category": "person", "name": "Dani"})
    claude = MagicMock()
    claude.create_router_choice.side_effect = RuntimeError("LLM down")
    decision = RouterService(claude=claude, fallback_skill="mazkir").pick(
        "hi", recent_messages=[], skills=[_skill("mazkir")], cards=CardIndex(vault.vault_path))
    assert decision.skill == "mazkir" and decision.cards == () and "fallback" in decision.reason
    assert claude.create_router_choice.call_count == 2


def test_router_without_cards_does_not_retry():
    claude = MagicMock()
    claude.create_router_choice.side_effect = RuntimeError("LLM down")
    decision = RouterService(claude=claude).pick("hi", recent_messages=[], skills=[_skill("mazkir")])
    assert decision.skill == "mazkir" and claude.create_router_choice.call_count == 1


def test_router_card_enum_has_no_duplicates(vault):
    seed(vault, "people/Dani.md", {"category": "person", "name": "Dani"})
    seed(vault, "activities/Dani.md", {"category": "activity", "name": "Dani"})
    seed(vault, "activities/Gym.md", {"category": "activity", "name": "Gym"})
    claude = MagicMock()
    claude.create_router_choice.return_value = {"skill": "mazkir", "reason": "r", "cards": []}
    RouterService(claude=claude).pick("hi", recent_messages=[], skills=[_skill("mazkir")],
                                      cards=CardIndex(vault.vault_path))
    assert claude.create_router_choice.call_args.kwargs["card_names"] == ["Dani", "Gym"]


# -- the executor and the agent ---------------------------------------------------


def make_agent(vault, cards, router, run_seen):
    memory = MagicMock()
    memory.assemble_context.return_value = ConversationContext(
        messages=[], summary="", vault_snapshot="No data.", knowledge="")
    events = MagicMock()
    events.get_events.return_value = []
    registry = MagicMock()
    skill = _skill("time-management")
    registry.list.return_value = [skill]
    registry.get.side_effect = lambda n: skill if n == "time-management" else None
    vault_mock = MagicMock()
    vault_mock.vault_path = vault.vault_path
    vault_mock.tz = dt.timezone.utc
    vault_mock.read_daily_note.return_value = {"content": ""}
    agent = AgentService(claude=MagicMock(), vault=vault_mock, memory=memory, calendar=MagicMock(),
                         events=events, media_path=vault.vault_path / "media", cards=cards,
                         skill_registry=registry, router=router)

    def fake_run(*, system, **kw):
        run_seen["system"] = system
        return "ok", "end_turn"

    agent._run_loop = fake_run
    return agent


def test_executor_adds_router_cards_once(vault):
    seed(vault, "people/Dani.md", {"category": "person", "name": "Dani", "relation": "drummer"})
    seed(vault, "activities/Gym.md", {"category": "activity", "name": "Gym"})
    index = CardIndex(vault.vault_path)
    router = MagicMock()
    router.pick.return_value = MagicMock(
        skill="time-management", reason="r", cards=("Dani", "Gym"))
    seen: dict = {}
    agent = make_agent(vault, index, router, seen)
    agent._handle_message_inner("lunch with Dani", 1, None, None, None)

    assert router.pick.call_args.kwargs["cards"] is index
    system = seen["system"]
    assert system.count("### Dani (person)") == 1      # code's trigger loaded it; the router's pick adds nothing
    assert system.count("### Gym (activity)") == 1      # only the router's pick loaded it
    assert system.count("## Memory cards loaded for this message") == 1


def test_router_cards_alone_open_the_loaded_section(vault):
    seed(vault, "people/Dani.md", {"category": "person", "name": "Dani"})
    router = MagicMock()
    router.pick.return_value = MagicMock(skill="time-management", reason="r", cards=("Dani",))
    seen: dict = {}
    agent = make_agent(vault, CardIndex(vault.vault_path), router, seen)
    agent._handle_message_inner("lunch with my drummer", 1, None, None, None)
    assert "## Memory cards loaded for this message\n### Dani (person)" in seen["system"]


def test_fast_lane_chosen_skill_skips_router_cards(vault):
    seed(vault, "people/Dani.md", {"category": "person", "name": "Dani"})
    seed(vault, "activities/Gym.md", {"category": "activity", "name": "Gym"})
    router = MagicMock()
    seen: dict = {}
    agent = make_agent(vault, CardIndex(vault.vault_path), router, seen)
    agent._handle_message_inner("lunch with Dani", 1, None, None, None, skill="time-management")
    router.pick.assert_not_called()
    assert "### Dani (person)" in seen["system"] and "### Gym" not in seen["system"]


def test_add_router_cards_never_raises_and_ignores_stale_names(vault, caplog):
    seed(vault, "people/Dani.md", {"category": "person", "name": "Dani"})
    agent = make_agent(vault, CardIndex(vault.vault_path), MagicMock(), {})
    ctx = ConversationContext([], "", "", "")
    assert agent._add_router_cards(ctx, ("Gone",)) is ctx
    agent.events.get_events.side_effect = RuntimeError("down")
    out = agent._add_router_cards(ctx, ("Dani",))
    assert out.cards.startswith("### Dani (person)")      # facts failed, the card still loads
    agent.cards = MagicMock()
    agent.cards.get.side_effect = RuntimeError("index fell over")
    assert agent._add_router_cards(ctx, ("Dani",)) is ctx
