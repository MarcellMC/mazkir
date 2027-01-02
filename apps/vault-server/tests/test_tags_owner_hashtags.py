"""The owner's hashtags reach an item in code (ruling R12, tags spec §5.1).

The model places each hashtag on the item it belongs to, on creates and updates. A create
tool the model calls gets, in code, only the message hashtags no item has yet this turn,
through the tag list as usual: a variant is written as its tag, an unknown one as typed and
asked about. Updates add nothing, the fast lane's own calls add nothing (it stores each
clause's hashtags itself, and those count as placed), a tag dismissed today is not added,
and the turn's prompt says how each hashtag resolves.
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


def call(agent, name, params):
    """One tool call as the model makes it (the agent loop's path, not `run_tool`)."""
    return agent._execute_tool(name, {"_confidence": 0.99, **params}, confidence=0.99,
                               action="auto_execute")


def model_call(agent, message, name, params):
    """A turn of one model tool call."""
    with collecting(agent.tag_question_store) as questions, tag_questions.owner_message(message):
        result = call(agent, name, params)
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
            call(agent, "save_knowledge", {"name": name, "content": "x", "tags": ["piano"]})
            assert agent.memory.save_knowledge.call_args.kwargs["tags"] == ["piano"]   # once
    assert [(q["kind"], q["tag"]) for q in questions] == [("new", "piano")]
    assert len(questions[0]["refs"]) == 2


def test_a_hashtag_the_model_placed_is_not_added_to_the_next_item(tmp_path, vault_path):
    """"read 7–8 #learning, add task call plumber": learn is the reading block's."""
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.cards.taskbook import TaskBook
    from src.services.vault_service import VaultService
    write_list(vault_path, LIST)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(tags)
    index = CardIndex(vault.vault_path)
    vault.attach_task_book(TaskBook(vault, index, CardStore(vault, index), TZ))
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags, vault=vault, events=events)

    with collecting() as questions, tag_questions.owner_message("read 7–8 #learning, add task call plumber"):
        block = call(agent, "create_event", {"name": "Reading", "date": "2026-12-29",
                                             "start_time": "2026-12-29T07:00",
                                             "end_time": "2026-12-29T08:00", "tags": ["learn"]})
        task = call(agent, "create_task", {"name": "Call plumber"})
    assert block["ok"] and task["ok"], (block, task)
    assert stored(events, "2026-12-29", block["data"]["event_id"])["tags"] == ["learn"]
    assert frontmatter.load(vault_path / task["data"]["path"]).metadata["tags"] == ["task"]
    assert questions == []


def test_a_hashtag_placed_nowhere_lands_on_the_first_created_item_only(tmp_path):
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path))
    with collecting() as questions, tag_questions.owner_message("two notes #piano"):
        call(agent, "save_knowledge", {"name": "A", "content": "x"})
        first = agent.memory.save_knowledge.call_args.kwargs["tags"]
        call(agent, "save_knowledge", {"name": "B", "content": "x"})
        second = agent.memory.save_knowledge.call_args.kwargs["tags"]
    assert first == ["piano"] and second == []
    assert [(q["tag"], len(q["refs"])) for q in questions] == [("piano", 1)]


def test_a_failed_create_gives_the_hashtag_back(tmp_path):
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path), events=events)
    with collecting(), tag_questions.owner_message("scales #piano"):
        bad = call(agent, "create_event", {**BLOCK, "start_time": "not a time"})
        good = call(agent, "create_event", dict(BLOCK))
    assert not bad["ok"]
    assert stored(events, "2026-12-29", good["data"]["event_id"])["tags"] == ["piano"]


def test_the_fast_lanes_hashtags_count_as_placed_in_a_mixed_turn(tmp_path, vault_path):
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.cards.taskbook import TaskBook
    from src.services.vault_service import VaultService
    write_list(vault_path, LIST)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(tags)
    index = CardIndex(vault.vault_path)
    vault.attach_task_book(TaskBook(vault, index, CardStore(vault, index), TZ))
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags, vault=vault, events=events)
    message = "scales 10-10:30 #piano, and remind me to buy milk"

    with collecting() as questions:   # one /message: the fast lane, then the agent
        fast = agent.run_tool("create_event", {**BLOCK, "_fast": {"fields": {"tags": ["piano"]}}},
                              message=message)
        with tag_questions.owner_message(message):
            task = call(agent, "create_task", {"name": "Buy milk"})
    assert frontmatter.load(vault_path / task["data"]["path"]).metadata["tags"] == ["task"]
    assert stored(events, "2026-12-29", fast["data"]["event_id"])["tags"] == ["piano"]
    assert questions == []   # the fast lane's tags are its own; nothing asked of the task


def test_the_model_tags_an_existing_block_on_update(tmp_path):
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path), events=events)
    created, _ = model_call(agent, "scales", "create_event", {**BLOCK, "tags": ["guitar"]})
    event_id = created["data"]["event_id"]
    with collecting() as questions, tag_questions.owner_message("tag that block #piano"):
        result = call(agent, "update_event", {"event_id": event_id, "date": "2026-12-29",
                                              "tags": ["guitar", "piano"]})
        # Placed on the update, so a create later in the turn does not take it.
        call(agent, "save_knowledge", {"name": "N", "content": "x"})
    assert result["ok"], result
    assert stored(events, "2026-12-29", event_id)["tags"] == ["guitar", "piano"]
    assert agent.memory.save_knowledge.call_args.kwargs["tags"] == []
    assert [(q["kind"], q["tag"], len(q["refs"])) for q in questions] == [("new", "piano", 1)]


