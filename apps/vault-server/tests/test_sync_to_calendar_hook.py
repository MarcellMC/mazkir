"""Tests for sync_to_calendar post-hook."""

from unittest.mock import MagicMock

import pytest

from src.services.hooks.sync_to_calendar import sync_to_calendar


def test_hook_noop_when_calendar_missing_from_ctx():
    ctx = {"vault": MagicMock(), "tool": {"schema": {"name": "create_task"}}}
    # Should not raise even with no calendar
    sync_to_calendar(
        params={"name": "X"},
        output={"ok": True, "data": {}, "_items": ["40-tasks/active/x.md"]},
        ctx=ctx,
    )


def test_hook_noop_when_calendar_uninitialized():
    calendar = MagicMock(is_initialized=False)
    vault = MagicMock()
    sync_to_calendar(
        params={"name": "X"},
        output={"ok": True, "data": {}, "_items": ["40-tasks/active/x.md"]},
        ctx={
            "calendar": calendar,
            "vault": vault,
            "tool": {"schema": {"name": "create_task"}},
        },
    )
    calendar.sync_task.assert_not_called()


def test_hook_noop_when_output_not_ok():
    calendar = MagicMock(is_initialized=True)
    vault = MagicMock()
    output = {"ok": False, "error": {"code": "PATH_NOT_FOUND"}, "_items": []}
    sync_to_calendar(
        params={"name": "X"},
        output=output,
        ctx={
            "calendar": calendar,
            "vault": vault,
            "tool": {"schema": {"name": "create_task"}},
        },
    )
    calendar.sync_task.assert_not_called()
    calendar.sync_habit.assert_not_called()
    # Verify error-shaped output is unchanged (no `data` key added)
    assert "data" not in output
    assert "calendar_sync" not in output


def test_hook_syncs_task_after_create():
    calendar = MagicMock(is_initialized=True)
    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "task", "name": "X", "due_date": "2026-06-10"},
        "content": "",
    }

    sync_to_calendar(
        params={"name": "X"},
        output={"ok": True, "data": {}, "_items": ["40-tasks/active/x.md"]},
        ctx={
            "calendar": calendar,
            "vault": vault,
            "tool": {"schema": {"name": "create_task"}},
        },
    )
    calendar.sync_task.assert_called_once()


def test_hook_syncs_habit():
    calendar = MagicMock(is_initialized=True)
    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "name": "Workout"},
        "content": "",
    }
    sync_to_calendar(
        params={"name": "Workout"},
        output={"ok": True, "data": {}, "_items": ["20-habits/workout.md"]},
        ctx={
            "calendar": calendar,
            "vault": vault,
            "tool": {"schema": {"name": "create_habit"}},
        },
    )
    calendar.sync_habit.assert_called_once()


def test_hook_marks_event_complete_when_completing_task_with_event_id():
    calendar = MagicMock(is_initialized=True)
    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "task", "name": "X", "google_event_id": "evt-123", "status": "done"},
        "content": "",
    }
    sync_to_calendar(
        params={"task_name": "X"},
        output={"ok": True, "data": {"task": "X"}, "_items": ["40-tasks/archive/x.md"]},
        ctx={
            "calendar": calendar,
            "vault": vault,
            "tool": {"schema": {"name": "complete_task"}},
        },
    )
    calendar.mark_event_complete.assert_called_once_with("evt-123")
    calendar.sync_task.assert_not_called()


def test_hook_failure_logs_but_does_not_raise():
    calendar = MagicMock(is_initialized=True)
    calendar.sync_task.side_effect = RuntimeError("GCal down")
    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "task", "name": "X", "due_date": "2026-06-10"},
        "content": "",
    }
    # MUST NOT raise
    sync_to_calendar(
        params={"name": "X"},
        output={"ok": True, "data": {}, "_items": ["40-tasks/active/x.md"]},
        ctx={
            "calendar": calendar,
            "vault": vault,
            "tool": {"schema": {"name": "create_task"}},
        },
    )


