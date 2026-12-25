# Memory cards, step 2: habits — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Habits become activity cards tagged `habit` in `20-cards/activities/`, every habit reader and
writer works through the card index, and `20-habits/` goes away. Folded in: deleting or dropping a task
cancels its Google event, and bringing the task back restores the event.

**Architecture:**
- **One choke point:** nearly every habit reader goes through `VaultService.list_active_habits()`, which
  returns `{path, metadata, content}` dicts. Habit completion re-reads the file and writes the raw
  frontmatter back.
- **The `HabitBook`:** as `TaskBook` did for tasks in step 4, a `HabitBook` over `CardIndex`/`CardStore`
  is attached to the vault at startup, and the vault's habit methods delegate to it. The dicts keep their
  shape, with `path` pointing at the card and `metadata` holding the card's own frontmatter.
- **The deploy is safe in any order:** until the migration has run, legacy `20-habits/` files still
  list.

**Tech Stack:** Python 3.13, FastAPI, pytest; the card layer (`services/cards/`).

**Spec:** `docs/specs/2026-12-16-memory-cards-design.md` — §5 (layout), §6 (activity fields incl. habit
fields), §10 step 2.

## Global Constraints

- **A habit card** is `20-cards/activities/<Title>.md`: `type: card`, `category: activity`, `tags` start
  with `habit`, the old `category` becomes a tag, and the body (with `## Completion Log`) is unchanged.
- **Every habit field the old files carry is kept:** `frequency`, `daily_target`, `streak`,
  `longest_streak`, `last_completed`, `tokens_per_completion`, `scheduled_at`, `scheduled_days`,
  `google_event_id`, `difficulty`, `duration_minutes`, `activity`, `aliases`, `created`, `updated`.
- **Each step works with an empty `memory/`.** With no habit book attached, the vault behaves exactly as
  today.
- **Names are unique across all cards.** The store already enforces this.
- **The public repo holds no personal names.** Tests use made-up habits ("Stretch", "Read").
- **A Google entry is cancelled, never deleted,** when a task is dropped or deleted (`cancel_event` is
  restorable, and `uncancel_event` puts it back).

## Review Focus

1. **The server restarts on the new code before the migration has run.** All habits still list,
   complete, sync and show in `/habits`. Pinned by Task 1's `test_legacy_habits_still_list_before_migration`.
2. **A habit completed between the migration's copy and its delete.** The original changed after the card
   was written: the migration must not delete it, and reports it. Pinned by Task 3's
   `test_original_changed_since_copy_is_kept`.
3. **A hand-edited card with a malformed habit field** (`daily_target: "two"`) still lists and completes,
   since the existing tolerance in `daily_target_of` applies. Pinned by Task 1's
   `test_malformed_daily_target_card_still_lists`.
4. **A habit card paused or retired in Obsidian** leaves `/habits`, the day's scheduled blocks and the
   fast lane's habit matching. Pinned by Task 1's `test_paused_or_retired_habit_card_is_not_active`.
5. **`complete_habit` on a card** marks its Google event complete. The calendar hook used to recognise a
   habit only by `type: habit`. Pinned by Task 2's `test_complete_habit_card_marks_event_complete`.

---

### Task 1: The habit book

**Files:**
- Create: `apps/vault-server/src/services/cards/habitbook.py`
- Modify: `apps/vault-server/src/services/cards/model.py` (`HABIT_FIELDS` gains `difficulty`,
  `scheduled_days`, `duration_minutes`, `activity`)
- Modify: `apps/vault-server/src/services/vault_service.py` (`attach_habit_book`; delegation)
- Modify: `apps/vault-server/src/main.py` (attach after the task book)
- Test: `apps/vault-server/tests/test_habitbook.py`

