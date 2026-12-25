"""/tasks routes on task cards (memory cards step 4, task 6).

Every route here runs on a real vault with a TaskBook attached, as production does;
only Google Calendar is a mock.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import frontmatter
import pytest
from fastapi.testclient import TestClient

from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.cards.taskbook import TaskBook
from src.services.completion_log import parse_completion_log
from src.services.vault_service import VaultService

TZ = "Asia/Jerusalem"
# The store stamps `updated` with the real date, so the tests' today is the real one.
TODAY = datetime.now(ZoneInfo(TZ)).date()


@pytest.fixture
def vault(tmp_path):
    (tmp_path / "AGENTS.md").write_text("# agents")
    v = VaultService(tmp_path, TZ)
    v.write_file("00-system/motivation-tokens.md", {"total_tokens": 0, "all_time_tokens": 0}, "")
    index = CardIndex(v.vault_path)
    v.attach_task_book(TaskBook(v, index, CardStore(v, index), TZ))
    v.card_index = index
    return v


@pytest.fixture
def calendar():
    cal = MagicMock()
    cal.is_initialized = True
    cal.mark_event_complete = AsyncMock(return_value=True)
    # Google keeps an event's id when it is updated.
    cal.sync_task = AsyncMock(side_effect=lambda task: task["metadata"].get("google_event_id") or "ev-new")
    cal.cancel_event = AsyncMock(return_value=True)
    cal.uncancel_event = AsyncMock(return_value=True)
    return cal


@pytest.fixture
def client(vault, calendar):
    # Lazy: importing src.main at collection would initialise tracing for every test.
    from src.main import app

    with patch("src.api.routes.tasks.get_vault", return_value=vault), \
         patch("src.api.routes.tasks.get_cards", return_value=vault.card_index), \
         patch("src.api.routes.tasks.get_calendar", return_value=calendar):
        yield TestClient(app)


def seed(vault, name, body="", **extra):
    meta = {"type": "card", "category": "activity", "name": name, "status": "active",
            "tags": ["task"], **extra}
    vault.write_file(f"20-cards/activities/{name}.md", meta, body)


def meta_of(vault, name):
    return frontmatter.load(vault.vault_path / f"20-cards/activities/{name}.md").metadata


def body_of(vault, name):
    return frontmatter.load(vault.vault_path / f"20-cards/activities/{name}.md").content


def tokens(vault) -> int:
    return vault.read_token_ledger()["metadata"]["total_tokens"]


def names(items):
    return [i["name"] for i in items]


def decide(client, slug, action, **extra):
    return client.post(f"/tasks/{slug}/decide", json={"action": action, **extra})


# -- board --------------------------------------------------------------------


def test_board_route_sections(client, vault):
    seed(vault, "Pay rent", due=TODAY - timedelta(days=3))
    seed(vault, "Renew passport", priority=5, due=TODAY + timedelta(days=2))
    seed(vault, "Read a book", priority=2)
    seed(vault, "Water plants", due=TODAY + timedelta(days=40), repeat="monthly")
    seed(vault, "Call mom")
    seed(vault, "Old idea")
    seed(vault, "Napping", status="paused")
    assert decide(client, "Call mom", "done").status_code == 200
    assert decide(client, "Old idea", "drop").status_code == 200

    resp = client.get("/tasks/board")

    assert resp.status_code == 200
    board = resp.json()
    assert board["today"] == TODAY.isoformat()
    assert names(board["needs_decision"]) == ["Pay rent"]
    assert board["needs_decision"][0]["due"] == (TODAY - timedelta(days=3)).isoformat()
    assert board["needs_decision"][0]["kind"] == "overdue"
    assert board["needs_decision"][0]["days"] == 3
    assert names(board["coming_up"]) == ["Renew passport"]
    assert board["coming_up"][0]["slug"] == "Renew passport"
    assert names(board["by_priority"]) == ["Read a book"]
    assert names(board["repeating"]) == ["Water plants"]
    assert names(board["done_today"]) == ["Call mom"]
    assert names(board["dropped"]) == ["Old idea"]
    every = [i["name"] for key in ("coming_up", "needs_decision", "by_priority", "repeating")
             for i in board[key]]
    assert "Napping" not in every


def test_list_due_date_carries_due(client, vault):
    seed(vault, "Renew passport", due=TODAY + timedelta(days=9))

    resp = client.get("/tasks")

    assert resp.status_code == 200
    [task] = resp.json()
    assert task["name"] == "Renew passport"
    assert task["due_date"] == (TODAY + timedelta(days=9)).isoformat()


# -- decide -------------------------------------------------------------------


def test_decide_routes_each_action(client, vault, calendar):
    due = TODAY + timedelta(days=20)
    seed(vault, "Fix bike", due=due, tokens_on_completion=7, google_event_id="ev-bike")
    seed(vault, "Water plants", due=TODAY, repeat="weekly", google_event_id="ev-plants")
    seed(vault, "Sort photos")

    resp = decide(client, "Fix bike", "pause")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True and "undo" not in resp.json()
    assert meta_of(vault, "Fix bike")["status"] == "paused"

    resp = decide(client, "Fix bike", "resume")
    assert resp.status_code == 200
    assert meta_of(vault, "Fix bike")["status"] == "active"

    new = TODAY + timedelta(days=30)
    resp = decide(client, "Fix bike", "new_date", new_due=new.isoformat())
    assert resp.status_code == 200
    assert meta_of(vault, "Fix bike")["due"] == new
    calendar.sync_task.assert_awaited()     # the event follows the new deadline
    assert decide(client, "Fix bike", "new_date").status_code == 422

    calendar.sync_task.reset_mock()
    resp = decide(client, "Water plants", "skip")
    assert resp.status_code == 200
    assert meta_of(vault, "Water plants")["due"] == TODAY + timedelta(days=7)
    assert decide(client, "Sort photos", "skip").status_code == 409   # nothing to skip

    resp = decide(client, "Sort photos", "drop")
    assert resp.status_code == 200
    assert resp.json()["undo"] == {"action": "drop"}
    assert resp.json()["toast"] == "Dropped — ↶ Undo to bring it back"
    assert meta_of(vault, "Sort photos")["status"] == "retired"

    calendar.reset_mock()
    resp = decide(client, "Fix bike", "done")
    assert resp.status_code == 200
    out = resp.json()
    assert out["name"] == "Fix bike"
    assert out["toast"] == "✓ Fix bike done (+7 tokens)"
    assert out["undo"]["action"] == "done"
    assert meta_of(vault, "Fix bike")["status"] == "done"
    assert tokens(vault) == 7
    # A one-off: its event is marked complete, once, and not rewritten.
    calendar.mark_event_complete.assert_awaited_once_with("ev-bike")
    calendar.sync_task.assert_not_awaited()

    assert decide(client, "Fix bike", "done").status_code == 409      # ALREADY_DONE
    assert decide(client, "Fix bike", "explode").status_code == 422


def test_decide_done_on_repeating_moves_the_event(client, vault, calendar):
    seed(vault, "Water plants", due=TODAY, repeat="weekly", google_event_id="ev-plants")

    resp = decide(client, "Water plants", "done")

    assert resp.status_code == 200
    assert resp.json()["undo"] == {"action": "done", "prev_due": TODAY.isoformat()}
    assert meta_of(vault, "Water plants")["due"] == TODAY + timedelta(days=7)
    calendar.mark_event_complete.assert_not_awaited()
    calendar.sync_task.assert_awaited_once()
    synced = calendar.sync_task.await_args.args[0]
    assert synced["metadata"]["due_date"] == (TODAY + timedelta(days=7)).isoformat()
    # The second ✓ the same day answers ALREADY_DONE rather than skipping a cycle.
    again = decide(client, "Water plants", "done")
    assert again.status_code == 409
    assert "not up yet" in again.json()["detail"]


def test_decide_takes_a_whole_slug_only(client, vault):
    """The bot always sends a full slug (a long one as a hash it resolves itself), so a
    prefix is no match: it could only ever reach a task the row did not show."""
    seed(vault, "Write the long quarterly overview of every open supplier contract")
    seed(vault, "Buy groceries")
    seed(vault, "Buy groceries list")

    resp = decide(client, "Write the long quarterly overview of every open supplier contract", "pause")
    assert resp.status_code == 200
    assert meta_of(vault, "Write the long quarterly overview of every open supplier contract")["status"] == "paused"
    assert decide(client, "Write the long quarterly overview of every", "pause").status_code == 404

    assert decide(client, "Buy groceries", "pause").status_code == 200
    assert meta_of(vault, "Buy groceries")["status"] == "paused"
    assert meta_of(vault, "Buy groceries list")["status"] == "active"
    assert decide(client, "Buy grocerie", "pause").status_code == 404


def test_a_follow_up_row_opens_the_card_it_names(client, vault):
    """A non-task card on the board is opened by its own name, never by a task it prefixes."""
    vault.write_file("20-cards/activities/Band practice.md", {
        "type": "card", "category": "activity", "name": "Band practice", "status": "active",
        "state": {"next": "Book the room", "follow_up": TODAY},
    }, "See [[Room booking]].")
    seed(vault, "Band practice flyers", "See [[Print shop]].")

    resp = client.get("/tasks/Band practice")

    assert resp.status_code == 200
    assert resp.json()["name"] == "Band practice"
    assert resp.json()["links"] == [{"target": "Room booking", "label": "Room booking"}]
    assert client.get("/tasks/Band prac").status_code == 404
    assert client.get("/tasks/Band practice flyers").json()["name"] == "Band practice flyers"


def test_unknown_slug_404(client, vault):
    seed(vault, "Buy groceries")

    assert client.get("/tasks/nonexistent").status_code == 404
    assert client.get("/tasks/nonexistent/links/0").status_code == 404
    assert decide(client, "nonexistent", "done").status_code == 404
    assert client.post("/tasks/nonexistent/undo", json={"action": "drop"}).status_code == 404
    assert client.post("/tasks/nonexistent/restore").status_code == 404
    assert client.patch("/tasks/nonexistent", json={"completed": True}).status_code == 404


# -- undo and restore ---------------------------------------------------------


def test_undo_done_and_drop(client, vault):
    seed(vault, "Fix bike", tokens_on_completion=4)
    seed(vault, "Water plants", due=TODAY, repeat="weekly")
    seed(vault, "Sort photos")

    undo = decide(client, "Fix bike", "done").json()["undo"]
    assert tokens(vault) == 4
    resp = client.post("/tasks/Fix bike/undo", json=undo)
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "toast": "↶ Undone"}
    assert meta_of(vault, "Fix bike")["status"] == "active"
    assert "done" not in meta_of(vault, "Fix bike")
    assert tokens(vault) == 0

    undo = decide(client, "Water plants", "done").json()["undo"]
    assert len(parse_completion_log(body_of(vault, "Water plants"))) == 1
    resp = client.post("/tasks/Water plants/undo", json=undo)
    assert resp.status_code == 200
    assert meta_of(vault, "Water plants")["due"] == TODAY
    assert parse_completion_log(body_of(vault, "Water plants")) == []

    undo = decide(client, "Sort photos", "drop").json()["undo"]
    resp = client.post("/tasks/Sort photos/undo", json=undo)
    assert resp.status_code == 200
    assert meta_of(vault, "Sort photos")["status"] == "active"

    # Nothing left to undo is a conflict, not a crash.
    assert client.post("/tasks/Sort photos/undo", json={"action": "drop"}).status_code == 409
    assert client.post("/tasks/Sort photos/undo", json={"action": "pause"}).status_code == 422


def test_restore_dropped(client, vault):
    seed(vault, "Old idea")
    seed(vault, "Live idea")
    decide(client, "Old idea", "drop")

    resp = client.post("/tasks/Old idea/restore")

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "toast": "↶ Back"}
    assert meta_of(vault, "Old idea")["status"] == "active"
    assert client.post("/tasks/Live idea/restore").status_code == 409


def test_drop_cancels_and_restore_uncancels(client, vault, calendar):
    """✕ cancels the task's Google entry (restorable), and both ways back put it back."""
    seed(vault, "Renew passport", due=TODAY + timedelta(days=5), google_event_id="ev-passport")
    seed(vault, "Old idea")

    assert decide(client, "Renew passport", "drop").status_code == 200
    calendar.cancel_event.assert_awaited_once_with("ev-passport")
    calendar.uncancel_event.assert_not_awaited()

    assert client.post("/tasks/Renew passport/restore").status_code == 200
    calendar.uncancel_event.assert_awaited_once_with("ev-passport")

    calendar.reset_mock()
    undo = decide(client, "Renew passport", "drop").json()["undo"]
    calendar.cancel_event.assert_awaited_once_with("ev-passport")
    assert client.post("/tasks/Renew passport/undo", json=undo).status_code == 200
    calendar.uncancel_event.assert_awaited_once_with("ev-passport")

    # No event, nothing to cancel.
    calendar.reset_mock()
    assert decide(client, "Old idea", "drop").status_code == 200
    assert client.post("/tasks/Old idea/restore").status_code == 200
    calendar.cancel_event.assert_not_awaited()
    calendar.uncancel_event.assert_not_awaited()