def test_hook_noop_on_delete_tools():
    """delete/archive tools may leave no item to sync — skip."""
    calendar = MagicMock(is_initialized=True)
    vault = MagicMock()
    sync_to_calendar(
        params={"task_name": "X"},
        output={"ok": True, "data": {}, "_items": ["40-tasks/active/x.md"]},
        ctx={
            "calendar": calendar,
            "vault": vault,
            "tool": {"schema": {"name": "delete_task"}},
        },
    )
    calendar.sync_task.assert_not_called()
    calendar.mark_event_complete.assert_not_called()


def _ctx(calendar, vault, tool_name="complete_habit"):
    return {
        "calendar": calendar,
        "vault": vault,
        "tool": {"schema": {"name": tool_name}},
    }


def _output(path="20-habits/dog-walk.md"):
    return {"ok": True, "data": {}, "_items": [path]}


def test_persists_new_event_id_to_the_habit_file():
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.sync_habit.return_value = "gcal_evt_1"

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "name": "Dog Walk", "google_event_id": None}
    }

    sync_to_calendar({}, _output(), _ctx(calendar, vault))

    vault.update_file.assert_called_once_with(
        "20-habits/dog-walk.md", {"google_event_id": "gcal_evt_1"}
    )


def test_existing_event_id_is_marked_complete_not_recreated():
    calendar = MagicMock()
    calendar.is_initialized = True

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "name": "Workout", "google_event_id": "gcal_old"}
    }

    sync_to_calendar({}, _output("20-habits/workout.md"), _ctx(calendar, vault))

    calendar.mark_event_complete.assert_called_once_with("gcal_old")
    calendar.sync_habit.assert_not_called()
    vault.update_file.assert_not_called()


def test_two_completions_create_only_one_calendar_event():
    """Regression: three dog walks produced three calendar entries."""
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.sync_habit.return_value = "gcal_evt_1"

    stored = {"type": "habit", "name": "Dog Walk", "google_event_id": None}
    vault = MagicMock()
    vault.read_file.side_effect = lambda p: {"metadata": dict(stored)}
    vault.update_file.side_effect = lambda p, updates: stored.update(updates)

    sync_to_calendar({}, _output(), _ctx(calendar, vault))
    sync_to_calendar({}, _output(), _ctx(calendar, vault))

    assert calendar.sync_habit.call_count == 1
    calendar.mark_event_complete.assert_called_once_with("gcal_evt_1")


def test_reports_when_calendar_is_not_configured():
    output = _output()
    sync_to_calendar({}, output, _ctx(None, MagicMock()))

    assert output["data"]["calendar_sync"] == {
        "ok": False,
        "attempted": False,
        "reason": "calendar_not_configured",
    }


def test_reports_failure_when_sync_raises():
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.sync_habit.side_effect = RuntimeError("gcal down")

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "google_event_id": None}
    }

    output = _output()
    sync_to_calendar({}, output, _ctx(calendar, vault))

    assert output["data"]["calendar_sync"]["ok"] is False
    assert "gcal down" in output["data"]["calendar_sync"]["reason"]


def test_reports_success_with_the_event_id():
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.sync_habit.return_value = "gcal_evt_1"

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "google_event_id": None}
    }

    output = _output()
    sync_to_calendar({}, output, _ctx(calendar, vault))

    assert output["data"]["calendar_sync"] == {
        "ok": True,
        "attempted": True,
        "event_id": "gcal_evt_1",
    }


def test_reports_failure_when_mark_complete_returns_false():
    """Regression: CalendarService.mark_event_complete catches HttpError and
    returns False. The hook discarded that return and stamped ok: True, so a
    stale event id / revoked token / quota trip was reported to the agent as a
    successful sync — the exact lie the reporting rule exists to prevent."""
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.mark_event_complete.return_value = False

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "google_event_id": "gcal_stale"}
    }

    output = _output()
    sync_to_calendar({}, output, _ctx(calendar, vault))

    calendar.mark_event_complete.assert_called_once_with("gcal_stale")
    assert output["data"]["calendar_sync"]["ok"] is False
    assert output["data"]["calendar_sync"]["reason"] == "mark_complete_failed"


