"""The owner's hashtags reach the item in code (ruling R11, tags spec §5.1).

Every item a create tool the model called writes in a turn gets the owner's message hashtags,
through the tag list as usual: a variant is written as its tag, an unknown one as typed and
asked about. Updates do not, the fast lane's own calls do not (it stores each clause's
hashtags itself), and the turn's prompt says how each hashtag resolves.
"""
from __future__ import annotations

import frontmatter

from src.services import tag_questions
from src.services.events_service import EventsService
from src.services.tag_questions import collecting
from src.services.tags import TagList

from tests.test_tag_questions import TZ, make_agent, write_list

LIST = """\
version: 1
tags:
  guitar: {}
  music:  {}
  learn:  { variants: [learning] }
  dev:    { variants: [development] }
"""


def tags_for(tmp_path):
    vault = tmp_path / "tv"
    write_list(vault, LIST)
    return TagList(vault)


def model_call(agent, message, name, params):
    """One tool call as the model makes it (the agent loop's path, not `run_tool`)."""
    with collecting(agent.tag_question_store) as questions, tag_questions.owner_message(message):
        result = agent._execute_tool(name, {"_confidence": 0.99, **params}, confidence=0.99,
                                     action="auto_execute")
    return result, list(questions)


def stored(events, day, event_id):
    return next(e for e in events.get_events(day) if e["id"] == event_id)


BLOCK = {"name": "Scales", "date": "2026-12-29",
         "start_time": "2026-12-29T10:00", "end_time": "2026-12-29T10:30"}


def test_the_sandbox_case_model_tag_and_owner_hashtag_both_land(tmp_path):
    from src.services.tag_questions import TagQuestionStore
    store = TagQuestionStore(tmp_path / "data" / "tag_questions.json", TZ)
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path), store=store, events=events)

    result, questions = model_call(agent, "practiced scales for 30 min #piano", "create_event",
                                   {**BLOCK, "tags": ["guitar"]})
    assert result["ok"], result
    event_id = result["data"]["event_id"]
    assert stored(events, "2026-12-29", event_id)["tags"] == ["guitar", "piano"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("new", "piano")]
    assert questions[0]["refs"] == [{"kind": "event", "date": "2026-12-29", "event_id": event_id}]
    assert result["data"]["tags_written"] == ["guitar", "piano"]


def test_owner_hashtag_lands_when_the_model_sends_no_tags(tmp_path):
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path), events=events)
    result, _ = model_call(agent, "scales #piano", "create_event", dict(BLOCK))
    assert stored(events, "2026-12-29", result["data"]["event_id"])["tags"] == ["piano"]


def test_owner_variant_is_written_as_its_tag_without_a_question(tmp_path):
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path))
    result, questions = model_call(agent, "read about agents #learning", "save_knowledge",
                                   {"name": "Agents", "content": "notes"})
    assert result["ok"], result
    assert agent.memory.save_knowledge.call_args.kwargs["tags"] == ["learn"]
    assert questions == []


def test_one_question_per_tag_across_the_turn(tmp_path):
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path))
    with collecting() as questions, tag_questions.owner_message("two notes #piano"):
        for name in ("A", "B"):
            agent._execute_tool("save_knowledge", {"name": name, "content": "x", "tags": ["piano"]},
                                confidence=0.99, action="auto_execute")
    assert [(q["kind"], q["tag"]) for q in questions] == [("new", "piano")]
    assert len(questions[0]["refs"]) == 2


def test_update_tools_do_not_add_message_hashtags(tmp_path):
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path), events=events)
    created, _ = model_call(agent, "scales", "create_event", {**BLOCK, "tags": ["guitar"]})
    event_id = created["data"]["event_id"]

    result, questions = model_call(agent, "make it 40 min #piano", "update_event",
                                   {"event_id": event_id, "date": "2026-12-29",
                                    "end_time": "2026-12-29T10:40"})
    assert result["ok"], result
    assert stored(events, "2026-12-29", event_id)["tags"] == ["guitar"]
    assert questions == []


