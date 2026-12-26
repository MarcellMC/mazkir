"""Every tag Mazkir writes goes through the owner's list (tags spec §5, §10 calls 1-3).

An owner's unknown tag is written and asked about (`new`); a Mazkir unknown tag is not
written and is proposed (`propose`). The questions ride on the agent's reply.
"""
from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import frontmatter
import pytest

from src.services import tag_questions
from src.services.agent_service import AgentResponse, AgentService
from src.services.tag_questions import TagQuestionStore, apply_tags, collecting
from src.services.tags import TagList

TZ = "Asia/Jerusalem"

LIST = """\
version: 1
tags:
  dev:     { about: "software work", variants: [development] }
  piano:   { variants: [keys] }
  music:   {}
  health:  {}
  explore: { about: "input" }
"""


def write_list(vault, text=LIST):
    (vault / "00-system").mkdir(parents=True, exist_ok=True)
    (vault / "00-system" / "tags.yaml").write_text(text, encoding="utf-8")


@pytest.fixture
def tag_list(tmp_path):
    vault = tmp_path / "tv"
    write_list(vault)
    return TagList(vault)


@pytest.fixture
def store(tmp_path):
    return TagQuestionStore(tmp_path / "data" / "tag_questions.json", TZ)


def make_agent(tmp_path, *, tag_list=None, store=None, vault=None, events=None, cards=None, card_store=None):
    memory = MagicMock()
    from src.services.memory_service import ConversationContext
    memory.assemble_context.return_value = ConversationContext(
        messages=[], summary="", vault_snapshot="No data.", knowledge="",
    )
    memory.save_knowledge.side_effect = lambda name, **kw: {
        "path": f"60-knowledge/notes/{name}.md", "metadata": {"tags": kw["tags"]},
    }
    if vault is None:
        vault = MagicMock()
        vault.vault_path = tmp_path / "vault"
        vault.vault_path.mkdir(exist_ok=True)
        vault.read_daily_note.return_value = {"content": ""}
    agent = AgentService(
        claude=MagicMock(), vault=vault, memory=memory, calendar=None, events=events,
        media_path=tmp_path / "media", tag_list=tag_list, tag_question_store=store,
        cards=cards, card_store=card_store,
    )
    return agent


def run(agent, message, name, params):
    """One tool call inside a turn whose owner's message is `message`."""
    with collecting(agent.tag_question_store) as questions:
        result = agent.run_tool(name, {"_confidence": 0.99, **params}, source="test", message=message)
    return result, list(questions)


# -- apply_tags --------------------------------------------------------------

def test_owner_unknown_tag_is_written_and_asked(tmp_path, tag_list, store):
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    result, questions = run(agent, "note about #violin scales", "save_knowledge",
                            {"name": "Scales", "content": "c major", "tags": ["violin"]})
    assert result["ok"], result
    kw = agent.memory.save_knowledge.call_args.kwargs
    assert kw["tags"] == ["violin"]
    assert len(questions) == 1
    q = questions[0]
    assert q["kind"] == "new" and q["tag"] == "violin"
    assert q["refs"] == [{"kind": "file", "path": "60-knowledge/notes/Scales.md"}]
    assert len(q["id"]) == 8 and int(q["id"], 16) >= 0
    # Persisted, so the tap route can find it.
    assert store.get(q["id"])["tag"] == "violin"


def test_mazkir_unknown_tag_is_proposed_not_written(tmp_path, tag_list, store):
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    result, questions = run(agent, "save that pasta recipe", "save_knowledge",
                            {"name": "Pasta", "content": "boil", "tags": ["cooking", "music"]})
    assert result["ok"]
    assert agent.memory.save_knowledge.call_args.kwargs["tags"] == ["music"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("propose", "cooking")]
    assert questions[0]["refs"] == [{"kind": "file", "path": "60-knowledge/notes/Pasta.md"}]


