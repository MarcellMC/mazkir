import atexit
import os
import shutil
import tempfile

# Redirect the log directory BEFORE anything imports src.
#
# src.main calls configure_logging(settings.logs_dir) at module level, and
# settings.logs_dir is read from the environment at import time -- so a
# fixture cannot do this, it has to happen here, above the first src
# import. Without it every run appends fixture noise (pytest tmp paths,
# deliberately-broken skills, simulated hook failures) into the same
# data/logs/vault-server.jsonl used to debug the live server.
_TEST_LOGS_DIR = tempfile.mkdtemp(prefix="mazkir-test-logs-")
os.environ["LOGS_DIR"] = _TEST_LOGS_DIR
atexit.register(shutil.rmtree, _TEST_LOGS_DIR, True)

# The same for the data a photo or location message reads and writes
# (places.json, the handle table): a test must never read the user's places
# or write next to their location data.
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="mazkir-test-data-")
os.environ["EVENTS_DATA_PATH"] = os.path.join(_TEST_DATA_DIR, "events")
os.environ["LOCATION_DATA_PATH"] = os.path.join(_TEST_DATA_DIR, "locations")
atexit.register(shutil.rmtree, _TEST_DATA_DIR, True)

import pytest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402
from src.services.vault_service import VaultService  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_audit_log(tmp_path, monkeypatch):
    """Make sure tests don't write to the shared data/logs/tool-calls.jsonl."""
    monkeypatch.setenv("MAZKIR_AUDIT_LOG_PATH", str(tmp_path / "audit-test.jsonl"))


@pytest.fixture(autouse=True)
def _detach_place_cards():
    """A test that starts the app (its lifespan attaches the card index to the
    places module) must not leave place names coming from its vault for the next."""
    yield
    import sys
    mod = sys.modules.get("src.services.cards.place_cards")
    if mod is not None:
        mod.detach()


@pytest.fixture
def habit_hook_mode(monkeypatch):
    """Set FAST_LANE_MODE on the settings object the habit hook actually reads.

    test_config.py drops src.config from sys.modules, so a module first
    imported after it binds a fresh `settings`; patching a test module's own
    import would then miss the hook.
    """
    def set_mode(mode: str) -> None:
        from src.services.hooks import habit_hook
        monkeypatch.setattr(habit_hook.settings, "fast_lane_mode", mode)
    return set_mode


# --- Template contents (copied from memory/00-system/templates/) ---

# NOTE: HABIT_TEMPLATE below temporarily differs from memory/00-system/templates/_habit_.md
# because the vault template is migrated separately (vault is a nested git repo with
# user data, not part of this worktree). The conftest copy represents the target state.

TASK_TEMPLATE = """\
---
type: task
name: "{{title}}"
status: active
priority: 3
due_date: null
category: personal
tags: [task]
tokens_on_completion: 5
google_event_id: null
created: "{{date}}"
updated: "{{date}}"
---

# {{title}}

## Description


## Checklist
- [ ]

## Notes
"""

HABIT_TEMPLATE = """\
---
type: habit
name: "{{title}}"
frequency: daily
streak: 0
longest_streak: 0
last_completed: null
status: active
category: personal
difficulty: medium
tokens_per_completion: 5
google_event_id: null
scheduled_at: null
daily_target: 1
activity: null
scheduled_days: []
tags: [habit]
created: "{{date}}"
updated: "{{date}}"
---

# {{title}}

## Goal


## Schedule


## Completion Log


## Notes
"""

GOAL_TEMPLATE = """\
---
type: goal
name: "{{title}}"
status: not-started
priority: medium
start_date: "{{date}}"
target_date: null
progress: 0
category: personal
tags: [goal]
milestones: []
related_tasks: []
created: "{{date}}"
updated: "{{date}}"
---

# {{title}}

## Why This Matters


## Success Criteria
- [ ]

## Milestones

### 1. First Milestone
**Due:**
**Status:** Not Started

- [ ]

## Related Tasks


## Resources


## Notes
"""

DAILY_TEMPLATE = """\
---
type: daily
date: "{{date}}"
day_of_week: "{{day}}"
tokens_earned: 0
tokens_total: 0
mood: null
energy: null
completed_habits: []
tags: [daily]
created: "{{date}}"
updated: "{{date}}"
---

# {{day_full}}, {{date_formatted}}

## Tokens Today: 0
**Total Bank:** 0 tokens

## Daily Habits
- [ ] Review Email
- [ ] Review Browser Tabs

## Tasks
- [ ]

## Notes
"""


def _write(path: Path, content: str):
    """Helper to create a file with parent dirs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.fixture
def vault_path(tmp_path):
    """Create a temporary vault directory with templates and sample files."""
    vault = tmp_path / "vault"
    vault.mkdir()

    # Required: AGENTS.md
    _write(vault / "AGENTS.md", "# Agents\n")

    # Templates
    templates = vault / "00-system" / "templates"
    _write(templates / "_task_.md", TASK_TEMPLATE)
    _write(templates / "_habit_.md", HABIT_TEMPLATE)
    _write(templates / "_goal_.md", GOAL_TEMPLATE)
    _write(templates / "_daily_.md", DAILY_TEMPLATE)

    # Token ledger
    _write(vault / "00-system" / "motivation-tokens.md", """\