def test_reports_success_when_mark_complete_returns_true():
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.mark_event_complete.return_value = True

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "google_event_id": "gcal_live"}
    }

    output = _output()
    sync_to_calendar({}, output, _ctx(calendar, vault))

    assert output["data"]["calendar_sync"]["ok"] is True
    assert output["data"]["calendar_sync"]["event_id"] == "gcal_live"


def test_awaits_the_async_mark_complete_return_value():
    """mark_event_complete is async in production — the falsy return arrives
    through a coroutine, not directly."""
    from unittest.mock import AsyncMock

    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.mark_event_complete = AsyncMock(return_value=False)

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "google_event_id": "gcal_stale"}
    }

    output = _output()
    sync_to_calendar({}, output, _ctx(calendar, vault))

    assert output["data"]["calendar_sync"]["ok"] is False
    assert output["data"]["calendar_sync"]["reason"] == "mark_complete_failed"


# --- `attempted`: "we tried and it failed" vs "there was nothing to do" ---


def test_task_without_a_due_date_is_not_a_calendar_failure():
    """sync_task returns None for any task without a due date — the common
    case. Stamping that as an unqualified ok: false made the agent announce a
    calendar failure every time an ordinary task was created."""
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.sync_task.return_value = None

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "task", "name": "Buy milk"},
        "content": "",
    }

    output = _output("40-tasks/active/buy-milk.md")
    sync_to_calendar({}, output, _ctx(calendar, vault, "create_task"))

    sync = output["data"]["calendar_sync"]
    assert sync["ok"] is False
    assert sync["attempted"] is False
    assert sync["reason"] == "no_due_date"
    calendar.sync_task.assert_not_called()


def test_task_with_a_due_date_that_yields_no_event_is_a_real_failure():
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.sync_task.return_value = None

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "task", "name": "Pay rent", "due_date": "2026-09-01"},
        "content": "",
    }

    output = _output("40-tasks/active/pay-rent.md")
    sync_to_calendar({}, output, _ctx(calendar, vault, "create_task"))

    sync = output["data"]["calendar_sync"]
    assert sync["ok"] is False
    assert sync["attempted"] is True
    assert sync["reason"] == "no_event_created"


def test_delete_is_not_a_calendar_failure():
    calendar = MagicMock()
    calendar.is_initialized = True

    output = _output("40-tasks/active/x.md")
    sync_to_calendar({}, output, _ctx(calendar, MagicMock(), "delete_task"))

    sync = output["data"]["calendar_sync"]
    assert sync["ok"] is False
    assert sync["attempted"] is False
    assert sync["reason"] == "not_applicable"


def test_a_raised_sync_error_is_an_attempted_failure():
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.sync_habit.side_effect = RuntimeError("gcal down")

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "google_event_id": None}
    }

    output = _output()
    sync_to_calendar({}, output, _ctx(calendar, vault))

    assert output["data"]["calendar_sync"]["attempted"] is True


def test_mark_complete_failure_is_an_attempted_failure():
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.mark_event_complete.return_value = False

    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "habit", "google_event_id": "gcal_stale"}
    }

    output = _output()
    sync_to_calendar({}, output, _ctx(calendar, vault))

    assert output["data"]["calendar_sync"]["attempted"] is True


def test_every_stamp_carries_attempted():
    """The prompt rule keys on `attempted`; a stamp without it would make the
    agent fall back to guessing."""
    cases = [
        # (calendar, vault metadata, tool name)
        (None, {"type": "habit"}, "complete_habit"),
        (MagicMock(is_initialized=True), {"type": "habit"}, "delete_habit"),
    ]
    for calendar, meta, tool in cases:
        vault = MagicMock()
        vault.read_file.return_value = {"metadata": meta}
        output = _output()
        sync_to_calendar({}, output, _ctx(calendar, vault, tool))
        assert "attempted" in output["data"]["calendar_sync"]


# -- habit cards and cancel-on-delete (memory cards step 2, task 2) -----------
#
# A real vault with a habit book and a task book attached, as production runs;
# only Google Calendar is a fake.

import datetime as dt
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import frontmatter