def test_owner_variant_is_canonical_without_question(tmp_path, tag_list, store):
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    _, questions = run(agent, "practised #keys today", "save_knowledge",
                       {"name": "Practice", "content": "x", "tags": ["#Keys", "development"]})
    assert agent.memory.save_knowledge.call_args.kwargs["tags"] == ["piano", "dev"]
    assert questions == []


def test_one_question_per_tag_per_turn(tmp_path, tag_list, store):
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    with collecting(store) as questions, tag_questions.owner_message("two recipes"):
        for name in ("Pasta", "Soup"):
            agent.run_tool("save_knowledge", {"name": name, "content": "x", "tags": ["Cooking"],
                                              "_confidence": 0.99})
    assert len(questions) == 1
    assert questions[0]["refs"] == [
        {"kind": "file", "path": "60-knowledge/notes/Pasta.md"},
        {"kind": "file", "path": "60-knowledge/notes/Soup.md"},
    ]
    assert store.get(questions[0]["id"])["refs"] == questions[0]["refs"]


def test_no_list_no_questions(tmp_path, store):
    no_list = TagList(tmp_path / "empty-vault")
    agent = make_agent(tmp_path, tag_list=no_list, store=store)
    _, questions = run(agent, "save it", "save_knowledge",
                       {"name": "X", "content": "x", "tags": ["#Cooking", "cooking", "piano"]})
    assert agent.memory.save_knowledge.call_args.kwargs["tags"] == ["Cooking", "piano"]
    assert questions == []
    # And with no TagList at all, tags pass through as today.
    bare = make_agent(tmp_path, tag_list=None, store=store)
    _, questions = run(bare, "save it", "save_knowledge",
                       {"name": "Y", "content": "y", "tags": ["anything"]})
    assert bare.memory.save_knowledge.call_args.kwargs["tags"] == ["anything"]
    assert questions == []


def test_closest_is_offered(tag_list):
    with collecting() as questions:
        written = apply_tags(["development-session"], tag_list=tag_list,
                             message="#development-session done",
                             item_ref={"kind": "event", "date": "2026-12-26", "event_id": "e1"})
    assert written == ["development-session"]
    assert questions[0]["closest"] == "dev"
    assert questions[0]["refs"] == [{"kind": "event", "date": "2026-12-26", "event_id": "e1"}]


def test_system_tags_pass_and_are_never_asked(tag_list):
    with collecting() as questions:
        written = apply_tags(["habit", "#task", "goal"], tag_list=tag_list, message="",
                             item_ref={"kind": "file", "path": "x.md"})
    assert written == ["habit", "task", "goal"]
    assert questions == []


def test_dismissed_today_is_not_asked_again(tag_list, store):
    store.dismiss("violin")
    with collecting(store) as questions:
        written = apply_tags(["violin", "cooking"], tag_list=tag_list, message="#violin",
                             item_ref={"kind": "file", "path": "x.md"})
    assert written == ["violin"]          # the owner's word is still kept
    assert [q["tag"] for q in questions] == ["cooking"]


def test_store_drops_records_after_seven_days(tmp_path, store):
    store.save({"id": "aaaaaaaa", "kind": "new", "tag": "x", "closest": None, "refs": []})
    raw = json.loads(store.path.read_text())
    raw["questions"]["aaaaaaaa"]["created"] = "2026-01-01T00:00:00+02:00"
    raw["dismissed"]["old"] = "2026-01-01"
    store.path.write_text(json.dumps(raw))
    store.save({"id": "bbbbbbbb", "kind": "new", "tag": "y", "closest": None, "refs": []})
    assert store.get("aaaaaaaa") is None
    assert store.get("bbbbbbbb")["tag"] == "y"
    assert "old" not in json.loads(store.path.read_text())["dismissed"]


def test_outside_a_turn_nothing_is_recorded(tag_list):
    written = apply_tags(["violin"], tag_list=tag_list, message="#violin",
                         item_ref={"kind": "file", "path": "x.md"})
    assert written == ["violin"]


