"""TaskBook: tasks held as activity cards tagged `task` (memory cards step 4, task 2)."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import frontmatter
import pytest

from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore, CardWriteError
from src.services.cards.taskbook import TaskBook, notes_of
from src.services.completion_log import parse_completion_log
from src.services.tool_response import ErrorCode
from src.services.vault_service import VaultService

TZ = "Asia/Jerusalem"
# The store stamps `updated` with the real date, so the tests' today is the real one.
TODAY = datetime.now(ZoneInfo(TZ)).date()


@pytest.fixture
def vault(tmp_path):
    (tmp_path / "AGENTS.md").write_text("# agents")
    v = VaultService(tmp_path, TZ)
    v.write_file("00-system/motivation-tokens.md", {"total_tokens": 0, "all_time_tokens": 0}, "")
    return v


@pytest.fixture
def index(vault):
    return CardIndex(vault.vault_path)


@pytest.fixture
def book(vault, index):
    return TaskBook(vault, index, CardStore(vault, index), TZ)


def tokens(vault) -> int:
    return vault.read_token_ledger()["metadata"]["total_tokens"]


def on_disk(vault, card_path) -> frontmatter.Post:
    return frontmatter.load(vault.vault_path / card_path)


def seed(vault, rel, meta, body=""):
    vault.write_file(f"20-cards/{rel}", dict(meta), body)


def task_meta(name, **extra):
    return {"type": "card", "category": "activity", "name": name, "status": "active",
            "tags": ["task"], **extra}


def code_of(exc_info) -> ErrorCode:
    return exc_info.value.code


def section(board, key):
    return [item["name"] for item in board[key]]


# -- create -------------------------------------------------------------------


def test_create_is_an_activity_tagged_task(book, vault):
    card = book.create("Renew passport", priority=4, due=TODAY + timedelta(days=10),
                       tags=["admin"], today=TODAY)
    assert card.path == "20-cards/activities/Renew passport.md"
    assert card.category == "activity"
    assert "task" in card.tags and "admin" in card.tags
    meta = on_disk(vault, card.path).metadata
    assert meta["priority"] == 4
    assert meta["due"] == TODAY + timedelta(days=10)
    assert meta["tokens_on_completion"] == 5
    assert [c.name for c in book.tasks()] == ["Renew passport"]


def test_create_validates_repeat(book):
    with pytest.raises(CardWriteError) as e:
        book.create("Pay rent", repeat="monthly", today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID
    with pytest.raises(CardWriteError) as e:
        book.create("Pay rent", repeat="fortnightly", due=TODAY, today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID
    with pytest.raises(CardWriteError) as e:
        book.create("Pay rent", priority=9, today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID


# -- complete -----------------------------------------------------------------


def test_complete_one_off_marks_done_and_pays(book, vault):
    card = book.create("Renew passport", due=TODAY + timedelta(days=3), today=TODAY)
    out = book.complete("Renew passport", today=TODAY)
    assert out["name"] == "Renew passport" and out["path"] == card.path
    assert out["tokens_earned"] == 5
    assert out["repeating"] is False and out["next_due"] is None
    meta = on_disk(vault, card.path).metadata
    assert meta["status"] == "done" and meta["done"] == TODAY
    assert tokens(vault) == 5
    with pytest.raises(CardWriteError) as e:
        book.complete("Renew passport", today=TODAY)
    assert code_of(e) == ErrorCode.ALREADY_DONE
    assert tokens(vault) == 5


def test_complete_repeating_logs_advances_and_pays(book, vault):
    due = date(2026, 12, 15)
    card = book.create("Water plants", repeat="monthly", due=due, tokens_on_completion=3, today=due)
    out = book.complete("Water plants", today=due)
    assert out["repeating"] is True
    assert out["next_due"] == "2027-01-15" and out["prev_due"] == "2026-12-15"
    assert out["tokens_earned"] == 3
    post = on_disk(vault, card.path)
    assert post.metadata["status"] == "active"
    assert post.metadata["due"] == date(2027, 1, 15)
    assert "done" not in post.metadata
    assert [e.at.date() for e in parse_completion_log(post.content)] == [due]
    assert tokens(vault) == 3


def test_complete_repeating_late_moves_past_today(book, vault):
    card = book.create("Water plants", repeat="weekly", due=TODAY - timedelta(days=10), today=TODAY)
    out = book.complete("Water plants", today=TODAY)
    new_due = date.fromisoformat(out["next_due"])
    assert TODAY < new_due <= TODAY + timedelta(days=7)
    assert on_disk(vault, card.path).metadata["due"] == new_due


@pytest.mark.parametrize("repeat", ["monthly", "daily"])
def test_complete_repeating_twice_is_already_done(book, vault, repeat):
    card = book.create("Water plants", repeat=repeat, due=TODAY, today=TODAY)
    first = book.complete("Water plants", today=TODAY)
    with pytest.raises(CardWriteError) as e:
        book.complete("Water plants", today=TODAY)
    assert code_of(e) == ErrorCode.ALREADY_DONE
    post = on_disk(vault, card.path)
    assert post.metadata["due"].isoformat() == first["next_due"]
    assert len(parse_completion_log(post.content)) == 1
    assert tokens(vault) == 5


def test_complete_repeating_inside_heads_up_is_allowed(book, vault):
    # Due in 2 days, priority 3 (3-day heads-up): doing it early is fine.
    book.create("Water plants", repeat="weekly", due=TODAY + timedelta(days=2), today=TODAY)
    out = book.complete("Water plants", today=TODAY)
    assert out["next_due"] == (TODAY + timedelta(days=9)).isoformat()


# -- board --------------------------------------------------------------------


def test_board_overdue_only_in_needs_decision(book, vault):
    seed(vault, "activities/Tax form.md",
         task_meta("Tax form", priority=5, due=TODAY - timedelta(days=1),
                   state={"follow_up": TODAY - timedelta(days=2)}))
    seed(vault, "activities/Pay rent.md",
         task_meta("Pay rent", repeat="monthly", due=TODAY - timedelta(days=3)))
    board = book.board(today=TODAY)
    assert section(board, "needs_decision") == ["Pay rent", "Tax form"]
    assert section(board, "coming_up") == []
    assert section(board, "by_priority") == [] and section(board, "repeating") == []
    rent, tax = board["needs_decision"]
    assert (tax["reason"], tax["kind"], tax["days"]) == ("overdue", "overdue", 1)
    assert (rent["reason"], rent["kind"], rent["days"], rent["repeating"]) == ("missed", "missed", 3, True)
    assert tax["slug"] == "Tax form" and tax["due"] == (TODAY - timedelta(days=1)).isoformat()


def test_board_heads_up_and_follow_up(book, vault):
    book.create("Soon", due=TODAY + timedelta(days=3), today=TODAY)           # priority 3: 3 days
    book.create("Later", due=TODAY + timedelta(days=4), today=TODAY)
    book.create("Urgent", priority=5, due=TODAY + timedelta(days=7), today=TODAY)  # 7 days
    book.create("Custom", heads_up="10d", due=TODAY + timedelta(days=9), today=TODAY)
    book.create("Chore", repeat="weekly", due=TODAY + timedelta(days=6), today=TODAY)
    seed(vault, "people/Dani.md", {"type": "card", "category": "person", "name": "Dani",
                                    "status": "active", "state": {"follow_up": TODAY.isoformat()}})
    seed(vault, "people/Noa.md", {"type": "card", "category": "person", "name": "Noa",
                                   "status": "active",
                                   "state": {"follow_up": TODAY + timedelta(days=1)}})
    board = book.board(today=TODAY)
    assert section(board, "coming_up") == ["Dani", "Soon", "Urgent", "Custom"]
    by_name = {i["name"]: i for i in board["coming_up"]}
    assert (by_name["Soon"]["reason"], by_name["Soon"]["kind"], by_name["Soon"]["days"]) == ("due", "coming_up", 3)
    assert by_name["Dani"]["reason"] == "follow_up"
    assert section(board, "repeating") == ["Chore"]
    assert section(board, "by_priority") == ["Later"]
    assert section(board, "needs_decision") == []
    assert board["today"] == TODAY.isoformat()


def test_board_items_say_whether_they_are_tasks(book, vault):
    # A task listed for its follow-up can be done or dropped; another card cannot.
    seed(vault, "activities/Chase invoice.md",
         task_meta("Chase invoice", state={"follow_up": TODAY.isoformat()}))
    seed(vault, "people/Dani.md", {"type": "card", "category": "person", "name": "Dani",
                                    "status": "active", "state": {"follow_up": TODAY.isoformat()}})
    book.create("Plain", today=TODAY)
    board = book.board(today=TODAY)
    by_name = {i["name"]: i for i in board["coming_up"] + board["by_priority"]}
    assert by_name["Chase invoice"]["reason"] == "follow_up"
    assert by_name["Chase invoice"]["task"] is True
    assert by_name["Dani"]["reason"] == "follow_up"
    assert by_name["Dani"]["task"] is False
    assert by_name["Plain"]["task"] is True


def test_notes_leave_out_the_sections_mazkir_writes():
    body = (
        "Call the bank first.\n\n## Steps\n- [ ] forms\n\n"
        "## Completion Log\n- 2026-11-30T09:00:00\n\n"
        "## Notes\nAsk [[Robin]].\n\n## History\n- 2026-12-21: dropped\n"
    )
    notes = notes_of(body)
    assert "Completion Log" not in notes and "2026-11-30" not in notes
    assert "History" not in notes and "dropped" not in notes
    assert "Call the bank first." in notes and "## Steps" in notes and "Ask [[Robin]]." in notes
    assert notes_of("## Completion Log\n- 2026-11-30T09:00:00\n").strip() == ""
    assert notes_of("Just notes.") == "Just notes."


def test_board_idle_after_30_days(book):
    book.create("Read the manual", today=TODAY)
    assert section(book.board(today=TODAY + timedelta(days=29)), "by_priority") == ["Read the manual"]
    board = book.board(today=TODAY + timedelta(days=30))
    assert section(board, "needs_decision") == ["Read the manual"]
    item = board["needs_decision"][0]
    assert (item["reason"], item["kind"], item["days"]) == ("idle", "idle", 30)


def test_board_tolerates_hand_typed_values(book, vault):
    seed(vault, "activities/Odd.md",
         task_meta("Odd", priority="4", heads_up=7, due=(TODAY + timedelta(days=6)).isoformat()))
    board = book.board(today=TODAY)
    assert section(board, "coming_up") == ["Odd"]
    assert board["coming_up"][0]["priority"] == 4


def test_board_done_today_and_dropped(book):
    book.create("Finished", priority=4, today=TODAY)
    book.create("Abandoned", today=TODAY)
    book.create("Open", today=TODAY)
    book.complete("Finished", today=TODAY)
    book.decide("Abandoned", "drop", today=TODAY)
    board = book.board(today=TODAY)
    assert board["done_today"] == [{"name": "Finished", "slug": "Finished", "priority": 4}]
    assert board["dropped"] == [{"name": "Abandoned", "slug": "Abandoned", "priority": 3}]
    assert section(board, "by_priority") == ["Open"]
    tomorrow = book.board(today=TODAY + timedelta(days=1))
    assert tomorrow["done_today"] == [] and tomorrow["dropped"] == []


# -- decide -------------------------------------------------------------------


def test_decide_skip_advances_without_log(book, vault):
    card = book.create("Water plants", repeat="weekly", due=TODAY, today=TODAY)
    out = book.decide("Water plants", "skip", today=TODAY)
    assert out["prev_due"] == TODAY.isoformat()
    post = on_disk(vault, card.path)
    assert post.metadata["due"] == TODAY + timedelta(days=7)
    assert parse_completion_log(post.content) == []
    assert tokens(vault) == 0
    book.create("One off", today=TODAY)
    with pytest.raises(CardWriteError) as e:
        book.decide("One off", "skip", today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID


def test_decide_drop_retires(book, vault):
    card = book.create("Abandoned", today=TODAY)
    book.decide("Abandoned", "drop", today=TODAY)
    post = on_disk(vault, card.path)
    assert post.metadata["status"] == "retired"
    assert f"- {TODAY.isoformat()}: dropped" in post.content
    assert book.tasks() == []
    assert [c.name for c in book.tasks(statuses=("retired",))] == ["Abandoned"]


def test_decide_pause_resume_new_date_and_bad_actions(book, vault):
    card = book.create("Thing", today=TODAY)
    book.decide("Thing", "pause", today=TODAY)
    assert on_disk(vault, card.path).metadata["status"] == "paused"
    book.decide("Thing", "resume", today=TODAY)
    assert on_disk(vault, card.path).metadata["status"] == "active"
    book.decide("Thing", "new_date", today=TODAY, new_due="2027-02-01")
    assert on_disk(vault, card.path).metadata["due"] == date(2027, 2, 1)
    for action, kwargs in (("new_date", {}), ("new_date", {"new_due": "soon"}), ("explode", {})):
        with pytest.raises(CardWriteError) as e:
            book.decide("Thing", action, today=TODAY, **kwargs)
        assert code_of(e) == ErrorCode.SCHEMA_INVALID
    with pytest.raises(CardWriteError) as e:
        book.decide("Nothing like it", "pause", today=TODAY)
    assert code_of(e) == ErrorCode.PATH_NOT_FOUND


def test_decide_done_completes(book, vault):
    book.create("Thing", today=TODAY)
    out = book.decide("Thing", "done", today=TODAY)
    assert out["tokens_earned"] == 5 and out["action"] == "done"


# -- legacy -------------------------------------------------------------------


def test_legacy_due_date_is_read_not_written(book, vault):
    deadline = TODAY - timedelta(days=2)
    seed(vault, "activities/Old style.md",
         task_meta("Old style", tags=["task", "work"], due_date=deadline), "Some notes.")
    card = book.find("Old style")
    legacy = book.legacy(card)
    assert set(legacy) == {"path", "metadata", "content"}
    assert legacy["path"] == "20-cards/activities/Old style.md"
    assert legacy["metadata"]["due_date"] == deadline.isoformat()
    assert legacy["metadata"]["category"] == "work"
    assert legacy["metadata"]["status"] == "active"
    assert legacy["content"] == "Some notes."
    assert section(book.board(today=TODAY), "needs_decision") == ["Old style"]
    assert [t["path"] for t in book.needs_sync()] == [card.path]

    book.decide("Old style", "pause", today=TODAY)
    meta = on_disk(vault, card.path).metadata
    assert "due" not in meta and meta["due_date"] == deadline   # untouched, not rewritten
    book.decide("Old style", "new_date", today=TODAY, new_due=TODAY + timedelta(days=5))
    meta = on_disk(vault, card.path).metadata
    assert meta["due"] == TODAY + timedelta(days=5) and "due_date" not in meta


def test_legacy_category_defaults_to_personal_and_list_active_sorts(book):
    book.create("Low", priority=2, today=TODAY)
    book.create("High later", priority=5, due=TODAY + timedelta(days=20), today=TODAY)
    book.create("High sooner", priority=5, due=TODAY + timedelta(days=10), today=TODAY)
    book.create("High undated", priority=5, today=TODAY)
    listed = book.list_active()
    assert [t["metadata"]["name"] for t in listed] == ["High sooner", "High later", "High undated", "Low"]
    assert listed[-1]["metadata"]["category"] == "personal"


def test_needs_sync_skips_synced_and_undated(book, vault, index):
    book.create("Undated", today=TODAY)
    book.create("Synced", due=TODAY + timedelta(days=4), today=TODAY)
    book.create("Unsynced", due=TODAY + timedelta(days=4), today=TODAY)
    CardStore(vault, index).update("Synced", set_fields={"google_event_id": "g1"}, today=TODAY)
    assert [t["metadata"]["name"] for t in book.needs_sync()] == ["Unsynced"]


def test_find_by_alias_and_slug_prefix(book, vault):
    seed(vault, "activities/Renew passport.md", task_meta("Renew passport", aliases=["passport"]))
    seed(vault, "people/Renata.md", {"type": "card", "category": "person", "name": "Renata",
                                      "status": "active"})
    assert book.find("passport").name == "Renew passport"
    assert book.find("Renew pass").name == "Renew passport"
    assert book.find("Renata") is None   # not a task
    assert book.find("Re").name == "Renew passport"
    assert book.find("zzz") is None


def test_find_prefix_reaches_open_tasks_only(book, vault):
    """A done card never shadows an active one: a prefix looks at active and paused tasks only."""
    seed(vault, "activities/Passport photos.md",
         task_meta("Passport photos", status="done", done=TODAY - timedelta(days=2)))
    seed(vault, "activities/Renew passport.md", task_meta("Renew passport"))
    seed(vault, "activities/Repaint the door.md", task_meta("Repaint the door", status="paused"))

    assert book.find("passport") is None   # the agent's fuzzy match over active tasks goes on from here
    assert book.find("Passp") is None
    assert book.find("Passport photos").name == "Passport photos"   # an exact name reaches any status
    assert book.find("Renew").name == "Renew passport"
    assert book.find("Repaint").name == "Repaint the door"
    with pytest.raises(CardWriteError) as e:
        book.complete("passport", today=TODAY)
    assert code_of(e) == ErrorCode.PATH_NOT_FOUND
    assert on_disk(vault, "20-cards/activities/Passport photos.md")["status"] == "done"


def test_find_never_turns_a_non_task_name_into_a_task(book, vault):
    seed(vault, "activities/Band practice.md",
         {"type": "card", "category": "activity", "name": "Band practice", "status": "active"})
    seed(vault, "activities/Band practice flyers.md", task_meta("Band practice flyers"))

    assert book.find("Band practice") is None
    with pytest.raises(CardWriteError, match="not a task") as e:
        book.complete("Band practice", today=TODAY)
    assert code_of(e) == ErrorCode.PATH_NOT_FOUND
    assert "'Band practice'" in e.value.message
    assert tokens(vault) == 0
    assert on_disk(vault, "20-cards/activities/Band practice flyers.md")["status"] == "active"
    assert book.find("Band practice fl").name == "Band practice flyers"


def test_an_ambiguous_prefix_names_the_open_candidates(book, vault):
    seed(vault, "activities/Buy groceries.md", task_meta("Buy groceries"))
    seed(vault, "activities/Buy groceries list.md", task_meta("Buy groceries list"))
    seed(vault, "activities/Buy gift.md", task_meta("Buy gift", status="done", done=TODAY))

    with pytest.raises(CardWriteError) as e:
        book.update("Buy", {"priority": 4}, today=TODAY)
    assert code_of(e) == ErrorCode.AMBIGUOUS_MATCH
    assert "Buy groceries, Buy groceries list" in e.value.message
    assert "Buy gift" not in e.value.message


# -- a finished task's name ---------------------------------------------------


@pytest.mark.parametrize("status,word", [("done", "done task"), ("retired", "dropped task")])
def test_create_with_a_finished_tasks_name_says_how_to_reopen(book, vault, status, word):
    seed(vault, "activities/Buy gift.md",
         task_meta("Buy gift", status=status, done=TODAY - timedelta(days=3)))

    with pytest.raises(CardWriteError) as e:
        book.create("Buy gift", today=TODAY)

    assert code_of(e) == ErrorCode.STATE_CONFLICT
    message = e.value.message
    assert word in message and "'Buy gift'" in message
    assert "update_task" in message and "status: active" in message and "another name" in message


def test_create_with_a_taken_name_names_the_card_holding_it(book, vault):
    seed(vault, "activities/Band practice.md",
         {"type": "card", "category": "activity", "name": "Band practice", "status": "paused"})
    seed(vault, "activities/Buy groceries.md", task_meta("Buy groceries", aliases=["groceries run"]))

    with pytest.raises(CardWriteError) as e:
        book.create("Band practice", today=TODAY)
    assert code_of(e) == ErrorCode.STATE_CONFLICT
    assert "activity card 'Band practice' (paused)" in e.value.message
    assert "not a task" in e.value.message

    with pytest.raises(CardWriteError) as e:
        book.create("Groceries run", today=TODAY)
    assert code_of(e) == ErrorCode.STATE_CONFLICT
    assert "active task 'Buy groceries'" in e.value.message


def test_update_reopens_a_done_task(book, vault):
    seed(vault, "activities/Buy gift.md",
         task_meta("Buy gift", status="done", done=TODAY - timedelta(days=3)))

    result = book.update("Buy gift", {"status": "active"}, today=TODAY)

    post = on_disk(vault, "20-cards/activities/Buy gift.md")
    assert post["status"] == "active" and "done" not in post.metadata
    assert "status done → active" in result["changes"]
    assert [c.name for c in book.tasks()] == ["Buy gift"]


def test_update_reopens_a_dropped_repeating_task_only_with_a_due(book, vault):
    seed(vault, "activities/Water plants.md",
         task_meta("Water plants", status="retired", repeat="weekly"))   # hand-edited: no due

    with pytest.raises(CardWriteError, match="due") as e:
        book.update("Water plants", {"status": "active"}, today=TODAY)
    assert code_of(e) == ErrorCode.SCHEMA_INVALID
    assert on_disk(vault, "20-cards/activities/Water plants.md")["status"] == "retired"

    book.update("Water plants", {"status": "active", "due": TODAY + timedelta(days=2)}, today=TODAY)
    post = on_disk(vault, "20-cards/activities/Water plants.md")
    assert post["status"] == "active" and post["due"] == TODAY + timedelta(days=2)


# -- index --------------------------------------------------------------------


def test_done_task_in_index_for_14_days_then_not(vault, index):
    seed(vault, "activities/Recent.md",
         task_meta("Recent", status="done", done=TODAY - timedelta(days=14)))
    seed(vault, "activities/Recent text.md",
         task_meta("Recent text", status="done", done=(TODAY - timedelta(days=3)).isoformat()))
    seed(vault, "activities/Old.md", task_meta("Old", status="done", done=TODAY - timedelta(days=15)))
    seed(vault, "activities/Undated.md", task_meta("Undated", status="done"))
    assert index.names() == ["Recent", "Recent text"]
    assert any(line.startswith("Recent ·") for line in index.index_lines())


# -- undo ---------------------------------------------------------------------


def test_undo_repeating_restores_previous_due_and_log(book, vault):
    body = "## Completion Log\n- 2026-11-15T09:00:00+02:00\n"
    seed(vault, "activities/Water plants.md",
         task_meta("Water plants", repeat="monthly", due=TODAY), body)
    out = book.complete("Water plants", today=TODAY)
    assert tokens(vault) == 5
    book.undo("Water plants", "done", today=TODAY, prev_due=out["prev_due"])
    post = on_disk(vault, "20-cards/activities/Water plants.md")
    assert post.metadata["due"] == TODAY
    assert post.metadata["status"] == "active"
    assert [e.at.date() for e in parse_completion_log(post.content)] == [date(2026, 11, 15)]
    assert tokens(vault) == 0
    with pytest.raises(CardWriteError) as e:
        book.undo("Water plants", "done", today=TODAY, prev_due=out["prev_due"])
    assert code_of(e) == ErrorCode.STATE_CONFLICT


def test_undo_one_off_and_drop(book, vault):
    card = book.create("Thing", today=TODAY)
    book.complete("Thing", today=TODAY)
    book.undo("Thing", "done", today=TODAY)
    meta = on_disk(vault, card.path).metadata
    assert meta["status"] == "active" and "done" not in meta
    assert tokens(vault) == 0
    book.decide("Thing", "drop", today=TODAY)
    book.undo("Thing", "drop", today=TODAY)
    assert on_disk(vault, card.path).metadata["status"] == "active"
    with pytest.raises(CardWriteError) as e:
        book.undo("Thing", "drop", today=TODAY)
    assert code_of(e) == ErrorCode.STATE_CONFLICT
