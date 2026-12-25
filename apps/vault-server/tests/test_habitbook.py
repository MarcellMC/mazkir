"""HabitBook: habits held as activity cards tagged `habit` (memory cards step 2, task 1)."""
from __future__ import annotations

import datetime as dt
from datetime import datetime
from zoneinfo import ZoneInfo

import frontmatter
import pytest

from src.services import habit_completion
from src.services.cards.habitbook import HabitBook
from src.services.cards.index import CardIndex
from src.services.cards.model import parse_card
from src.services.cards.store import CardStore
from src.services.cards.taskbook import TaskBook
from src.services.completion_log import parse_completion_log
from src.services.vault_service import VaultService

TZ = "Asia/Jerusalem"
TODAY = datetime.now(ZoneInfo(TZ)).date()


@pytest.fixture
def vault(vault_path):
    # conftest's vault: templates, a token ledger and legacy habits Workout, Read book, Old habit.
    return VaultService(vault_path, TZ)


@pytest.fixture
def index(vault):
    return CardIndex(vault.vault_path)


@pytest.fixture
def store(vault, index):
    return CardStore(vault, index)


@pytest.fixture
def book(vault, index, store):
    b = HabitBook(vault, index, store)
    vault.attach_habit_book(b)
    return b


def habit_card(name, *, status="active", tags=("habit", "health"), **extra):
    meta = {"type": "card", "category": "activity", "name": name, "status": status,
            "tags": list(tags), "frequency": "daily", "streak": 3, "longest_streak": 7,
            "last_completed": "2026-12-20", "tokens_per_completion": 5, **extra}
    return meta


def seed_card(vault, meta, body="# x\n\n## Completion Log\n"):
    path = f"20-cards/activities/{meta['name']}.md"
    vault.write_file(path, dict(meta), body)
    return path


def seed_legacy(vault, slug, name, *, status="active", **extra):
    path = f"20-habits/{slug}.md"
    vault.write_file(path, {"type": "habit", "name": name, "status": status,
                            "frequency": "daily", "streak": 1, **extra}, "# x\n\n## Completion Log\n")
    return path


def names(habits):
    return sorted(h["metadata"]["name"] for h in habits)


def parses_as_card(vault, path):
    post = frontmatter.load(vault.vault_path / path)
    return parse_card(path, dict(post.metadata), post.content)


# -- list_active --------------------------------------------------------------


def test_habit_cards_list_with_raw_frontmatter(vault, book):
    path = seed_card(vault, habit_card("Stretch", daily_target=2, scheduled_at="07:00",
                                       scheduled_days=["mon", "thu"], aliases=["stretching"],
                                       google_event_id="evt-1"))
    # An activity card without the habit tag is not a habit.
    seed_card(vault, habit_card("Pottery", tags=("hobby",)))

    habits = {h["metadata"]["name"]: h for h in book.list_active()}
    stretch = habits["Stretch"]
    assert "Pottery" not in habits
    assert stretch["path"] == path
    meta = stretch["metadata"]
    assert meta["type"] == "card"
    assert meta["category"] == "activity"
    assert meta["tags"] == ["habit", "health"]
    assert meta["daily_target"] == 2
    assert meta["scheduled_at"] == "07:00"
    assert meta["scheduled_days"] == ["mon", "thu"]
    assert meta["aliases"] == ["stretching"]
    assert meta["google_event_id"] == "evt-1"
    assert meta["streak"] == 3
    assert "## Completion Log" in stretch["content"]
    # The vault hands out the same list.
    assert "Stretch" in names(vault.list_active_habits())


def test_legacy_habits_still_list_before_migration(vault, book):
    seed_legacy(vault, "stretch", "Stretch")
    listed = vault.list_active_habits()
    # Before migration: every active legacy file lists (Old habit is inactive).
    assert names(listed) == ["Read book", "Stretch", "Workout"]
    assert {h["path"] for h in listed if h["metadata"]["name"] == "Stretch"} == {"20-habits/stretch.md"}

    card_path = seed_card(vault, habit_card("stretch"))  # case-folded match
    listed = vault.list_active_habits()
    stretches = [h for h in listed if h["metadata"]["name"].casefold() == "stretch"]
    assert len(stretches) == 1
    assert stretches[0]["path"] == card_path
    assert stretches[0]["metadata"]["type"] == "card"
    assert names(listed) == ["Read book", "Workout", "stretch"]