def test_parallel_tool_batch_still_collects(tmp_path, tag_list, store):
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    calls = [
        {"id": "t1", "name": "save_knowledge", "input": {"name": "A", "content": "a", "tags": ["cooking"]}},
        {"id": "t2", "name": "save_knowledge", "input": {"name": "B", "content": "b", "tags": ["baking"]}},
    ]
    gate = {"t1": (0.99, None), "t2": (0.99, None)}
    with collecting(store) as questions, tag_questions.owner_message("two notes on #cooking"):
        agent._execute_tool_batch(calls, gate)
    # The worker threads see the turn's message as well as its collector.
    assert sorted((q["tag"], q["kind"]) for q in questions) == [("baking", "propose"), ("cooking", "new")]


# -- create tools ------------------------------------------------------------

def test_create_goal_unlisted_category_stays_out_of_tags(vault_path):
    from src.services.vault_service import VaultService
    write_list(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(TagList(vault_path))
    unlisted = vault.create_goal("Run a marathon", category="career")
    assert unlisted["metadata"]["category"] == "career"
    assert unlisted["metadata"]["tags"] == ["goal"]
    listed = vault.create_goal("Get fit", category="Health")
    assert listed["metadata"]["tags"] == ["goal", "health"]
    # No list: as before.
    bare = VaultService(vault_path, TZ)
    assert bare.create_goal("Learn chess", category="career")["metadata"]["tags"] == ["goal", "career"]


def test_create_habit_owner_category_is_asked_about(tmp_path, vault_path, store):
    from src.services.cards.habitbook import HabitBook
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.vault_service import VaultService
    write_list(vault_path)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(tags)
    index = CardIndex(vault.vault_path)
    vault.attach_habit_book(HabitBook(vault, index, CardStore(vault, index)))
    agent = make_agent(tmp_path, tag_list=tags, store=store, vault=vault)

    result, questions = run(agent, "track violin practice daily, category violin", "create_habit",
                            {"name": "Violin practice", "category": "violin"})
    assert result["ok"], result
    path = result["data"]["path"]
    meta = frontmatter.load(vault_path / path).metadata
    assert meta["tags"] == ["habit", "violin"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("new", "violin")]
    assert questions[0]["refs"] == [{"kind": "file", "path": path}]

    # A category the agent chose on its own is proposed, and the habit waits on nothing.
    result, questions = run(agent, "track stretching", "create_habit",
                            {"name": "Stretching", "category": "wellness"})
    assert result["ok"], result
    meta = frontmatter.load(vault_path / result["data"]["path"]).metadata
    assert meta["tags"] == ["habit"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("propose", "wellness")]

    # No category given: no category invented.
    result, questions = run(agent, "track flossing", "create_habit", {"name": "Flossing"})
    assert frontmatter.load(vault_path / result["data"]["path"]).metadata["tags"] == ["habit"]
    assert questions == []


def test_create_task_category_goes_through_the_list(tmp_path, vault_path, store):
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.cards.taskbook import TaskBook
    from src.services.vault_service import VaultService
    write_list(vault_path)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(tags)
    index = CardIndex(vault.vault_path)
    vault.attach_task_book(TaskBook(vault, index, CardStore(vault, index), TZ))
    agent = make_agent(tmp_path, tag_list=tags, store=store, vault=vault)

    result, questions = run(agent, "remind me to tune the keys", "create_task",
                            {"name": "Tune piano", "category": "keys"})
    assert result["ok"], result
    assert frontmatter.load(vault_path / result["data"]["path"]).metadata["tags"] == ["task", "piano"]
    assert questions == []

    result, questions = run(agent, "buy flour", "create_task", {"name": "Buy flour", "category": "groceries"})
    assert frontmatter.load(vault_path / result["data"]["path"]).metadata["tags"] == ["task"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("propose", "groceries")]

    result, questions = run(agent, "call mom", "create_task", {"name": "Call mom"})
    assert frontmatter.load(vault_path / result["data"]["path"]).metadata["tags"] == ["task"]


def test_event_tags_param_normalised(tmp_path, tag_list, store):
    from src.services.events_service import EventsService
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tag_list, store=store, events=events)
    assert "tags" in agent.tools["create_event"]["schema"]["input_schema"]["properties"]
    assert "tags" in agent.tools["update_event"]["schema"]["input_schema"]["properties"]

    result, questions = run(agent, "worked on mazkir #development 10-11", "create_event", {
        "name": "Mazkir", "date": "2026-12-20",
        "start_time": "2026-12-20T10:00", "end_time": "2026-12-20T11:00",
        "tags": ["Development", "cooking"],
    })
    assert result["ok"], result
    event_id = result["data"]["event_id"]
    stored = next(e for e in events.get_events("2026-12-20") if e["id"] == event_id)
    assert stored["tags"] == ["dev"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("propose", "cooking")]
    assert questions[0]["refs"] == [{"kind": "event", "date": "2026-12-20", "event_id": event_id}]

    result, questions = run(agent, "that was #violin too", "update_event", {
        "event_id": event_id, "date": "2026-12-20", "tags": ["dev", "violin"],
    })
    assert result["ok"], result
    stored = next(e for e in events.get_events("2026-12-20") if e["id"] == event_id)
    assert stored["tags"] == ["dev", "violin"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("new", "violin")]
    assert questions[0]["refs"] == [{"kind": "event", "date": "2026-12-20", "event_id": event_id}]

    # Sending the full list back keeps an unlisted tag already on the block, unasked.
    result, questions = run(agent, "add music to it", "update_event", {
        "event_id": event_id, "date": "2026-12-20", "tags": ["dev", "VIOLIN", "music"],
    })
    stored = next(e for e in events.get_events("2026-12-20") if e["id"] == event_id)
    assert stored["tags"] == ["dev", "violin", "music"]
    assert questions == []