def test_the_fast_lanes_own_calls_get_no_message_hashtags(tmp_path):
    """The fast lane stores each clause's hashtags itself; the whole message's would tag
    every clause's block with every clause's hashtags."""
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path), events=events)
    with collecting() as questions:
        result = agent.run_tool("create_event", {**BLOCK, "_fast": {"fields": {"tags": ["guitar"]}}},
                                message="guitar #guitar then piano #piano")
    assert stored(events, "2026-12-29", result["data"]["event_id"])["tags"] == ["guitar"]
    assert questions == []


def test_system_hashtags_are_not_added(tmp_path):
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path))
    model_call(agent, "note on my #habit of #piano", "save_knowledge", {"name": "N", "content": "x"})
    assert agent.memory.save_knowledge.call_args.kwargs["tags"] == ["piano"]


def test_card_task_habit_goal_get_the_owners_hashtags(tmp_path, vault_path):
    from src.services.cards.habitbook import HabitBook
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.cards.taskbook import TaskBook
    from src.services.vault_service import VaultService
    write_list(vault_path, LIST)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(tags)
    index = CardIndex(vault.vault_path)
    card_store = CardStore(vault, index)
    vault.attach_task_book(TaskBook(vault, index, card_store, TZ))
    vault.attach_habit_book(HabitBook(vault, index, card_store))
    agent = make_agent(tmp_path, tag_list=tags, vault=vault, cards=index, card_store=card_store)

    def tags_at(result):
        return frontmatter.load(vault_path / result["data"]["path"]).metadata["tags"]

    msg = "set it up #learning #piano"
    task, q = model_call(agent, msg, "create_task", {"name": "Tune piano"})
    assert task["ok"], task
    assert tags_at(task) == ["task", "learn", "piano"]
    assert [(x["kind"], x["tag"]) for x in q] == [("new", "piano")]

    habit, _ = model_call(agent, msg, "create_habit", {"name": "Practice"})
    assert habit["ok"], habit
    assert tags_at(habit) == ["habit", "learn", "piano"]

    goal, q = model_call(agent, msg, "create_goal", {"name": "Grade 3"})
    assert goal["ok"], goal
    assert tags_at(goal) == ["goal", "learn", "piano"]
    assert [(x["kind"], x["tag"]) for x in q] == [("new", "piano")]
    assert goal["data"]["tags_written"] == ["goal", "learn", "piano"]

    card, _ = model_call(agent, msg, "create_card",
                         {"category": "activity", "name": "Piano lessons", "fields": {"tags": ["music"]}})
    assert card["ok"], card
    assert tags_at(card) == ["music", "learn", "piano"]


# -- the turn's prompt -------------------------------------------------------

def test_prompt_says_how_each_hashtag_resolves(tmp_path):
    from src.services.memory_service import ConversationContext
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path))
    context = ConversationContext(messages=[], summary="", vault_snapshot="No data.", knowledge="")

    with tag_questions.owner_message("read #learning, #music and #devel and #piano"):
        prompt = agent._build_system_prompt(context)
    assert "## Hashtags in this message" in prompt
    assert "#learn (your tag, written as learning)" in prompt
    assert "#music (on your list)" in prompt
    assert "#piano (new — the owner will get a one-tap question)" in prompt
    assert "#devel (new — the owner will get a one-tap question; did you mean #dev?)" in prompt
    assert "never ask about tags in your reply" in prompt
    assert "if you create nothing, say nothing about them" in prompt
    # The cached prefix never carries a message's hashtags.
    with tag_questions.owner_message("read #learning"):
        assert "Hashtags in this message" not in agent._build_static_prefix()


def test_no_hashtags_no_prompt_line(tmp_path):
    from src.services.memory_service import ConversationContext
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path))
    context = ConversationContext(messages=[], summary="", vault_snapshot="No data.", knowledge="")
    with tag_questions.owner_message("what's on my watch list?"):
        assert "Hashtags in this message" not in agent._build_system_prompt(context)