from src.services.cards.habitbook import HabitBook
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.cards.taskbook import TaskBook

_TZ = "Asia/Jerusalem"
_TODAY = dt.datetime.now(ZoneInfo(_TZ)).date()


@pytest.fixture
def card_vault(vault_service):
    index = CardIndex(vault_service.vault_path)
    store = CardStore(vault_service, index)
    vault_service.attach_task_book(TaskBook(vault_service, index, store, _TZ))
    vault_service.attach_habit_book(HabitBook(vault_service, index, store))
    return vault_service


@pytest.fixture
def fake_calendar():
    cal = MagicMock()
    cal.is_initialized = True
    cal.mark_event_complete = AsyncMock(return_value=True)
    cal.sync_habit = AsyncMock(return_value="ev-new")
    cal.cancel_event = AsyncMock(return_value=True)
    cal.uncancel_event = AsyncMock(return_value=True)
    return cal


def _habit_card(vault, name="Stretch", **extra):
    meta = {"type": "card", "category": "activity", "name": name, "status": "active",
            "tags": ["habit", "health"], "frequency": "daily", "streak": 0, "longest_streak": 0,
            "tokens_per_completion": 5, **extra}
    path = f"20-cards/activities/{name}.md"
    vault.write_file(path, meta, f"# {name}\n\n## Completion Log\n")
    return path


def _on_disk(vault, path) -> dict:
    return dict(frontmatter.load(vault.vault_path / path).metadata)


def _agent(vault, calendar):
    from src.services.agent_service import AgentService
    book = vault.task_book
    return AgentService(claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=calendar,
                        events=MagicMock(), cards=book._index, card_store=book._store)


def _run_tool(agent, tool, **params) -> dict:
    """Through the executor: pre-hooks, handler, post-hooks (so the calendar hook runs)."""
    risk = agent.tools[tool]["risk"]
    return agent._execute_tool_inner(tool, {**params, "_confidence": 0.99}, risk=risk)


def test_complete_habit_card_marks_event_complete(card_vault, fake_calendar):
    path = _habit_card(card_vault, google_event_id="ev-stretch")
    output = _output(path)

    sync_to_calendar({}, output, _ctx(fake_calendar, card_vault, "complete_habit"))

    fake_calendar.mark_event_complete.assert_awaited_once_with("ev-stretch")
    fake_calendar.sync_habit.assert_not_awaited()
    assert output["data"]["calendar_sync"] == {"ok": True, "attempted": True, "event_id": "ev-stretch"}


def test_update_habit_card_syncs_and_stores_new_event_id(card_vault, fake_calendar):
    path = _habit_card(card_vault, google_event_id="ev-gone")   # Google lost it: sync made a new one
    output = _output(path)

    sync_to_calendar({}, output, _ctx(fake_calendar, card_vault, "update_habit"))

    fake_calendar.sync_habit.assert_awaited_once()
    assert fake_calendar.sync_habit.await_args.args[0]["metadata"]["name"] == "Stretch"
    meta = _on_disk(card_vault, path)
    assert meta["google_event_id"] == "ev-new"
    assert meta["type"] == "card" and meta["category"] == "activity"
    assert meta["tags"] == ["habit", "health"]
    assert output["data"]["calendar_sync"]["event_id"] == "ev-new"


def test_create_habit_card_through_the_tool_syncs_it(card_vault, fake_calendar):
    agent = _agent(card_vault, fake_calendar)

    result = _run_tool(agent, "create_habit", name="Stretch", category="health")

    assert result["ok"] is True
    fake_calendar.sync_habit.assert_awaited_once()
    assert _on_disk(card_vault, "20-cards/activities/Stretch.md")["google_event_id"] == "ev-new"