def test_update_event_tags_reach_both_halves_of_a_split_block(tmp_path, tag_list, store):
    from src.services.events_service import EventsService
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tag_list, store=store, events=events)
    result, _ = run(agent, "late session", "create_event", {
        "name": "Hacking", "date": "2026-12-20",
        "start_time": "2026-12-20T23:00", "end_time": "2026-12-21T01:00",
    })
    first, second = result["data"]["days"]
    run(agent, "it was #development", "update_event",
        {"event_id": first["event_id"], "date": first["date"], "tags": ["development"]})
    other = next(e for e in events.get_events(second["date"]) if e["id"] == second["event_id"])
    assert other["tags"] == ["dev"]


def test_update_task_category_goes_through_the_list(tmp_path, vault_path, store):
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.cards.taskbook import TaskBook
    from src.services.vault_service import VaultService
    write_list(vault_path)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(tags)
    index = CardIndex(vault.vault_path)
    vault.attach_task_book(TaskBook(vault, index, CardStore(vault, index), TZ))
    agent = make_agent(tmp_path, tag_list=tags, store=store, vault=vault)
    result, _ = run(agent, "tune the piano", "create_task", {"name": "Tune piano", "category": "music"})
    path = result["data"]["path"]

    def tags_now():
        return frontmatter.load(vault_path / path).metadata["tags"]

    # Mazkir's unlisted category: not written, proposed.
    result, questions = run(agent, "file it somewhere sensible", "update_task",
                            {"name": "Tune piano", "category": "chores"})
    assert result["ok"], result
    assert tags_now() == ["task", "music"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("propose", "chores")]
    assert questions[0]["refs"] == [{"kind": "file", "path": path}]

    # A variant is written as its tag, with no question.
    result, questions = run(agent, "it's a keys thing", "update_task", {"name": "Tune piano", "category": "Keys"})
    assert tags_now() == ["task", "piano"]
    assert questions == []

    # The owner's unlisted category: written, asked about.
    result, questions = run(agent, "put it under #maintenance", "update_task",
                            {"name": "Tune piano", "category": "maintenance"})
    assert tags_now() == ["task", "maintenance"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("new", "maintenance")]