def test_a_failed_cancel_never_fails_the_drop(client, vault, calendar):
    seed(vault, "Renew passport", google_event_id="ev-passport")
    calendar.cancel_event = AsyncMock(side_effect=RuntimeError("Google down"))

    resp = decide(client, "Renew passport", "drop")

    assert resp.status_code == 200
    assert meta_of(vault, "Renew passport")["status"] == "retired"


# -- detail and links ---------------------------------------------------------


def test_detail_notes_leave_out_completion_log_and_history(client, vault):
    # A repeating task with no notes of its own: its log is not notes.
    seed(vault, "Water plants", "## Completion Log\n- 2026-11-30T09:00:00\n",
         repeat="weekly", due=TODAY + timedelta(days=3))
    detail = client.get("/tasks/Water plants").json()
    assert detail["content"].strip() == ""

    # Dropped and brought back: the store's History line is not notes either,
    # and a link in it is not a Links button.
    seed(vault, "Old idea", "Sketch it on paper. See [[Sketchbook]].")
    decide(client, "Old idea", "drop")
    client.post("/tasks/Old idea/restore")
    assert "## History" in body_of(vault, "Old idea")
    detail = client.get("/tasks/Old idea").json()
    assert "History" not in detail["content"] and "dropped" not in detail["content"]
    assert "Sketch it on paper." in detail["content"]
    assert [link["target"] for link in detail["links"]] == ["Sketchbook"]