def test_delete_task_cancels_its_event(card_vault, fake_calendar):
    agent = _agent(card_vault, fake_calendar)
    card_vault.task_book.create("Pay rent", due=_TODAY, today=_TODAY)
    card_vault.update_google_event_id("20-cards/activities/Pay rent.md", "ev-rent")
    card_vault.task_book.create("Call the bank", today=_TODAY)

    result = _run_tool(agent, "delete_task", task_name="Pay rent")

    assert result["ok"] is True
    assert result["data"]["cancel_event_id"] == "ev-rent"
    fake_calendar.cancel_event.assert_awaited_once_with("ev-rent")
    sync = result["data"]["calendar_sync"]
    assert sync["ok"] is True and sync["attempted"] is True and sync["event_id"] == "ev-rent"

    fake_calendar.cancel_event.reset_mock()
    plain = _run_tool(agent, "delete_task", task_name="Call the bank")
    assert "cancel_event_id" not in plain["data"]
    fake_calendar.cancel_event.assert_not_awaited()
    assert plain["data"]["calendar_sync"]["reason"] == "not_applicable"


def test_archive_task_cancels_its_event(card_vault, fake_calendar):
    agent = _agent(card_vault, fake_calendar)
    card_vault.task_book.create("Pay rent", due=_TODAY, today=_TODAY)
    card_vault.update_google_event_id("20-cards/activities/Pay rent.md", "ev-rent")
    card_vault.task_book.create("Call the bank", today=_TODAY)

    result = _run_tool(agent, "archive_task", task_name="Pay rent")

    assert result["ok"] is True
    assert result["data"]["cancel_event_id"] == "ev-rent"
    fake_calendar.cancel_event.assert_awaited_once_with("ev-rent")
    assert result["data"]["calendar_sync"]["ok"] is True

    fake_calendar.cancel_event.reset_mock()
    plain = _run_tool(agent, "archive_task", task_name="Call the bank")
    fake_calendar.cancel_event.assert_not_awaited()
    assert plain["data"]["calendar_sync"]["reason"] == "not_applicable"


def test_archive_task_without_a_task_book_cancels_its_event(vault_service, fake_calendar):
    from src.services.agent_service import AgentService
    agent = AgentService(claude=MagicMock(), vault=vault_service, memory=MagicMock(),
                         calendar=fake_calendar, events=MagicMock())
    vault_service.update_file("40-tasks/active/buy-groceries.md", {"google_event_id": "ev-groceries"})

    result = _run_tool(agent, "archive_task", task_name="Buy groceries")

    assert result["ok"] is True and result["data"]["cancel_event_id"] == "ev-groceries"
    fake_calendar.cancel_event.assert_awaited_once_with("ev-groceries")


def test_delete_habit_cancels_its_event(card_vault, fake_calendar):
    agent = _agent(card_vault, fake_calendar)
    _habit_card(card_vault, "Stretch", google_event_id="ev-stretch")
    _habit_card(card_vault, "Juggle")

    result = _run_tool(agent, "delete_habit", habit_name="Stretch")

    assert result["ok"] is True
    assert result["data"]["cancel_event_id"] == "ev-stretch"
    fake_calendar.cancel_event.assert_awaited_once_with("ev-stretch")
    assert result["data"]["calendar_sync"]["event_id"] == "ev-stretch"

    fake_calendar.cancel_event.reset_mock()
    plain = _run_tool(agent, "delete_habit", habit_name="Juggle")
    fake_calendar.cancel_event.assert_not_awaited()
    assert plain["data"]["calendar_sync"]["reason"] == "not_applicable"


def test_a_failed_cancel_is_an_attempted_failure(fake_calendar):
    fake_calendar.cancel_event = AsyncMock(return_value=False)
    output = {"ok": True, "data": {"deleted": "X", "cancel_event_id": "ev-x"}, "_items": ["x.md"]}

    sync_to_calendar({}, output, _ctx(fake_calendar, MagicMock(), "delete_task"))

    assert output["data"]["calendar_sync"] == {
        "ok": False, "attempted": True, "event_id": "ev-x", "reason": "cancel_failed",
    }


def test_archive_goal_cancels_nothing(fake_calendar):
    output = {"ok": True, "data": {"archived": "G"}, "_items": ["30-goals/g.md"]}
    sync_to_calendar({}, output, _ctx(fake_calendar, MagicMock(), "archive_goal"))
    fake_calendar.cancel_event.assert_not_awaited()
    assert output["data"]["calendar_sync"]["reason"] == "not_applicable"