def test_card_tools_normalise_tags(tmp_path, vault_path, store):
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.vault_service import VaultService
    write_list(vault_path)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    index = CardIndex(vault.vault_path)
    agent = make_agent(tmp_path, tag_list=tags, store=store, vault=vault,
                       cards=index, card_store=CardStore(vault, index))

    result, questions = run(agent, "band practice is #music and #jazz", "create_card", {
        "category": "activity", "name": "Band practice", "fields": {"tags": ["Music", "jazz", "fun"]},
    })
    assert result["ok"], result
    path = result["data"]["path"]
    assert frontmatter.load(vault_path / path).metadata["tags"] == ["music", "jazz"]
    assert sorted((q["kind"], q["tag"]) for q in questions) == [("new", "jazz"), ("propose", "fun")]

    result, questions = run(agent, "it's piano really", "update_card", {
        "name": "Band practice", "fields": {"tags": ["keys", "rock"]},
    })
    assert result["ok"], result
    assert frontmatter.load(vault_path / path).metadata["tags"] == ["piano"]
    assert [(q["kind"], q["tag"]) for q in questions] == [("propose", "rock")]
    assert questions[0]["refs"] == [{"kind": "file", "path": path}]

    run(agent, "it's #jazz piano", "update_card", {"name": "Band practice", "fields": {"tags": ["piano", "jazz"]}})
    result, questions = run(agent, "add music", "update_card", {
        "name": "Band practice", "fields": {"tags": ["piano", "jazz", "music"]},
    })
    assert frontmatter.load(vault_path / path).metadata["tags"] == ["piano", "jazz", "music"]
    assert questions == []


# -- the prompt and the reply ------------------------------------------------

def test_static_prefix_lists_tags_and_the_rule(tmp_path, tag_list):
    agent = make_agent(tmp_path, tag_list=tag_list)
    prefix = agent._build_static_prefix()
    assert "## Tags" in prefix
    assert "dev — software work" in prefix
    assert "piano" in prefix
    assert "Use only these tags" in prefix and "propose" in prefix
    assert "## Tags" not in make_agent(tmp_path)._build_static_prefix()


def test_handle_message_collects_tag_questions_and_keeps_the_message(tmp_path, tag_list, store):
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    seen = {}

    def inner(*a, **k):
        seen["message"] = tag_questions.current_message()
        agent.run_tool("save_knowledge", {"name": "N", "content": "c", "tags": ["violin"]})
        return AgentResponse(response="ok")

    agent._handle_message_inner = inner
    res = agent.handle_message(text="a #violin note", chat_id=1)
    assert seen["message"] == "a #violin note"
    assert [(q["kind"], q["tag"]) for q in res.tag_questions] == [("new", "violin")]
    assert tag_questions.current_message() is None