**Interfaces:**
- Produces, in `HabitBook(vault, index: CardIndex, store: CardStore)`:
  - `is_habit(card) -> bool`: an activity card whose tags include `habit`.
  - `list_active() -> list[dict]`:
    - active habit cards as `{"path", "metadata", "content"}`, where `metadata` is the card's raw
      frontmatter;
    - **plus** every legacy `20-habits/*.md` file with `status: active` whose `name` has no habit card
      (case-folded), so the list is right before and during the migration.
  - `create(name, *, frequency, category, difficulty, tokens_per_completion, scheduled_at=None,
    duration_minutes=None, today) -> dict`:
    - writes a card through `CardStore.create("activity", name, fields, body)`;
    - `fields` holds `tags: ["habit", category]`, the habit fields, `streak: 0`, `longest_streak: 0`,
      `last_completed: None`;
    - the body comes from the habit template's body (`## Goal`, `## Schedule`, `## Completion Log`);
    - returns the same dict shape `VaultService.create_habit` returns today.
  - `set_google_event_id(path, event_id, *, today) -> None` goes through `CardStore.update`.
- Produces, in `VaultService`:
  - `attach_habit_book(book)` and `self.habit_book` (`None` by default).
  - With a book attached, `list_active_habits`, `create_habit` and `get_habits_needing_sync` delegate.
  - `read_habit(name)`/`update_habit(name, …)` resolve the name through `list_active()`, since there are
    no slug paths any more.
  - `update_google_event_id` sends a habit card to `habit_book.set_google_event_id` and a task card to
    the task book, as today.

- [ ] **Step 1: Write the failing tests:**
  - `test_habit_cards_list_with_raw_frontmatter`: `metadata["type"] == "card"`, and the tags and habit
    fields are as written.
  - `test_legacy_habits_still_list_before_migration`: a `20-habits/stretch.md` with no card is listed; once
    a card "Stretch" exists, it is listed once, from the card.
  - `test_paused_or_retired_habit_card_is_not_active`.
  - `test_malformed_daily_target_card_still_lists`, and `habit_completion.complete_habit(vault, path)` on
    it succeeds.
  - `test_create_habit_writes_a_card`: the file lands in `20-cards/activities/`, has tags
    `["habit", "health"]` and the three template sections, and nothing is written under `20-habits/`.
  - `test_complete_habit_on_a_card_keeps_it_a_card`: after `habit_completion.complete_habit`, the file
    still parses as a card, and the Completion Log and streak are updated.
  - `test_without_a_habit_book_nothing_changes`: run the existing habit tests unmodified.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full server suite.**
- [ ] **Step 5: Commit** with `feat(cards): habits live on activity cards`.

---

### Task 2: Habit readers and writers, and task events on drop

**Files:**
- Modify: `apps/vault-server/src/services/hooks/sync_to_calendar.py`
- Modify: `apps/vault-server/src/services/day_assembly.py` (the `20-habits` existence check)
- Modify: `apps/vault-server/src/api/routes/habits.py` (the create response's `category` comes from the
  first tag that is not `habit`)
- Modify: `apps/vault-server/src/services/agent_service.py` (`_tool_delete_habit`, `_tool_delete_task`,
  `_tool_archive_task`)
- Modify: `apps/vault-server/src/api/routes/tasks.py` (decide `drop`, restore, undo of a drop)
- Test: `tests/test_sync_to_calendar_hook.py` (or the existing hook tests), `tests/test_day_assembly.py`,
  `tests/test_tasks_routes_cards.py`, `tests/test_habits_route.py`

**Interfaces:**
- Consumes: Task 1's `HabitBook.is_habit` and `vault.habit_book`.
- **The hook** reads a card tagged `habit` as `item_type = "habit"`, the way `_as_task_card` reads task
  cards. `complete_habit` then marks its event complete, and `create_habit`/`update_habit` sync it.
  A replacement event id is stored through `vault.update_google_event_id`.
- **day_assembly** reports habits as available when a habit book is attached or `20-habits/` exists.
- **Cancel on delete:**
  - `delete_task`, `archive_task` and `delete_habit` read the item's `google_event_id` before they act and
    return it in their result as `data["cancel_event_id"]`.
  - For `_DELETE_TOOLS`, the hook calls `calendar.cancel_event(id)` when it is present and records
    `{ok, attempted, event_id, reason}` in `calendar_sync`, the way the other branches do. With no id it
    records `not_applicable` as today.
  - `archive_goal` is left as is.
- **Routes:**
  - `POST /tasks/{slug}/decide` with `drop` cancels the card's event.
  - `POST /tasks/{slug}/restore` uncancels it, and so does undo of a `drop`.
  - All of this is best-effort and logged on failure, like `_sync_calendar`.