# -- fix round 1: a reopened task gets its event back; a raising cancel --------


def test_reopening_a_dropped_task_uncancels_its_event_before_the_sync(card_vault, fake_calendar):
    order = []
    fake_calendar.uncancel_event = AsyncMock(side_effect=lambda i: order.append(("uncancel", i)) or True)
    fake_calendar.sync_task = AsyncMock(side_effect=lambda t: order.append(("sync", None)) or "ev-rent")
    agent = _agent(card_vault, fake_calendar)
    card_vault.task_book.create("Pay rent", due=_TODAY, today=_TODAY)
    card_vault.update_google_event_id("20-cards/activities/Pay rent.md", "ev-rent")
    assert _run_tool(agent, "archive_task", task_name="Pay rent")["ok"] is True

    result = _run_tool(agent, "update_task", name="Pay rent", status="active")

    assert result["ok"] is True
    assert result["data"]["reopened_event_id"] == "ev-rent"
    assert order == [("uncancel", "ev-rent"), ("sync", None)]
    sync = result["data"]["calendar_sync"]
    assert sync["ok"] is True and sync["event_id"] == "ev-rent"
    assert sync["reopened"] == {"ok": True, "event_id": "ev-rent"}


def test_reopening_a_done_task_uncancels_too(card_vault, fake_calendar):
    fake_calendar.sync_task = AsyncMock(return_value="ev-bike")
    agent = _agent(card_vault, fake_calendar)
    card_vault.task_book.create("Fix bike", due=_TODAY, today=_TODAY)
    card_vault.update_google_event_id("20-cards/activities/Fix bike.md", "ev-bike")
    card_vault.task_book.complete("Fix bike", today=_TODAY)

    result = _run_tool(agent, "update_task", name="Fix bike", status="active")

    assert result["data"]["reopened_event_id"] == "ev-bike"
    fake_calendar.uncancel_event.assert_awaited_once_with("ev-bike")


def test_reopening_a_task_with_no_event_uncancels_nothing(card_vault, fake_calendar):
    agent = _agent(card_vault, fake_calendar)
    card_vault.task_book.create("Call the bank", today=_TODAY)
    _run_tool(agent, "archive_task", task_name="Call the bank")

    result = _run_tool(agent, "update_task", name="Call the bank", status="active")

    assert result["ok"] is True
    assert "reopened_event_id" not in result["data"]
    fake_calendar.uncancel_event.assert_not_awaited()
    assert "reopened" not in result["data"]["calendar_sync"]


def test_an_update_that_reopens_nothing_uncancels_nothing(card_vault, fake_calendar):
    fake_calendar.sync_task = AsyncMock(return_value="ev-rent")
    agent = _agent(card_vault, fake_calendar)
    card_vault.task_book.create("Pay rent", due=_TODAY, today=_TODAY)
    card_vault.update_google_event_id("20-cards/activities/Pay rent.md", "ev-rent")

    result = _run_tool(agent, "update_task", name="Pay rent", priority=5)

    assert "reopened_event_id" not in result["data"]
    fake_calendar.uncancel_event.assert_not_awaited()


def test_a_raising_uncancel_is_reported_and_the_sync_still_runs(fake_calendar):
    fake_calendar.uncancel_event = AsyncMock(side_effect=OSError("timed out"))
    fake_calendar.sync_task = AsyncMock(return_value="ev-x")
    vault = MagicMock()
    vault.read_file.return_value = {
        "metadata": {"type": "task", "name": "X", "due_date": "2026-12-30", "google_event_id": "ev-x"},
        "content": "",
    }
    output = {"ok": True, "data": {"reopened_event_id": "ev-x"}, "_items": ["40-tasks/active/x.md"]}

    sync_to_calendar({}, output, _ctx(fake_calendar, vault, "update_task"))

    fake_calendar.sync_task.assert_awaited_once()
    assert output["data"]["calendar_sync"]["reopened"] == {"ok": False, "event_id": "ev-x"}