def test_two_overlapping_turns_keep_their_own_message(tmp_path, tag_list, store):
    import threading
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    both_in = threading.Barrier(2, timeout=5)
    results = {}

    def inner(text, *a, **k):
        both_in.wait()      # both turns are open before either calls a tool
        agent.run_tool("save_knowledge", {"name": text[:5], "content": "c", "tags": ["violin"]})
        both_in.wait()      # neither ends (and resets) before the other has run its tool
        return AgentResponse(response="ok")

    agent._handle_message_inner = inner

    def turn(text):
        results[text] = agent.handle_message(text=text, chat_id=1)

    threads = [threading.Thread(target=turn, args=(t,)) for t in ("owner #violin", "plain words")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [(q["kind"], q["tag"]) for q in results["owner #violin"].tag_questions] == [("new", "violin")]
    assert [(q["kind"], q["tag"]) for q in results["plain words"].tag_questions] == [("propose", "violin")]


def test_run_tool_message_is_the_owners(tmp_path, tag_list, store):
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    with collecting(store) as questions:
        agent.run_tool("save_knowledge", {"name": "N", "content": "c", "tags": ["violin"]},
                       message="#violin practice")
    assert agent.memory.save_knowledge.call_args.kwargs["tags"] == ["violin"]
    assert [q["kind"] for q in questions] == ["new"]
    assert tag_questions.current_message() is None


def test_confirmed_call_uses_the_original_message(tmp_path, tag_list, store):
    from src.services.agent_service import PendingAction
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    agent.pending_confirmations["a1"] = PendingAction(
        chat_id=1, messages=[], assistant_response=MagicMock(content=[]), executed_results=[],
        pending_calls=[{"id": "c1", "name": "save_knowledge",
                        "input": {"name": "N", "content": "c", "tags": ["violin"]}}],
        message="note it as #violin",
    )
    agent._run_agent_turn = MagicMock(return_value=AgentResponse(response="done"))
    res = agent.handle_confirmation(1, "a1", "yes")
    assert agent.memory.save_knowledge.call_args.kwargs["tags"] == ["violin"]
    assert [(q["kind"], q["tag"]) for q in res.tag_questions] == [("new", "violin")]


def test_message_route_returns_tag_questions():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from unittest.mock import patch
    from src.api.routes.message import _on_reply, router

    q = [{"id": "abcd1234", "kind": "new", "tag": "violin", "closest": None,
          "refs": [{"kind": "file", "path": "x.md"}]}]

    def fake_handle_message(text, chat_id, stream_callback=None, **kw):
        if stream_callback is not None:
            stream_callback("ok")
        return AgentResponse(response="ok", tag_questions=q)

    app = FastAPI()
    app.include_router(router)
    agent_mock = MagicMock()
    agent_mock.handle_message.side_effect = fake_handle_message
    agent_mock.handle_confirmation.return_value = AgentResponse(response="ok", tag_questions=q)
    with patch("src.api.routes.message.get_agent", return_value=agent_mock):
        client = TestClient(app)
        assert client.post("/message", json={"text": "hi", "chat_id": 1}).json()["tag_questions"] == q
        with client.stream("POST", "/message?stream=true", json={"text": "hi", "chat_id": 1}) as r:
            done = [json.loads(line[6:]) for line in r.iter_lines()
                    if line.startswith("data: ") and '"done"' in line]
        assert done[0]["response"]["tag_questions"] == q
        confirm = client.post("/message/confirm", json={"chat_id": 1, "action_id": "a", "response": "yes"})
        assert confirm.json()["tag_questions"] == q

    assert _on_reply(response="x", route="agent", receipt=None,
                     result=AgentResponse(response="x", tag_questions=q))["tag_questions"] == q
    assert _on_reply(response="x", route="fast", receipt=None)["tag_questions"] == []


# -- results say what was written (final review I1) ----------------------------
#
# A proposal is not written, and the agent cannot tell which of its tags are listed. So every
# tagging tool's result names `tags_written` (what the item now has) and `tags_proposed` (not
# written; the owner is asked), and the reply claims only the first.

def test_save_knowledge_result_says_written_and_proposed(tmp_path, tag_list, store):
    agent = make_agent(tmp_path, tag_list=tag_list, store=store)
    result, _ = run(agent, "note about #violin", "save_knowledge",
                    {"name": "Scales", "content": "c", "tags": ["violin", "cooking", "Music"]})
    assert result["data"]["tags_written"] == ["violin", "music"]
    assert result["data"]["tags_proposed"] == ["cooking"]

    # A proposal the owner dismissed today is neither written nor asked: not reported either.
    store.dismiss("baking")
    result, questions = run(agent, "another", "save_knowledge",
                            {"name": "Bread", "content": "b", "tags": ["baking", "piano"]})
    assert result["data"]["tags_written"] == ["piano"]
    assert result["data"]["tags_proposed"] == [] and questions == []

    # No list: everything is written as given, nothing proposed.
    bare = make_agent(tmp_path, tag_list=None, store=store)
    result, _ = run(bare, "save it", "save_knowledge", {"name": "Y", "content": "y", "tags": ["anything"]})
    assert result["data"]["tags_written"] == ["anything"] and result["data"]["tags_proposed"] == []


def test_event_results_say_written_and_proposed(tmp_path, tag_list, store):
    from src.services.events_service import EventsService
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tag_list, store=store, events=events)
    result, _ = run(agent, "worked on mazkir #development", "create_event", {
        "name": "Mazkir", "date": "2026-12-20",
        "start_time": "2026-12-20T10:00", "end_time": "2026-12-20T11:00",
        "tags": ["Development", "cooking"],
    })
    assert result["data"]["tags_written"] == ["dev"]
    assert result["data"]["tags_proposed"] == ["cooking"]
    event_id = result["data"]["event_id"]

    result, _ = run(agent, "that was #violin too", "update_event", {
        "event_id": event_id, "date": "2026-12-20", "tags": ["dev", "violin", "baking"],
    })
    assert result["data"]["tags_written"] == ["dev", "violin"]
    assert result["data"]["tags_proposed"] == ["baking"]

    # An event call with no tags says nothing about tags.
    result, _ = run(agent, "rename it", "update_event", {"event_id": event_id, "date": "2026-12-20",
                                                         "name": "Mazkir work"})
    assert "tags_written" not in result["data"] and "tags_proposed" not in result["data"]


