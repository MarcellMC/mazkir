"""The agent's task tools on task cards (memory cards step 4, task 4).

With a TaskBook attached to the vault, list/create/update/complete/archive/delete_task
act on cards in 20-cards/activities/ through the book and the card store, never on
40-tasks/active/, and a book error comes back as the tool's error code.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import frontmatter
import pytest

from src.services.agent_service import AgentService
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore, CardWriteError
from src.services.cards.taskbook import TaskBook

TZ = "Asia/Jerusalem"
TODAY = datetime.now(ZoneInfo(TZ)).date()


@pytest.fixture
def vault(vault_service):
    """The conftest vault (legacy files still in 40-tasks/active/) with a book attached."""
    index = CardIndex(vault_service.vault_path)
    vault_service.attach_task_book(TaskBook(vault_service, index, CardStore(vault_service, index), TZ))
    return vault_service


def make_agent(vault, calendar=None) -> AgentService:
    book = vault.task_book
    return AgentService(
        claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=calendar,
        events=MagicMock(), cards=book._index, card_store=book._store,
    )


@pytest.fixture
def agent(vault):
    return make_agent(vault)


def run(agent, tool, **params) -> dict:
    """Through the executor: pre-hooks (schema), handler, post-hooks."""
    risk = agent.tools[tool]["risk"]
    return agent._execute_tool_inner(tool, {**params, "_confidence": 0.99}, risk=risk)


def on_disk(vault, rel) -> tuple[dict, str]:
    post = frontmatter.load(vault.vault_path / rel)
    return dict(post.metadata), post.content


def legacy_files(vault) -> list[str]:
    return sorted(p.name for p in (vault.vault_path / "40-tasks" / "active").glob("*.md"))


def test_list_tasks_has_board_sections(vault, agent):
    book = vault.task_book
    book.create("Pay the fine", due=TODAY - timedelta(days=3), priority=4, today=TODAY)
    book.create("Call the bank", due=TODAY + timedelta(days=1), today=TODAY)
    book.create("Plan the trip", due=TODAY + timedelta(days=90), priority=2, today=TODAY)

    result = run(agent, "list_tasks")

    assert result["ok"] is True
    data = result["data"]
    assert [i["name"] for i in data["needs_decision"]] == ["Pay the fine"]
    assert [i["name"] for i in data["coming_up"]] == ["Call the bank"]  # never the overdue one
    assert [o["name"] for o in data["overdue"]] == ["Pay the fine"]
    listed = {e["name"] for group in data["file_tier_by_priority"].values() for e in group}
    assert listed == {"Pay the fine", "Call the bank", "Plan the trip"}  # cards, not 40-tasks/
    fine = data["file_tier_by_priority"][4][0]
    assert fine["path"] == "20-cards/activities/Pay the fine.md"
    assert fine["due_date"] == (TODAY - timedelta(days=3)).isoformat()


def test_create_task_rejects_scheduled_at(vault, agent):
    props = agent.tools["create_task"]["schema"]["input_schema"]["properties"]
    assert "scheduled_at" not in props and "due_soft" not in props
    assert {"due", "repeat", "heads_up", "belongs_to", "due_date"} <= props.keys()
    description = agent.tools["create_task"]["schema"]["description"]
    assert ("`due` is a deadline, never the day you plan to do it: for that, "
            "create_event with `card` set to this task.") in description

    result = run(agent, "create_task", name="Renew passport", scheduled_at="2026-12-30T10:00")

    assert result["ok"] is False
    assert result["error"]["code"] == "SCHEMA_INVALID"
    assert "create_event" in result["error"]["message"]
    assert not (vault.vault_path / "20-cards" / "activities" / "Renew passport.md").exists()


def test_create_task_writes_a_card_with_its_new_fields(vault, agent):
    due = TODAY + timedelta(days=5)
    result = run(agent, "create_task", name="Water plants", due_date=due.isoformat(),
                 repeat="weekly", heads_up="2d", category="home", priority=4)

    assert result["ok"] is True, result
    path = "20-cards/activities/Water plants.md"
    assert result["_items"] == [path] and result["data"]["due"] == due.isoformat()
    meta, _ = on_disk(vault, path)
    assert meta["due"] == due and "due_date" not in meta
    assert (meta["repeat"], meta["heads_up"], meta["priority"]) == ("weekly", "2d", 4)
    assert meta["tags"] == ["task", "home"]


def test_create_task_maps_a_book_error(agent):
    result = run(agent, "create_task", name="Water plants", repeat="weekly")  # no due

    assert result["ok"] is False
    assert result["error"]["code"] == "SCHEMA_INVALID"
    assert "due" in result["error"]["message"]


def test_update_task_due_date_alias_writes_due(vault, agent):
    vault.task_book.create("Renew passport", due=TODAY + timedelta(days=10), today=TODAY)
    new_due = TODAY + timedelta(days=20)

    result = run(agent, "update_task", name="passport", due_date=new_due.isoformat(), priority=5)

    assert result["ok"] is True, result
    meta, body = on_disk(vault, "20-cards/activities/Renew passport.md")
    assert meta["due"] == new_due and "due_date" not in meta
    assert meta["priority"] == 5
    history = body.split("## History", 1)[1]
    assert f"- {TODAY.isoformat()}: " in history
    assert "priority 3 → 5" in history and f"due {(TODAY + timedelta(days=10)).isoformat()} → {new_due.isoformat()}" in history
    assert legacy_files(vault)  # 40-tasks/active/ untouched


def test_update_task_retires_a_hand_typed_due_date(vault, agent):
    """A card hand-edited in Obsidian with the old `due_date:` is never written back with it."""
    vault.write_file("20-cards/activities/Send form.md", {
        "type": "card", "category": "activity", "name": "Send form", "status": "active",
        "tags": ["task"], "due_date": (TODAY + timedelta(days=4)).isoformat(),
    }, "")
    vault.task_book._index.refresh(force=True)

    result = run(agent, "update_task", name="Send form", due=(TODAY + timedelta(days=6)).isoformat())

    assert result["ok"] is True, result
    meta, _ = on_disk(vault, "20-cards/activities/Send form.md")
    assert meta["due"] == TODAY + timedelta(days=6) and "due_date" not in meta


def test_update_task_pause_and_note(vault, agent):
    vault.task_book.create("Fix the bike", today=TODAY)

    result = run(agent, "update_task", name="Fix the bike", status="paused", append_note="Waiting on a part.")

    assert result["ok"] is True, result
    meta, body = on_disk(vault, "20-cards/activities/Fix the bike.md")
    assert meta["status"] == "paused"
    assert "Waiting on a part." in body and "status active → paused" in body


def test_update_task_refuses_done_through_status(vault, agent):
    vault.task_book.create("Fix the bike", today=TODAY)

    result = run(agent, "update_task", name="Fix the bike", status="done")  # not in the enum

    assert result["ok"] is False and result["error"]["code"] == "SCHEMA_INVALID"
    with pytest.raises(CardWriteError, match="complete_task"):
        vault.task_book.update("Fix the bike", {"status": "done"}, today=TODAY)
    assert on_disk(vault, "20-cards/activities/Fix the bike.md")[0]["status"] == "active"


def test_complete_repeating_returns_next_due(vault):
    card = vault.task_book.create("Water plants", due=TODAY, repeat="weekly", today=TODAY)
    vault.update_google_event_id(card.path, "evt9")
    calendar = MagicMock(is_initialized=True)
    calendar.sync_task.return_value = "evt9"
    agent = make_agent(vault, calendar)

    result = run(agent, "complete_task", task_name="Water plants")

    assert result["ok"] is True, result
    assert result["data"]["repeating"] is True
    assert result["data"]["next_due"] == (TODAY + timedelta(days=7)).isoformat()
    calendar.mark_event_complete.assert_not_called()  # the hook moved the event instead
    assert on_disk(vault, card.path)[0]["status"] == "active"


def test_complete_one_off_marks_google_once_then_already_done(vault):
    card = vault.task_book.create("Send form", due=TODAY, today=TODAY)
    vault.update_google_event_id(card.path, "evt2")
    calendar = MagicMock(is_initialized=True)
    calendar.mark_event_complete.return_value = True
    agent = make_agent(vault, calendar)

    first = run(agent, "complete_task", task_name="Send form")
    second = run(agent, "complete_task", task_name="Send form")

    assert first["ok"] is True and "repeating" not in first["data"]
    calendar.mark_event_complete.assert_called_once_with("evt2")
    assert second["ok"] is False and second["error"]["code"] == "ALREADY_DONE"


def test_archive_task_drops_the_card(vault, agent):
    assert agent.tools["archive_task"]["schema"]["description"] == (
        "Drop a task (status retired); it stays readable, not done.")
    vault.task_book.create("Learn the oud", today=TODAY)

    result = run(agent, "archive_task", task_name="Learn the oud")

    assert result["ok"] is True, result
    meta, body = on_disk(vault, "20-cards/activities/Learn the oud.md")
    assert meta["status"] == "retired" and "dropped" in body


def test_delete_task_removes_card(vault, agent):
    vault.task_book.create("Throwaway", today=TODAY)
    before = legacy_files(vault)

    result = run(agent, "delete_task", task_name="Throwaway")

    assert result["ok"] is True, result
    assert result["data"]["deleted"] == "Throwaway"
    assert not (vault.vault_path / "20-cards" / "activities" / "Throwaway.md").exists()
    assert vault.task_book.find("Throwaway") is None
    assert legacy_files(vault) == before


def test_update_task_keeps_a_repeating_task_dated(vault, agent):
    vault.task_book.create("Water plants", due=TODAY, repeat="weekly", today=TODAY)

    result = run(agent, "update_task", name="Water plants", due=None)

    assert result["ok"] is False and result["error"]["code"] == "SCHEMA_INVALID"
    assert on_disk(vault, "20-cards/activities/Water plants.md")[0]["due"] == TODAY


def test_update_task_sets_belongs_to_as_a_link(vault, agent):
    vault.task_book.create("Book flights", today=TODAY)

    result = run(agent, "update_task", name="Book flights", belongs_to="Trip to Rome")
    again = run(agent, "update_task", name="Book flights", belongs_to="[[Trip to Rome]]")

    assert result["data"]["changes"] == ["belongs_to — → Trip to Rome"]
    assert again["data"]["changes"] == []  # the same link, however it is written
    assert on_disk(vault, "20-cards/activities/Book flights.md")[0]["belongs_to"] == "[[Trip to Rome]]"


def test_any_update_rewrites_a_hand_typed_due_date_as_due(vault, agent):
    vault.write_file("20-cards/activities/Send form.md", {
        "type": "card", "category": "activity", "name": "Send form", "status": "active",
        "tags": ["task"], "due_date": (TODAY + timedelta(days=4)).isoformat(),
    }, "")
    vault.task_book._index.refresh(force=True)

    result = run(agent, "update_task", name="Send form", priority=4)

    assert result["data"]["changes"] == ["priority 3 → 4"]
    meta, _ = on_disk(vault, "20-cards/activities/Send form.md")
    assert meta["due"] == TODAY + timedelta(days=4) and "due_date" not in meta


# -- which card a name reaches (final review, Important 1 and 3) ---------------


def _seed(vault, name, **meta):
    vault.write_file(f"20-cards/activities/{name}.md", {
        "type": "card", "category": "activity", "name": name, "status": "active",
        "tags": ["task"], **meta,
    }, "")
    vault.task_book._index.refresh(force=True)


def test_a_done_card_never_shadows_the_active_task(vault, agent):
    _seed(vault, "Passport photos", status="done", done=TODAY - timedelta(days=5))
    _seed(vault, "Renew passport")

    result = run(agent, "complete_task", task_name="passport")

    assert result["ok"] is True, result
    assert result["data"]["task"] == "Renew passport"
    assert on_disk(vault, "20-cards/activities/Renew passport.md")[0]["status"] == "done"
    assert on_disk(vault, "20-cards/activities/Passport photos.md")[0]["status"] == "done"


@pytest.mark.parametrize("tool", ["complete_task", "archive_task"])
def test_a_non_task_card_name_never_reaches_a_task(vault, agent, tool):
    vault.write_file("20-cards/activities/Band practice.md", {
        "type": "card", "category": "activity", "name": "Band practice", "status": "active",
    }, "")
    _seed(vault, "Band practice flyers")

    result = run(agent, tool, task_name="Band practice")

    assert result["ok"] is False
    assert result["error"]["code"] == "PATH_NOT_FOUND"
    assert "not a task" in result["error"]["message"]
    assert on_disk(vault, "20-cards/activities/Band practice flyers.md")[0]["status"] == "active"


def test_create_task_over_a_done_name_says_how_to_reopen_and_update_task_reopens(vault, agent):
    _seed(vault, "Buy gift", status="done", done=TODAY - timedelta(days=5))

    clash = run(agent, "create_task", name="Buy gift")

    assert clash["ok"] is False and clash["error"]["code"] == "STATE_CONFLICT"
    assert "done task" in clash["error"]["message"]
    assert "update_task" in clash["error"]["message"]

    reopened = run(agent, "update_task", name="Buy gift", status="active")

    assert reopened["ok"] is True, reopened
    meta, body = on_disk(vault, "20-cards/activities/Buy gift.md")
    assert meta["status"] == "active" and "done" not in meta
    assert "status done → active" in body