def test_a_raising_cancel_is_a_cancel_failure_with_the_event_id(fake_calendar):
    fake_calendar.cancel_event = AsyncMock(side_effect=OSError("timed out"))
    output = {"ok": True, "data": {"deleted": "X", "cancel_event_id": "ev-x"}, "_items": ["x.md"]}

    sync_to_calendar({}, output, _ctx(fake_calendar, MagicMock(), "delete_task"))

    assert output["data"]["calendar_sync"] == {
        "ok": False, "attempted": True, "event_id": "ev-x", "reason": "cancel_failed",
    }


def test_delete_task_without_a_task_book_cancels_its_event(vault_service, fake_calendar):
    from src.services.agent_service import AgentService
    agent = AgentService(claude=MagicMock(), vault=vault_service, memory=MagicMock(),
                         calendar=fake_calendar, events=MagicMock())
    vault_service.update_file("40-tasks/active/buy-groceries.md", {"google_event_id": "ev-groceries"})

    result = _run_tool(agent, "delete_task", task_name="Buy groceries")

    assert result["ok"] is True and result["data"]["cancel_event_id"] == "ev-groceries"
    fake_calendar.cancel_event.assert_awaited_once_with("ev-groceries")


# --- the card tools: retiring or deleting a habit or task card cancels its event --------------

def test_update_card_retiring_a_habit_cancels_and_reopening_uncancels(card_vault, fake_calendar):
    agent = _agent(card_vault, fake_calendar)
    _habit_card(card_vault, google_event_id="ev-stretch")

    retired = _run_tool(agent, "update_card", name="Stretch", fields={"status": "retired"})
    assert retired["ok"] is True
    assert retired["data"]["cancel_event_id"] == "ev-stretch"
    fake_calendar.cancel_event.assert_awaited_once_with("ev-stretch")
    assert retired["data"]["calendar_sync"]["ok"] is True
    fake_calendar.sync_habit.assert_not_awaited()      # the card tools never re-sync

    back = _run_tool(agent, "update_card", name="Stretch", fields={"status": "active"})
    assert back["data"]["reopened_event_id"] == "ev-stretch"
    fake_calendar.uncancel_event.assert_awaited_once_with("ev-stretch")


def test_update_card_on_a_task_card_retiring_cancels(card_vault, fake_calendar):
    agent = _agent(card_vault, fake_calendar)
    card_vault.task_book.create("Pay rent", due=_TODAY, today=_TODAY)
    card_vault.update_google_event_id("20-cards/activities/Pay rent.md", "ev-rent")

    result = _run_tool(agent, "update_card", name="Pay rent", fields={"status": "retired"})

    assert result["ok"] is True
    fake_calendar.cancel_event.assert_awaited_once_with("ev-rent")


def test_delete_card_of_a_habit_cancels_its_event(card_vault, fake_calendar):
    agent = _agent(card_vault, fake_calendar)
    _habit_card(card_vault, google_event_id="ev-stretch")

    result = _run_tool(agent, "delete_card", name="Stretch")

    assert result["ok"] is True
    fake_calendar.cancel_event.assert_awaited_once_with("ev-stretch")
    assert not (card_vault.vault_path / "20-cards/activities/Stretch.md").exists()


def test_card_tools_leave_other_changes_and_cards_alone(card_vault, fake_calendar):
    agent = _agent(card_vault, fake_calendar)
    _habit_card(card_vault, google_event_id="ev-stretch")
    _habit_card(card_vault, name="Read")                       # a habit with no event

    tagged = _run_tool(agent, "update_card", name="Stretch", fields={"tags": ["habit", "health", "morning"]})
    no_event = _run_tool(agent, "update_card", name="Read", fields={"status": "retired"})

    assert "cancel_event_id" not in tagged["data"] and "cancel_event_id" not in no_event["data"]
    # Nothing to touch in Google: the result says nothing about the calendar at all.
    assert "calendar_sync" not in tagged["data"] and "calendar_sync" not in no_event["data"]
    fake_calendar.cancel_event.assert_not_awaited()
    fake_calendar.uncancel_event.assert_not_awaited()
    fake_calendar.sync_habit.assert_not_awaited()