def test_card_results_say_written_and_proposed(tmp_path, vault_path, store):
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.vault_service import VaultService
    write_list(vault_path)
    vault = VaultService(vault_path, TZ)
    index = CardIndex(vault.vault_path)
    agent = make_agent(tmp_path, tag_list=TagList(vault_path), store=store, vault=vault,
                       cards=index, card_store=CardStore(vault, index))

    result, _ = run(agent, "band practice is #jazz", "create_card", {
        "category": "activity", "name": "Band practice", "fields": {"tags": ["Music", "jazz", "fun"]},
    })
    assert result["data"]["tags_written"] == ["music", "jazz"]
    assert result["data"]["tags_proposed"] == ["fun"]

    result, _ = run(agent, "it's piano really", "update_card", {
        "name": "Band practice", "fields": {"tags": ["keys", "rock"]},
    })
    assert result["data"]["tags_written"] == ["piano"]
    assert result["data"]["tags_proposed"] == ["rock"]

    result, _ = run(agent, "note it", "update_card", {"name": "Band practice", "body": "Tuesdays."})
    assert "tags_written" not in result["data"]


def test_task_habit_goal_results_say_written_and_proposed(tmp_path, vault_path, store):
    from src.services.cards.habitbook import HabitBook
    from src.services.cards.index import CardIndex
    from src.services.cards.store import CardStore
    from src.services.cards.taskbook import TaskBook
    from src.services.vault_service import VaultService
    write_list(vault_path)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(tags)
    index = CardIndex(vault.vault_path)
    vault.attach_task_book(TaskBook(vault, index, CardStore(vault, index), TZ))
    vault.attach_habit_book(HabitBook(vault, index, CardStore(vault, index)))
    agent = make_agent(tmp_path, tag_list=tags, store=store, vault=vault)

    result, _ = run(agent, "buy flour", "create_task", {"name": "Buy flour", "category": "groceries"})
    assert result["data"]["tags_written"] == ["task"]
    assert result["data"]["tags_proposed"] == ["groceries"]

    result, _ = run(agent, "it's a #health thing", "update_task", {"name": "Buy flour", "category": "health"})
    assert result["data"]["tags_written"] == ["task", "health"]
    assert result["data"]["tags_proposed"] == []
    result, _ = run(agent, "file it", "update_task", {"name": "Buy flour", "category": "chores"})
    assert result["data"]["tags_written"] == ["task", "health"]
    assert result["data"]["tags_proposed"] == ["chores"]

    result, _ = run(agent, "track stretching", "create_habit", {"name": "Stretching", "category": "wellness"})
    assert result["data"]["tags_written"] == ["habit"]
    assert result["data"]["tags_proposed"] == ["wellness"]

    result, _ = run(agent, "goal: run a marathon", "create_goal", {"name": "Run a marathon"})
    assert result["data"]["tags_written"] == frontmatter.load(
        vault_path / result["data"]["path"]).metadata["tags"]
    assert result["data"]["tags_proposed"] == []


def test_static_prefix_says_claim_only_tags_written(tmp_path, tag_list):
    prefix = make_agent(tmp_path, tag_list=tag_list)._build_static_prefix()
    assert "tags_written" in prefix and "tags_proposed" in prefix
