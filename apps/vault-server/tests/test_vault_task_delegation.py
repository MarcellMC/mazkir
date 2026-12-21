"""VaultService delegates its task methods to an attached TaskBook (memory cards step 4, task 3)."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import frontmatter
import pytest

from src.services.calendar_service import CalendarService
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore, CardWriteError
from src.services.cards.taskbook import TaskBook
from src.services.hooks.sync_to_calendar import sync_to_calendar

TZ = "Asia/Jerusalem"
TODAY = datetime.now(ZoneInfo(TZ)).date()


@pytest.fixture
def vault(vault_service):
    """The conftest vault (three legacy files in 40-tasks/active/) with a book attached."""
    index = CardIndex(vault_service.vault_path)
    vault_service.attach_task_book(TaskBook(vault_service, index, CardStore(vault_service, index), TZ))
    return vault_service


def on_disk(vault, rel) -> dict:
    return dict(frontmatter.load(vault.vault_path / rel).metadata)


def tokens(vault) -> int:
    return vault.read_token_ledger()["metadata"]["total_tokens"]


def active_folder(vault) -> list[str]:
    return sorted(p.name for p in (vault.vault_path / "40-tasks" / "active").glob("*.md"))


# -- with a book attached -------------------------------------------------------


def test_attached_list_reads_cards_not_folder(vault):
    assert active_folder(vault)  # the conftest's legacy files are still there
    vault.task_book.create("Card task", due=TODAY + timedelta(days=3), today=TODAY)

    listed = vault.list_active_tasks()
    assert [t["metadata"]["name"] for t in listed] == ["Card task"]
    assert listed[0]["path"] == "20-cards/activities/Card task.md"
    assert vault.find_task_by_name("Buy groceries") is None
    assert [t["metadata"]["name"] for t in vault.get_tasks_needing_sync()] == ["Card task"]


def test_attached_create_and_complete_round_trip(vault):
    before_folder, before_tokens = active_folder(vault), tokens(vault)
    due = (TODAY + timedelta(days=10)).isoformat()

    result = vault.create_task(name="Renew passport", priority=4, due_date=due, category="admin",
                               tokens_on_completion=7, description="Bring the old one.")
    path = "20-cards/activities/Renew passport.md"
    assert result["path"] == path
    meta = result["metadata"]
    assert (meta["name"], meta["priority"], meta["category"], meta["status"]) == (
        "Renew passport", 4, "admin", "active")
    assert meta["due_date"] == due            # the old shape: an ISO string
    assert meta["tokens_on_completion"] == 7
    json.dumps({"due_date": meta["due_date"]})  # an agent tool result must serialise

    stored = on_disk(vault, path)
    assert stored["due"] == date.fromisoformat(due) and "due_date" not in stored
    assert stored["tags"] == ["task", "admin"] and stored["category"] == "activity"
    assert "Bring the old one." in frontmatter.load(vault.vault_path / path).content

    found = vault.find_task_by_name("passport")  # a part of the name still finds it
    assert found["path"] == path and found["metadata"]["due_date"] == due

    done = vault.complete_task(path)
    assert done == {"task_name": "Renew passport", "tokens_earned": 7, "archive_path": path}
    stored = on_disk(vault, path)
    assert stored["status"] == "done" and "due_date" not in stored
    assert tokens(vault) == before_tokens + 7
    assert vault.list_active_tasks() == []
    assert active_folder(vault) == before_folder
    assert not list((vault.vault_path / "40-tasks" / "archive").iterdir())


def test_attached_archive_drops_the_card(vault):
    path = vault.create_task(name="Old plan")["path"]
    assert vault.archive_task(path) == {"task_name": "Old plan", "archive_path": path}
    assert on_disk(vault, path)["status"] == "retired"
    assert vault.list_active_tasks() == []


def test_attached_create_refuses_planning_fields(vault):
    with pytest.raises(CardWriteError) as exc:
        vault.create_task(name="Dentist", scheduled_at="2026-12-30T10:00")
    assert "create_event" in str(exc.value)
    assert not (vault.vault_path / "20-cards" / "activities" / "Dentist.md").exists()


def test_attached_complete_unknown_path_is_not_found(vault):
    with pytest.raises(FileNotFoundError):
        vault.complete_task("40-tasks/active/buy-groceries.md")


def test_attached_event_id_goes_through_the_store(vault):
    path = vault.create_task(name="Pay bill", due_date=(TODAY + timedelta(days=2)).isoformat())["path"]
    vault.update_google_event_id(path, "g1")
    stored = on_disk(vault, path)
    assert stored["google_event_id"] == "g1" and "due_date" not in stored
    assert vault.get_tasks_needing_sync() == []


# -- the calendar hook ------------------------------------------------------------


def _hook(vault, calendar, tool, path) -> dict:
    output = {"ok": True, "data": {}, "_items": [path]}
    sync_to_calendar(params={}, output=output,
                     ctx={"calendar": calendar, "vault": vault, "tool": {"schema": {"name": tool}}})
    return output


def test_hook_detects_task_card(vault):
    due = (TODAY + timedelta(days=4)).isoformat()
    path = vault.create_task(name="Renew passport", due_date=due)["path"]
    calendar = MagicMock(is_initialized=True)
    calendar.sync_task.return_value = "evt1"

    output = _hook(vault, calendar, "create_task", path)

    assert output["data"]["calendar_sync"] == {"ok": True, "attempted": True, "event_id": "evt1"}
    synced = calendar.sync_task.call_args.args[0]
    assert synced["metadata"]["due_date"] == due and synced["metadata"]["name"] == "Renew passport"
    stored = on_disk(vault, path)
    assert stored["google_event_id"] == "evt1" and "due_date" not in stored


def test_hook_moves_a_repeating_task_rather_than_marking_it_done(vault):
    due = TODAY
    card = vault.task_book.create("Water plants", due=due, repeat="weekly", today=TODAY)
    vault.update_google_event_id(card.path, "evt9")
    vault.complete_task(card.path)
    calendar = MagicMock(is_initialized=True)
    calendar.sync_task.return_value = "evt9"

    output = _hook(vault, calendar, "complete_task", card.path)

    calendar.mark_event_complete.assert_not_called()
    synced = calendar.sync_task.call_args.args[0]
    assert synced["metadata"]["due_date"] == (due + timedelta(days=7)).isoformat()
    assert output["data"]["calendar_sync"]["ok"] is True


def test_hook_stores_a_replacement_event_id(vault):
    """sync_task recreates an event whose update failed; the card must hold the new id."""
    card = vault.task_book.create("Water plants", due=TODAY, repeat="weekly", today=TODAY)
    vault.update_google_event_id(card.path, "evt_gone")
    vault.complete_task(card.path)
    calendar = MagicMock(is_initialized=True)
    calendar.sync_task.return_value = "evt_new"

    output = _hook(vault, calendar, "complete_task", card.path)

    stored = on_disk(vault, card.path)
    assert stored["google_event_id"] == "evt_new" and "due_date" not in stored
    assert output["data"]["calendar_sync"] == {"ok": True, "attempted": True, "event_id": "evt_new"}


def test_hook_marks_a_one_off_task_card_done(vault):
    path = vault.create_task(name="Send form", due_date=TODAY.isoformat())["path"]
    vault.update_google_event_id(path, "evt2")
    vault.complete_task(path)
    calendar = MagicMock(is_initialized=True)
    calendar.mark_event_complete.return_value = True

    _hook(vault, calendar, "complete_task", path)

    calendar.mark_event_complete.assert_called_once_with("evt2")


# -- the calendar reads the deadline through the alias ----------------------------


def test_task_event_reads_due_through_the_alias():
    cal = CalendarService.__new__(CalendarService)
    cal.timezone = TZ
    cal.tz = __import__("pytz").timezone(TZ)
    cal.default_event_duration = 30
    for metadata in ({"name": "A", "due_date": date(2027, 1, 5)}, {"name": "A", "due": date(2027, 1, 5)}):
        event = cal._build_task_event({"metadata": metadata})
        assert event["start"] == {"date": "2027-01-05", "timeZone": TZ}


# -- without a book, and at startup -----------------------------------------------


def test_unattached_behaviour_unchanged(vault_service, vault_path):
    assert vault_service.task_book is None
    names = [t["metadata"]["name"] for t in vault_service.list_active_tasks()]
    assert names[0] == "Finish report" and "Buy groceries" in names
    result = vault_service.complete_task("40-tasks/active/buy-groceries.md")
    assert result["archive_path"] == "40-tasks/archive/buy-groceries.md"
    assert not (vault_path / "40-tasks" / "active" / "buy-groceries.md").exists()


def _startup_warnings(vault_path, monkeypatch) -> list[str]:
    from src.services.cards import taskbook

    logger = MagicMock()
    monkeypatch.setattr(taskbook, "logger", logger)
    taskbook.warn_legacy_task_files(vault_path)
    return [c.args[0] % c.args[1:] for c in logger.warning.call_args_list]


def test_startup_warns_about_task_files_left_in_the_folder(vault_path, monkeypatch):
    assert _startup_warnings(vault_path, monkeypatch) == [
        "3 task files still in 40-tasks/active; run scripts/tasks_to_cards.py"
    ]


def test_startup_is_quiet_with_no_task_files(tmp_path, monkeypatch):
    assert _startup_warnings(tmp_path, monkeypatch) == []