- [ ] **Step 1: Write the failing tests:**
  - `test_complete_habit_card_marks_event_complete`.
  - `test_update_habit_card_syncs_and_stores_new_event_id`: the id is written on the card, and the card
    stays a card.
  - `test_day_assembly_sees_habits_with_book_and_no_folder`.
  - `test_create_habit_route_reports_old_category`.
  - `test_delete_task_cancels_its_event`, `test_archive_task_cancels_its_event` and
    `test_delete_habit_cancels_its_event`: a fake calendar records `cancel_event`, and an item with no
    event id records `not_applicable`.
  - `test_drop_cancels_and_restore_uncancels`, through the `/tasks` routes with a fake calendar.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full server suite.**
- [ ] **Step 5: Commit** with `feat(habits): calendar, day and routes read habit cards; a dropped task
  cancels its event`.

---

### Task 3: Migration script

**Files:**
- Create: `apps/vault-server/scripts/habits_to_cards.py`
- Test: `apps/vault-server/tests/test_habits_to_cards.py`

**Interfaces:**
- **CLI:** `python scripts/habits_to_cards.py [--write] [--skip NAME ...] [--vault PATH]`. The defaults
  come from settings, as in `tasks_to_cards.py`.
- **Dry run** prints one line per `20-habits/*.md`: `<file> → card|skip|clash <holder> (<category>)
  <name>  tags=<…>  kept: <field list>`.
- **`--write`:**
  1. Copies `20-habits/` to `data/backups/20-habits-<YYYYMMDD-HHMMSS-ffffff>/` before any change (the
     data path comes from settings).
  2. Writes each card: `type: card`, `category: activity`, tags `habit` first, then the old `category`,
     then the old tags without duplicates. Every other field and the body are kept byte-for-byte, and the
     card goes through `CardStore.create` (a clash is refused and reported).
  3. Reads the card back through a fresh `CardIndex` and checks that every carried field and the body are
     equal.
  4. Removes the original only if it is still byte-identical to what was read at the start. Otherwise it
     keeps the original and reports "changed since copy, kept".
  5. Removes `20-habits/` when it is empty.
- **Exit codes:** 1 when anything was kept or clashed, 0 otherwise. A re-run finds the cards and does
  nothing.

- [ ] **Step 1: Write the failing tests:**
  - `test_dry_run_writes_nothing`.
  - `test_write_moves_habits_and_removes_folder`: fields and body are byte-equal, the tags are
    `["habit", "health"]`, the folder is gone, and the backup exists.
  - `test_original_changed_since_copy_is_kept`: simulate a completion between the copy and the delete.
  - `test_clash_is_reported_and_kept`.
  - `test_rerun_is_a_no_op`.
  - `test_migrated_cards_list_complete_and_sync`: `list_active_habits()` returns the same names, streaks
    and `google_event_id`s as before the run.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them, then the full server suite.**
- [ ] **Step 5: Commit** with `feat(habits): migrate habit files to cards`.

---

### Task 4: Docs, vault patch, deploy

**Files:**
- Modify: `CLAUDE.md`:
  - the memory-cards bullet (step 2 status);
  - every statement that habits live in `20-habits/`, including the repository structure and the Habit
    schema line;
  - the cancel-on-drop rule;
  - the script under Quick Commands.
- Create (workspace, not committed): `vault-changes-step2.patch`:
  - `memory/AGENTS.md`: the Habit schema becomes an activity card tagged `habit`;
  - the skills, where any text names `20-habits/` paths or habit-file conventions.

  Check it with `git -C <vault> apply --check`, and never apply it.

- [ ] **Step 1:** Run both suites in full.
- [ ] **Step 2:** Edit `CLAUDE.md` and commit with `docs: memory cards step 2`.
- [ ] **Step 3:** Write the patch and run `apply --check` on it.
- [ ] **Step 4 (with the owner, at deploy).** No deploy-order trap: legacy habits list until migrated.
  1. Apply the vault patch.
  2. Pull, which restarts the server and the bot.
  3. Run `habits_to_cards.py` dry, then `--write` with the live server stopped (it writes completions to
     these files), then start it again; if it cannot be stopped, run it while no habit is being ticked and
     no message or tap is sent.
  4. Check that `/habits`, today's `/day` and a habit tick behave as before.