def test_detail_has_state_and_link_labels(client, vault):
    vault.write_file("60-knowledge/notes/passport-office.md", {"name": "Passport office notes"}, "Notes body")
    vault.write_file("40-tasks/archive/passport-office.md", {"name": "Wrong one"}, "")
    body = (
        "Talk to [[passport-office]] and [[photo-rules|the photo rules]].\n"
        "![[scan.jpg]] then [[some-unknown-note]] and [[passport-office]] again.\n"
    )
    due = TODAY + timedelta(days=4)
    seed(vault, "Renew passport", body, due=due, priority=4,
         state={"waiting_on": "Passport office", "follow_up": TODAY + timedelta(days=2)})

    resp = client.get("/tasks/Renew passport")

    assert resp.status_code == 200
    detail = resp.json()
    assert detail["name"] == "Renew passport"
    assert detail["slug"] == "Renew passport"
    assert detail["status"] == "active"
    assert detail["priority"] == 4
    assert detail["due_date"] == due.isoformat()
    assert isinstance(detail["updated"], str)
    assert detail["state"]["waiting_on"] == "Passport office"
    assert detail["state"]["follow_up"] == (TODAY + timedelta(days=2)).isoformat()
    assert detail["links"] == [
        {"target": "passport-office", "label": "Passport office notes"},
        {"target": "photo-rules", "label": "the photo rules"},
        {"target": "some-unknown-note", "label": "Some unknown note"},
    ]
    assert "Talk to" in detail["content"]