def test_paused_or_retired_habit_card_is_not_active(vault, book):
    seed_legacy(vault, "stretch", "Stretch")
    seed_legacy(vault, "read", "Read")
    seed_card(vault, habit_card("Stretch", status="paused"))
    seed_card(vault, habit_card("Read", status="retired"))
    seed_card(vault, habit_card("Walk"))

    listed = names(vault.list_active_habits())
    assert "Walk" in listed
    # Neither the card nor its legacy original comes back.
    assert "Stretch" not in listed and "Read" not in listed


def test_malformed_daily_target_card_still_lists(vault, book):
    path = seed_card(vault, habit_card("Stretch", daily_target="two", streak=0, longest_streak=0,
                                       last_completed=None))
    listed = {h["metadata"]["name"]: h for h in vault.list_active_habits()}
    assert listed["Stretch"]["metadata"]["daily_target"] == "two"

    now = dt.datetime(2026, 12, 25, 9, 0, tzinfo=ZoneInfo(TZ))
    result = habit_completion.complete_habit(vault, path, now=now)
    assert result["already_completed"] is False
    assert result["daily_target"] == 1
    assert result["new_streak"] == 1


# -- create -------------------------------------------------------------------


def test_create_habit_writes_a_card(vault, book):
    result = vault.create_habit("Stretch", category="health", difficulty="easy",
                                tokens_per_completion=7, scheduled_at="07:30", duration_minutes=10)

    assert result["path"] == "20-cards/activities/Stretch.md"
    assert not (vault.vault_path / "20-habits" / "stretch.md").exists()
    card = parses_as_card(vault, result["path"])
    assert card.category == "activity"
    assert list(card.tags) == ["habit", "health"]
    meta = card.meta
    assert meta["type"] == "card"
    assert meta["frequency"] == "daily"
    assert meta["difficulty"] == "easy"
    assert meta["tokens_per_completion"] == 7
    assert meta["scheduled_at"] == "07:30"
    assert meta["duration_minutes"] == 10
    assert meta["streak"] == 0 and meta["longest_streak"] == 0
    assert meta["last_completed"] is None
    for heading in ("## Goal", "## Schedule", "## Completion Log"):
        assert heading in card.body
    assert "{{" not in card.body
    # Same shape create_habit always returned.
    assert set(result) == {"path", "metadata", "content"}
    assert result["metadata"]["name"] == "Stretch"
    assert result["content"] == card.body
    assert "Stretch" in names(vault.list_active_habits())


def test_create_habit_without_optional_schedule_omits_it(vault, book):
    result = vault.create_habit("Read")
    meta = result["metadata"]
    assert "scheduled_at" not in meta and "duration_minutes" not in meta
    assert meta["tags"] == ["habit", "personal"]


# -- completion ---------------------------------------------------------------


def test_complete_habit_on_a_card_keeps_it_a_card(vault, book):
    path = seed_card(vault, habit_card("Stretch", streak=3, longest_streak=3,
                                       last_completed="2026-12-24"),
                     body="# Stretch\n\n## Goal\n\n## Completion Log\n- 2026-12-24T08:00:00+02:00\n")
    now = dt.datetime(2026, 12, 25, 8, 30, tzinfo=ZoneInfo(TZ))

    result = habit_completion.complete_habit(vault, path, now=now)

    assert result["new_streak"] == 4
    card = parses_as_card(vault, path)
    assert card.meta["type"] == "card"
    assert list(card.tags) == ["habit", "health"]
    assert card.meta["streak"] == 4
    assert card.meta["longest_streak"] == 4
    assert card.meta["last_completed"] == "2026-12-25"
    entries = parse_completion_log(card.body)
    assert [e.at.date().isoformat() for e in entries] == ["2026-12-24", "2026-12-25"]
    assert "Stretch" in names(vault.list_active_habits())


# -- vault delegation ---------------------------------------------------------


def test_read_and_update_habit_resolve_names_through_the_book(vault, book):
    path = seed_card(vault, habit_card("Morning stretch", aliases=["stretching"]))

    assert vault.read_habit("Morning stretch")["path"] == path
    assert vault.read_habit("morning-stretch")["path"] == path  # the old slug form
    assert vault.read_habit("stretching")["path"] == path
    assert vault.read_habit("workout")["path"] == "20-habits/workout.md"  # legacy still reachable

    updated = vault.update_habit("Morning stretch", {"streak": 9})
    assert updated["metadata"]["streak"] == 9
    assert parses_as_card(vault, path).meta["streak"] == 9

    with pytest.raises(FileNotFoundError):
        vault.read_habit("Juggling")