---
type: system
total_tokens: 50
tokens_today: 10
all_time_tokens: 50
created: '2026-01-01'
updated: '2026-01-01'
---

# Motivation Tokens Ledger
""")

    # Sample active tasks (varying priorities and due dates)
    _write(vault / "40-tasks" / "active" / "buy-groceries.md", """\
---
type: task
name: Buy groceries
status: active
priority: 3
due_date: '2026-03-01'
category: personal
tokens_on_completion: 5
google_event_id: null
created: '2026-02-20'
updated: '2026-02-20'
---

# Buy groceries
""")

    _write(vault / "40-tasks" / "active" / "finish-report.md", """\
---
type: task
name: Finish report
status: active
priority: 5
due_date: '2026-02-28'
category: work
tokens_on_completion: 25
google_event_id: null
created: '2026-02-15'
updated: '2026-02-15'
---

# Finish report
""")

    _write(vault / "40-tasks" / "active" / "learn-rust.md", """\
---
type: task
name: Learn Rust basics
status: active
priority: 2
due_date: null
category: learning
tokens_on_completion: 10
google_event_id: null
created: '2026-02-10'
updated: '2026-02-10'
---

# Learn Rust basics
""")

    # Archive dir (empty)
    (vault / "40-tasks" / "archive").mkdir(parents=True)

    # Sample habits
    _write(vault / "20-habits" / "workout.md", """\
---
type: habit
name: Workout
frequency: 3x/week
streak: 5
longest_streak: 8
last_completed: '2026-02-27'
status: active
category: health
difficulty: medium
tokens_per_completion: 15
google_event_id: evt-123
tags: [habit, health]
created: '2026-02-01'
updated: '2026-02-27'
---

# Workout
""")

    _write(vault / "20-habits" / "read-book.md", """\
---
type: habit
name: Read book
frequency: daily
streak: 0
longest_streak: 3
last_completed: '2026-02-20'
status: active
category: learning
difficulty: easy
tokens_per_completion: 5
google_event_id: null
tags: [habit, learning]
created: '2026-02-01'
updated: '2026-02-20'
---

# Read book
""")

    _write(vault / "20-habits" / "old-habit.md", """\
---
type: habit
name: Old habit
frequency: daily
streak: 0
longest_streak: 0
last_completed: null
status: inactive
category: personal
difficulty: easy
tokens_per_completion: 5
google_event_id: null
tags: [habit]
created: '2026-01-01'
updated: '2026-01-01'
---

# Old habit
""")

    # Sample goals
    (vault / "30-goals" / "2026").mkdir(parents=True)
    _write(vault / "30-goals" / "2026" / "get-fit.md", """\
---
type: goal
name: Get fit
status: in-progress
priority: high
start_date: '2026-01-01'
target_date: '2026-06-01'
progress: 30
category: health
tags: [goal, health]
milestones: []
related_tasks: []
created: '2026-01-01'
updated: '2026-02-20'
---

# Get fit
""")

    _write(vault / "30-goals" / "2026" / "learn-python.md", """\
---
type: goal
name: Learn Python
status: not-started
priority: medium
start_date: '2026-02-01'
target_date: '2026-12-31'
progress: 0
category: learning
tags: [goal, learning]
milestones: []
related_tasks: []
created: '2026-02-01'
updated: '2026-02-01'
---

# Learn Python
""")

    _write(vault / "30-goals" / "2026" / "done-goal.md", """\
---
type: goal
name: Done goal
status: completed
priority: low
progress: 100
category: personal
tags: [goal]
milestones: []
related_tasks: []
created: '2026-01-01'
updated: '2026-02-15'
---

# Done goal
""")

    # Daily notes dir
    (vault / "10-daily").mkdir(parents=True)

    return vault


@pytest.fixture
def vault_service(vault_path):
    """Create a VaultService instance pointing at the temp vault."""
    return VaultService(vault_path)


@pytest.fixture
def mock_services(tmp_path):
    """Create mock service dependencies as a dict.

    Shared across test files (e.g. test_typed_mutators.py). The local
    tuple-returning fixture in test_agent_service.py takes precedence there.
    """
    import pytz
    from src.services.memory_service import ConversationContext

    claude = MagicMock()
    vault = MagicMock()
    memory = MagicMock()
    calendar = MagicMock()
    events = MagicMock()

    vault.vault_path = tmp_path / "vault"
    vault.vault_path.mkdir()
    vault.tz = pytz.timezone("Asia/Jerusalem")

    memory.assemble_context.return_value = ConversationContext(
        messages=[],
        summary="",
        vault_snapshot="No data.",
        knowledge="",
    )
    memory.save_turn = MagicMock()
    memory.summarize_and_decay = MagicMock()

    return {
        "claude": claude,
        "vault": vault,
        "memory": memory,
        "calendar": calendar,
        "events": events,
    }
