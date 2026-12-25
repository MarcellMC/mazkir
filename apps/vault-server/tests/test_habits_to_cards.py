"""Migration of 20-habits/ files into habit cards (memory cards, step 2, task 3)."""
from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import frontmatter
import pytest

from src.config import settings
from src.services import habit_completion
from src.services.cards.habitbook import HabitBook
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.vault_service import VaultService

TZ = "Asia/Jerusalem"
BODY = (
    "# {name}\n\n## Goal\nKeep it up.\n\n## Completion Log\n"
    "- 2026-12-23T07:10:00+02:00\n- 2026-12-24T07:05:00+02:00\n\n## Notes\nwith a trailing note\n"
)


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "habits_to_cards.py"
    spec = importlib.util.spec_from_file_location("habits_to_cards", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod            # a dataclass looks its module up here
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def no_live_data(tmp_path, monkeypatch):
    """Even a forgotten --data must not reach the real data folder."""
    monkeypatch.setattr(settings, "events_data_path", tmp_path / "default-data" / "events")
    monkeypatch.setattr(settings, "vault_path", tmp_path / "default-vault")


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    return VaultService(root, TZ)


@pytest.fixture
def data(tmp_path):
    return tmp_path / "data"


def old_habit(vault, slug, name, **meta):
    """A legacy habit file, written as raw text so nothing (not even `updated`) is restamped."""
    base = {
        "type": "habit", "name": name, "status": "active", "category": "health",
        "tags": ["habit", "health"], "frequency": "daily", "daily_target": 1, "difficulty": "easy",
        "streak": 4, "longest_streak": 9, "last_completed": "2026-12-24",
        "tokens_per_completion": 5, "scheduled_at": None, "scheduled_days": [],
        "google_event_id": f"evt-{slug}", "created": "2026-07-01", "updated": "2026-12-24",
    }
    base.update(meta)
    post = frontmatter.Post(BODY.format(name=name))
    post.metadata.update(base)
    path = vault.vault_path / "20-habits" / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(frontmatter.dumps(post), encoding="utf-8")
    return path


def run(vault, data, *args):
    return _script().main(["--vault", str(vault.vault_path), "--data", str(data), *args])


def card_file(vault, name):
    return vault.vault_path / "20-cards" / "activities" / f"{name}.md"


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def backups(data) -> list[Path]:
    folder = data / "backups"
    return sorted(folder.iterdir()) if folder.exists() else []


def test_dry_run_writes_nothing(vault, data, tmp_path, capsys):
    old_habit(vault, "stretch", "Stretch", aliases=["stretching"], activity="Exercise", mood="good")
    before = files(tmp_path)

    assert run(vault, data) == 0

    out = capsys.readouterr().out
    assert "20-habits/stretch.md → card  Stretch  tags=habit,health" in out
    assert "kept: activity, aliases, created, daily_target, difficulty, frequency, google_event_id, " \
           "last_completed, longest_streak, mood, scheduled_at, scheduled_days, status, streak, " \
           "tokens_per_completion, updated" in out
    assert files(tmp_path) == before


def test_write_moves_habits_and_removes_folder(vault, data):
    src = old_habit(vault, "stretch", "Stretch", category="health", tags=["habit", "health"],
                    aliases=["stretching"], activity="Exercise", duration_minutes=10,
                    scheduled_at="07:00", scheduled_days=["mon", "thu"], daily_target=2,
                    created=dt.date(2026, 7, 1), mood="good")
    original = frontmatter.loads(src.read_text(encoding="utf-8"))
    raw = src.read_bytes()

    assert run(vault, data, "--write") == 0

    card = frontmatter.load(card_file(vault, "Stretch"))
    assert card.metadata["type"] == "card"
    assert card.metadata["category"] == "activity"
    assert card.metadata["tags"] == ["habit", "health"]
    for key, value in original.metadata.items():
        if key not in ("type", "category", "tags"):
            assert card.metadata[key] == value, key
    assert set(card.metadata) == set(original.metadata)
    assert card.metadata["updated"] == "2026-12-24"            # not restamped to today
    assert card.metadata["created"] == dt.date(2026, 7, 1)
    assert card.content == original.content
    assert not (vault.vault_path / "20-habits").exists()
    [backup] = backups(data)
    assert backup.name.startswith("20-habits-")
    assert (backup / "stretch.md").read_bytes() == raw


def test_tags_keep_old_ones_after_habit_and_category(vault, data):
    old_habit(vault, "read", "Read", category="learning", tags=["books", "habit", "learning", "evening"])

    assert run(vault, data, "--write") == 0

    assert frontmatter.load(card_file(vault, "Read")).metadata["tags"] == ["habit", "learning", "books", "evening"]


def test_original_changed_since_copy_is_kept(vault, data, capsys, monkeypatch):
    src = old_habit(vault, "stretch", "Stretch", streak=4)
    old_habit(vault, "read", "Read")
    mod = _script()
    real_write = mod.write_card

    def write_then_complete(vault_path, rel, meta, body):
        real_write(vault_path, rel, meta, body)
        if meta["name"] == "Stretch":      # a completion lands on the old file meanwhile
            text = src.read_text(encoding="utf-8").replace("streak: 4", "streak: 5")
            src.write_text(text, encoding="utf-8")

    monkeypatch.setattr(mod, "write_card", write_then_complete)
    assert mod.main(["--vault", str(vault.vault_path), "--data", str(data), "--write"]) == 1

    out = capsys.readouterr().out
    assert "20-habits/stretch.md: changed since copy, kept" in out
    assert "streak: 5" in src.read_text(encoding="utf-8")
    # The stale card is taken back, so the newer file stays the habit until a re-run moves it.
    assert not card_file(vault, "Stretch").exists()
    assert card_file(vault, "Read").exists()
    assert not (vault.vault_path / "20-habits" / "read.md").exists()
    assert (vault.vault_path / "20-habits").is_dir()

    assert run(vault, data, "--write") == 0
    assert frontmatter.load(card_file(vault, "Stretch")).metadata["streak"] == 5
    assert not (vault.vault_path / "20-habits").exists()


def test_clash_is_reported_and_kept(vault, data, capsys):
    vault.write_file("20-cards/people/Reader.md",
                     {"type": "card", "category": "person", "name": "Reader", "status": "active"}, "mine")
    src = old_habit(vault, "read", "Read", aliases=["reader"])
    old_habit(vault, "stretch", "Stretch")
    raw = src.read_bytes()

    assert run(vault, data) == 1
    assert "20-habits/read.md → clash Reader (person)  Read" in capsys.readouterr().out

    assert run(vault, data, "--write") == 1

    out = capsys.readouterr().out
    assert "20-habits/read.md → clash Reader (person)  Read" in out
    assert src.read_bytes() == raw
    assert not card_file(vault, "Read").exists()
    assert card_file(vault, "Stretch").exists()
    assert (vault.vault_path / "20-habits").is_dir()


def test_two_files_with_one_name_clash_with_each_other(vault, data, capsys):
    old_habit(vault, "read-a", "Read")
    second = old_habit(vault, "read-b", "read")

    assert run(vault, data, "--write") == 1

    assert "20-habits/read-b.md → clash Read (activity)  read" in capsys.readouterr().out
    assert second.exists() and card_file(vault, "Read").exists()


def test_unsafe_name_is_kept(vault, data, capsys):
    src = old_habit(vault, "odd", "Odd [one]")

    assert run(vault, data, "--write") == 1

    assert "20-habits/odd.md → kept" in capsys.readouterr().out
    assert src.exists()
    assert not (vault.vault_path / "20-cards").exists()
    assert backups(data) == []                  # nothing to move, so nothing was backed up


def test_skip_leaves_the_file(vault, data, capsys):
    src = old_habit(vault, "stretch", "Stretch")
    old_habit(vault, "read", "Read")

    assert run(vault, data, "--write", "--skip", "stretch") == 0

    assert "20-habits/stretch.md → skip  Stretch" in capsys.readouterr().out
    assert src.exists() and not card_file(vault, "Stretch").exists()
    assert card_file(vault, "Read").exists()


def test_existing_backup_is_never_overwritten(vault, data, monkeypatch):
    old_habit(vault, "stretch", "Stretch")
    mod = _script()
    monkeypatch.setattr(mod, "_stamp", lambda: "20261225-080000-000000")
    taken = data / "backups" / "20-habits-20261225-080000-000000"
    taken.mkdir(parents=True)
    (taken / "keep.md").write_text("earlier")

    with pytest.raises(SystemExit):
        mod.main(["--vault", str(vault.vault_path), "--data", str(data), "--write"])

    assert (taken / "keep.md").read_text() == "earlier"
    assert (vault.vault_path / "20-habits" / "stretch.md").exists()
    assert not card_file(vault, "Stretch").exists()


def test_rerun_is_a_no_op(vault, data, capsys):
    old_habit(vault, "stretch", "Stretch")
    old_habit(vault, "read", "Read")
    assert run(vault, data, "--write") == 0
    capsys.readouterr()
    before = files(vault.vault_path)

    assert run(vault, data, "--write") == 0

    assert "nothing to do" in capsys.readouterr().out
    assert files(vault.vault_path) == before
    assert len(backups(data)) == 1


def test_rerun_after_an_interrupted_run_removes_the_copied_original(vault, data, capsys, monkeypatch):
    src = old_habit(vault, "stretch", "Stretch")
    mod = _script()

    def crash(*_a, **_k):
        raise RuntimeError("power cut")

    monkeypatch.setattr(mod, "remove_original", crash)
    with pytest.raises(RuntimeError):
        mod.main(["--vault", str(vault.vault_path), "--data", str(data), "--write"])
    assert src.exists() and card_file(vault, "Stretch").exists()
    card_bytes = card_file(vault, "Stretch").read_bytes()

    assert run(vault, data) == 0
    assert "20-habits/stretch.md → has card  Stretch" in capsys.readouterr().out
    assert run(vault, data, "--write") == 0

    assert not (vault.vault_path / "20-habits").exists()
    assert card_file(vault, "Stretch").read_bytes() == card_bytes


def test_migrated_cards_list_complete_and_sync(vault, data):
    old_habit(vault, "stretch", "Stretch", streak=4, google_event_id="evt-s")
    old_habit(vault, "read", "Read", streak=11, google_event_id=None, category="learning")
    old_habit(vault, "nap", "Nap", status="paused", google_event_id="evt-n")

    def attached():
        index = CardIndex(vault.vault_path, timezone=TZ)
        vault.attach_habit_book(HabitBook(vault, index, CardStore(vault, index)))
        return vault

    def summary(habits):
        return sorted((h["metadata"]["name"], h["metadata"]["streak"], h["metadata"].get("google_event_id"))
                      for h in habits)

    before = summary(attached().list_active_habits())
    before_sync = summary(vault.get_habits_needing_sync())

    assert run(vault, data, "--write") == 0

    v = attached()
    assert summary(v.list_active_habits()) == before == [("Read", 11, None), ("Stretch", 4, "evt-s")]
    assert summary(v.get_habits_needing_sync()) == before_sync == [("Read", 11, None)]
    assert all(h["path"].startswith("20-cards/activities/") for h in v.list_active_habits())

    vault.write_file("00-system/motivation-tokens.md",
                     {"type": "system", "total_tokens": 0, "tokens_today": 0, "all_time_tokens": 0},
                     "# Motivation Tokens Ledger\n")
    path = v.read_habit("Stretch")["path"]
    now = dt.datetime(2026, 12, 25, 8, 30, tzinfo=ZoneInfo(TZ))
    assert habit_completion.complete_habit(v, path, now=now)["new_streak"] == 5
    assert frontmatter.load(card_file(vault, "Stretch")).metadata["type"] == "card"