def test_habits_needing_sync_come_from_the_book(vault, book):
    seed_card(vault, habit_card("Stretch"))
    seed_card(vault, habit_card("Walk", google_event_id="evt-9"))
    needing = names(vault.get_habits_needing_sync())
    assert "Stretch" in needing
    assert "Walk" not in needing
    assert "Read book" in needing  # legacy, null google_event_id
    assert "Workout" not in needing  # legacy, has an event id


def test_google_event_id_goes_to_the_book_that_owns_the_card(vault, index, store, book):
    vault.attach_task_book(TaskBook(vault, index, store, TZ))
    habit_path = seed_card(vault, habit_card("Stretch"))
    task_path = seed_card(vault, {"type": "card", "category": "activity", "name": "Renew passport",
                                  "status": "active", "tags": ["task"], "priority": 3})

    vault.update_google_event_id(habit_path, "evt-h")
    vault.update_google_event_id(task_path, "evt-t")
    vault.update_google_event_id("20-habits/read-book.md", "evt-l")

    habit = parses_as_card(vault, habit_path)
    assert habit.meta["google_event_id"] == "evt-h"
    assert list(habit.tags) == ["habit", "health"]
    assert parses_as_card(vault, task_path).meta["google_event_id"] == "evt-t"
    assert vault.read_file("20-habits/read-book.md")["metadata"]["google_event_id"] == "evt-l"


def test_without_a_habit_book_nothing_changes(vault):
    assert vault.habit_book is None
    seed_card(vault, habit_card("Stretch"))  # a habit card is not read without the book
    assert names(vault.list_active_habits()) == ["Read book", "Workout"]
    result = vault.create_habit("Meditate")
    assert result["path"] == "20-habits/meditate.md"
    assert result["metadata"]["type"] == "habit"


# -- review carry-ins (task 2) -------------------------------------------------


def test_create_refuses_the_name_of_an_unmigrated_legacy_habit(vault, book):
    from src.services.cards.store import CardWriteError
    from src.services.tool_response import ErrorCode

    with pytest.raises(CardWriteError) as caught:
        book.create("workout", frequency="daily", category="health", difficulty="easy",
                    tokens_per_completion=5, today=TODAY)

    assert caught.value.code == ErrorCode.STATE_CONFLICT
    assert "Workout" in caught.value.message and "20-habits/workout.md" in caught.value.message
    assert not (vault.vault_path / "20-cards/activities/workout.md").exists()
    # An inactive legacy habit holds no name.
    created = book.create("Old habit", frequency="daily", category="personal", difficulty="easy",
                          tokens_per_completion=5, today=TODAY)
    assert created["path"] == "20-cards/activities/Old habit.md"


def test_create_refuses_a_legacy_habits_alias(vault, book):
    from src.services.cards.store import CardWriteError

    seed_legacy(vault, "stretching", "Stretching", aliases=["Stretch"])
    with pytest.raises(CardWriteError):
        book.create("Stretch", frequency="daily", category="health", difficulty="easy",
                    tokens_per_completion=5, today=TODAY)


def test_a_bare_string_alias_on_a_legacy_habit_is_one_alias(vault, book):
    seed_legacy(vault, "stretching", "Stretching", aliases="Limber")

    assert book.find("Limber")["metadata"]["name"] == "Stretching"
    assert book.find("L") is None          # not one alias per letter


def test_create_habit_tool_returns_the_card_error(vault, index, store, book):
    from unittest.mock import MagicMock

    from src.services.agent_service import AgentService

    agent = AgentService(claude=MagicMock(), vault=vault, memory=MagicMock(), events=MagicMock(),
                         cards=index, card_store=store)

    result = agent._tool_create_habit({"name": "Workout"})

    assert result["ok"] is False
    assert result["error"]["code"] == "STATE_CONFLICT"
    assert "Workout" in result["error"]["message"]


def test_every_habit_reader_takes_a_bare_string_alias_as_one(vault, book):
    from src.services.fast_lane.context import habits_of
    from src.services.fast_lane.habits import match_habit
    from src.services.location.names import known_names, name_key as trip_key

    seed_legacy(vault, "stretching", "Stretching", aliases="Limber")
    habits = vault.list_active_habits()

    assert match_habit("Limber", (), habits).kind == "alias"
    assert match_habit("L", (), habits) is None
    view = next(h for h in habits_of(vault) if h.name == "Stretching")
    assert view.aliases == ("Limber",)
    known = known_names([], habits)
    assert known[trip_key("Limber")] == "Stretching"
    assert trip_key("L") not in known
