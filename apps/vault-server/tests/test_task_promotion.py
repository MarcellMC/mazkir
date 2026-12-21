"""Promotion from todos (memory cards step 4, task 5).

A todo that keeps rolling over is a task: `daily_rollover` names the candidates,
and `promote_daily_task` makes the card through the book and leaves
`[[<Card name>]]` in the note, keeping the todo's annotation.
"""
from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import frontmatter
import pytest

from src.services.agent_service import AgentService
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.cards.taskbook import TaskBook

TZ = "Asia/Jerusalem"


def _today() -> dt.date:
    return dt.date.today()


@pytest.fixture
def vault(vault_service):
    index = CardIndex(vault_service.vault_path)
    vault_service.attach_task_book(TaskBook(vault_service, index, CardStore(vault_service, index), TZ))
    return vault_service


@pytest.fixture
def agent(vault):
    book = vault.task_book
    return AgentService(
        claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=None,
        events=MagicMock(), cards=book._index, card_store=book._store,
    )


def note(vault, date: str) -> str:
    return vault.read_daily_note(date)["content"]


def test_rollover_lists_candidates_after_three_days(agent, vault):
    today = _today()
    old = (today - dt.timedelta(days=3)).isoformat()
    recent = (today - dt.timedelta(days=2)).isoformat()
    yesterday = (today - dt.timedelta(days=1)).isoformat()
    vault.write_daily_note(yesterday, (
        "## Tasks\n"
        f"- [ ] Renew passport — moved from [[{old}#Tasks]]\n"
        f"- [ ] Call plumber — moved from [[{recent}#Tasks]]\n"
        "- [ ] Buy milk\n"
    ))
    result = agent._tool_daily_rollover({})
    assert result["ok"] is True
    assert sorted(result["data"]["rolled"]) == ["Buy milk", "Call plumber", "Renew passport"]
    assert result["data"]["promote_candidates"] == [
        {"text": "Renew passport", "first_seen": old, "days": 3},
    ]


def test_a_promoted_todo_is_not_offered_again(agent, vault):
    today = _today()
    old = (today - dt.timedelta(days=5)).isoformat()
    yesterday = (today - dt.timedelta(days=1)).isoformat()
    vault.write_daily_note(yesterday, f"## Tasks\n- [ ] [[Renew passport]] — moved from [[{old}#Tasks]]\n")
    result = agent._tool_daily_rollover({})
    assert result["data"]["rolled"] == ["[[Renew passport]]"]
    assert result["data"]["promote_candidates"] == []


def test_rollover_without_old_todos_has_no_candidates(agent, vault):
    yesterday = (_today() - dt.timedelta(days=1)).isoformat()
    vault.write_daily_note(yesterday, "## Tasks\n- [ ] Buy milk\n")
    result = agent._tool_daily_rollover({})
    assert result["data"]["promote_candidates"] == []


def test_the_rollover_description_tells_the_agent_to_offer(agent):
    description = agent.tools["daily_rollover"]["schema"]["description"]
    assert ("If `promote_candidates` is not empty, offer to make each of them a task "
            "(promote_daily_task); a todo that keeps rolling over is a task.") in description


def test_promote_creates_task_card_and_links_note(agent, vault):
    today = _today().isoformat()
    first = (_today() - dt.timedelta(days=5)).isoformat()
    vault.write_daily_note(today, (
        "## Tasks\n"
        f"- [ ] Renew passport — moved from [[{first}#Tasks]]\n"
    ))
    result = agent._tool_promote_daily_task({"text": "passport", "priority": 4, "due_date": "2027-02-01"})
    assert result["ok"] is True
    assert result["data"]["name"] == "Renew passport"
    path = result["data"]["path"]
    assert path.startswith("20-cards/activities/")
    assert result["data"]["first_original"] == first

    post = frontmatter.load(vault.vault_path / path)
    assert post.metadata["category"] == "activity"
    assert "task" in post.metadata["tags"]
    assert post.metadata["priority"] == 4
    assert str(post.metadata["due"]) == "2027-02-01"
    # the todo's first-seen date is the card's `created`, not the day it was promoted
    assert str(post.metadata["created"]) == first
    assert str(post.metadata["updated"]) == _today().isoformat()

    # never a file in the old task folder
    assert not list((vault.vault_path / "40-tasks" / "active").glob("renew-passport*"))

    # the note line is a link to the card, keeping its annotation
    body = note(vault, today)
    assert f"- [ ] [[Renew passport]] — moved from [[{first}#Tasks]]" in body
    assert "- [ ] Renew passport" not in body


def test_promote_keeps_the_annotation_on_the_link_line(agent, vault):
    today = _today().isoformat()
    first = (_today() - dt.timedelta(days=4)).isoformat()
    vault.write_daily_note(today, f"## Tasks\n- [ ] Fix bike — moved from [[{first}#Tasks]]\n")
    assert agent._tool_promote_daily_task({"text": "bike"})["ok"] is True
    lines = [l for l in note(vault, today).splitlines() if l.startswith("- [ ]")]
    assert len(lines) == 1
    assert lines[0].startswith("- [ ] [[Fix bike]]")
    assert f"moved from [[{first}#Tasks]]" in lines[0]


def test_a_promoted_card_is_not_rolled_into_a_second_card(agent, vault):
    today = _today().isoformat()
    vault.write_daily_note(today, "## Tasks\n- [ ] Fix bike\n")
    assert agent._tool_promote_daily_task({"text": "bike"})["ok"] is True
    again = agent._tool_promote_daily_task({"text": "bike"})
    # the line is now a link to the card; promoting it again must not make a duplicate
    assert again["ok"] is False
    assert again["error"]["code"] == "ALREADY_DONE"
    assert len(list((vault.vault_path / "20-cards" / "activities").glob("*.md"))) == 1