def test_detail_without_state_is_null(client, vault):
    seed(vault, "Buy groceries")

    detail = client.get("/tasks/Buy groceries").json()

    assert detail["state"] is None
    assert detail["links"] == []
    assert detail["due_date"] is None


def test_link_route_resolves_by_name(client, vault):
    vault.write_file("60-knowledge/notes/office.md", {"name": "Office hours"}, "# Office\n\nDetails.")
    vault.write_file("20-cards/activities/Photo rules.md",
                     {"type": "card", "category": "activity", "name": "Photo rules",
                      "status": "active", "tags": []}, "Two photos.")
    seed(vault, "Renew passport", "![[scan.jpg]] See [[Office hours]] and [[Photo rules]] and [[gone]].")

    resp = client.get("/tasks/Renew passport/links/0")
    assert resp.status_code == 200
    assert resp.json() == {"name": "Office hours", "content": "# Office\n\nDetails."}

    resp = client.get("/tasks/Renew passport/links/1")
    assert resp.status_code == 200
    assert resp.json() == {"name": "Photo rules", "content": "Two photos."}

    assert client.get("/tasks/Renew passport/links/2").status_code == 404   # the note is missing
    assert client.get("/tasks/Renew passport/links/3").status_code == 404   # no such link


# -- PATCH (complete) ---------------------------------------------------------


def test_patch_completes_through_the_book(client, vault, calendar):
    seed(vault, "Fix bike", tokens_on_completion=3, google_event_id="ev-bike")

    resp = client.patch("/tasks/Fix bike", json={"completed": True})

    assert resp.status_code == 200
    assert resp.json()["task_name"] == "Fix bike"
    assert resp.json()["tokens_earned"] == 3
    assert meta_of(vault, "Fix bike")["status"] == "done"
    calendar.mark_event_complete.assert_awaited_once_with("ev-bike")

    again = client.patch("/tasks/Fix bike", json={"completed": True})
    assert again.status_code == 409
    assert "already done" in again.json()["detail"]
    calendar.mark_event_complete.assert_awaited_once()


def test_patch_repeating_moves_the_event(client, vault, calendar):
    seed(vault, "Water plants", due=TODAY, repeat="weekly", google_event_id="ev-plants")

    resp = client.patch("/tasks/water", json={"completed": True})

    assert resp.status_code == 200
    calendar.mark_event_complete.assert_not_awaited()
    calendar.sync_task.assert_awaited_once()
    assert meta_of(vault, "Water plants")["due"] == TODAY + timedelta(days=7)