def test_a_tag_dismissed_today_is_not_added(tmp_path):
    from src.services.memory_service import ConversationContext
    from src.services.tag_questions import TagQuestionStore
    store = TagQuestionStore(tmp_path / "data" / "tag_questions.json", TZ)
    store.dismiss("piano")
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path), store=store, events=events)
    result, questions = model_call(agent, "scales #piano", "create_event", dict(BLOCK))
    assert stored(events, "2026-12-29", result["data"]["event_id"]).get("tags") in (None, [])
    assert questions == []
    context = ConversationContext(messages=[], summary="", vault_snapshot="No data.", knowledge="")
    with tag_questions.owner_message("scales #piano"):
        prompt = agent._build_system_prompt(context)
    assert "#piano (dismissed today — leave it off)" in prompt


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
    assert "#piano (new — if you put it on something you create, the owner gets a one-tap question)" in prompt
    assert "#devel (new — if you put it on something you create, the owner gets a one-tap question; did you mean #dev?)" in prompt
    assert ("Put each hashtag on the item it belongs to, on creates and updates; one you leave "
            "off everything is added to what you create.") in prompt
    assert "Never ask about tags in your reply — the buttons do that." in prompt
    assert "If you create nothing, don't mention the tags." in prompt
    assert "Never say a tag was saved unless tags_written lists it, and name it as tags_written does." in prompt
    # The cached prefix never carries a message's hashtags.
    with tag_questions.owner_message("read #learning"):
        assert "Hashtags in this message" not in agent._build_static_prefix()


def test_no_hashtags_no_prompt_line(tmp_path):
    from src.services.memory_service import ConversationContext
    agent = make_agent(tmp_path, tag_list=tags_for(tmp_path))
    context = ConversationContext(messages=[], summary="", vault_snapshot="No data.", knowledge="")
    with tag_questions.owner_message("what's on my watch list?"):
        assert "Hashtags in this message" not in agent._build_system_prompt(context)


# -- a batch's own tags are claimed before it runs (ruling R13) ---------------

def task_world(tmp_path, vault_path):
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.cards.taskbook import TaskBook
    from src.services.vault_service import VaultService
    write_list(vault_path, LIST)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(tags)
    index = CardIndex(vault.vault_path)
    vault.attach_task_book(TaskBook(vault, index, CardStore(vault, index), TZ))
    events = EventsService(tmp_path / "events")
    return make_agent(tmp_path, tag_list=tags, vault=vault, events=events), events


PLUMBER = {"id": "t", "name": "create_task", "input": {"name": "Call plumber"}}
READING = {"id": "e", "name": "create_event", "input": {
    "name": "Reading", "date": "2026-12-29", "start_time": "2026-12-29T07:00",
    "end_time": "2026-12-29T08:00", "tags": ["learn"]}}
LEARNING_MSG = "remind me to call the plumber, and read 7–8 #learning"


def batch(agent, message, calls):
    gate = {c["id"]: (0.99, None) for c in calls}
    with collecting() as questions, tag_questions.owner_message(message):
        out = agent._execute_tool_batch(calls, gate)
    return {c["id"]: result for c, _conf, _why, result in out}, list(questions)


def task_tags(vault_path, result):
    return frontmatter.load(vault_path / result["data"]["path"]).metadata["tags"]


def test_a_carried_tag_is_claimed_before_the_batch_runs_in_either_order(tmp_path, vault_path):
    agent, events = task_world(tmp_path, vault_path)
    plumber_again = dict(PLUMBER, input={"name": "Call plumber again"})
    for order in ([PLUMBER, READING], [READING, plumber_again]):
        results, questions = batch(agent, LEARNING_MSG, order)
        assert task_tags(vault_path, results["t"]) == ["task"], order
        assert stored(events, "2026-12-29", results["e"]["data"]["event_id"])["tags"] == ["learn"]
        assert questions == []


def test_a_carried_tag_is_claimed_before_a_parallel_batch_runs(tmp_path, vault_path):
    agent, _events = task_world(tmp_path, vault_path)
    note = {"id": "k", "name": "save_knowledge",
            "input": {"name": "Agents", "content": "notes", "tags": ["learning"]}}
    assert agent.tools["create_task"]["safe_for_parallel"] and agent.tools["save_knowledge"]["safe_for_parallel"]
    for _ in range(5):   # the threads' order varies; the task never takes learn
        results, _q = batch(agent, LEARNING_MSG, [dict(PLUMBER, input={"name": f"Call plumber {_}"}), note])
        assert task_tags(vault_path, results["t"]) == ["task"]
        assert agent.memory.save_knowledge.call_args.kwargs["tags"] == ["learn"]


def test_a_failed_carrier_gives_its_claim_back(tmp_path, vault_path):
    agent, _events = task_world(tmp_path, vault_path)
    bad = {"id": "e", "name": "create_event", "input": {**READING["input"], "start_time": "not a time"}}
    # In the same batch, a create after the failed carrier gets the hashtag.
    results, _q = batch(agent, LEARNING_MSG, [bad, PLUMBER])
    assert not results["e"]["ok"]
    assert task_tags(vault_path, results["t"]) == ["task", "learn"]

    # And in a later batch of the same turn.
    gate = {"e": (0.99, None), "t2": (0.99, None)}
    with collecting(), tag_questions.owner_message(LEARNING_MSG):
        agent._execute_tool_batch([bad], gate)
        out = agent._execute_tool_batch([{"id": "t2", "name": "create_task", "input": {"name": "Fix tap"}}], gate)
    assert task_tags(vault_path, out[0][3]) == ["task", "learn"]
