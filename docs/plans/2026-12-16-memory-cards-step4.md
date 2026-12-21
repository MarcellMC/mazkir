# Memory Cards, Step 4: Tasks as Cards — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A task becomes an activity card tagged `task`. It gets its lifecycle, deadline heads-up,
repeating rule and promotion from todos, and `/tasks` shows what is coming up and what needs a
decision. Nothing ever reads `40-tasks/active/` again.

**Architecture:**
- A pure rules module (`cards/task_rules.py`) and a `TaskBook` service (`cards/taskbook.py`) over
  the step-1 `CardIndex`/`CardStore`.
- `VaultService`'s six task methods delegate to the book once it is attached. Production attaches
  it, so every current caller (routes, agent tools, memory snapshot, resolver, location context,
  calendar sync) moves to cards with no call-site rewrite, and only one source is ever read.
- The agent's task tools keep their names and change their backend.
- `/tasks` gains *Coming up* and *Needs a decision* (spec §9.6, pull only).
- A migration script moves the 8 active task files after the owner triages them.

**Tech Stack:** Python 3.13, FastAPI, pytest; TypeScript + grammY, vitest. No new dependencies.

**Spec:** `docs/specs/2026-12-16-memory-cards-design.md`: §9 (tasks, incl. §9.6 surfacing), §10
step 4, §6 (schema).

## Global Constraints

- **A task is a card** with `category: activity` and `task` in `tags`, in `20-cards/activities/`.
  - Task fields: `due` (a deadline only), `priority` (1–5), `done` (date), `repeat`, `heads_up`, and
    `tokens_on_completion` (added to `TASK_FIELDS`).
  - `google_event_id` is already allowed on activities.
  - `due_soft` and `scheduled_at` are not task fields.
- **Statuses:** `active`, `paused`, `done`, `retired`.
  - `done` is a finished task.
  - `retired` is a dropped one (the old "archive").
  - A repeating task never reaches `done`.
- **A planned date is a plan block** in the ledger with `card:`, never a field on the task.
- **Tasks surface only when the owner looks** (§9.6): no scheduled messages.
- **With a `TaskBook` attached**, `VaultService` never reads or writes `40-tasks/active/`.
  `40-tasks/archive/` is left untouched.
- **Agent tool names stay** (`list_tasks`, `create_task`, `update_task`, `complete_task`,
  `archive_task`, `delete_task`, `promote_daily_task`, `daily_rollover`): the vault skills name
  them.
- **Every tool returns `{ok, data|error, _items}`**; coordinates never appear anywhere.
- **Vault edits** (skills, AGENTS.md) are prepared as a patch and applied only with the owner's
  consent at deploy.
- **Tests:** from `apps/vault-server`, `source venv/bin/activate && python -m pytest tests/<file> -q`;
  the bot runs `cd apps/telegram-bot && TELEGRAM_BOT_TOKEN=x AUTHORIZED_USER_ID=1 npx vitest run`.
  In a worktree, symlink `apps/vault-server/venv` from the main checkout. Commit after every task
  with conventional prefixes and the session's attribution line.

## Review Focus

1. **Completing a repeating task twice in one day** must not skip a cycle. The second completion
   answers `ALREADY_DONE` while the next `due` is outside the heads-up window. [Task 2]
2. **"Last working day" in a month ending on a Friday or Saturday** gives that Thursday. The week
   is Sunday–Thursday. [Task 1]
3. **A task past due** appears under *Needs a decision* only, never also under *Coming up*.
   [Task 2]
4. **A card name long enough, or Hebrew enough, to overflow Telegram's 64-byte `callback_data`**
   still gives buttons that reach the right task. [Task 7]
5. **A task card hand-edited in Obsidian** with the old `due_date:` and no `due:` is read as its
   deadline, never written back as `due_date`. [Task 2]
6. **Undoing ✓ on a repeating task** puts back the previous `due` and removes today's Completion Log
   line, not just the status. [Task 2]

---

### Task 1: Task rules (pure)

**Files:**
- Create: `apps/vault-server/src/services/cards/task_rules.py`
- Modify: `apps/vault-server/src/services/cards/model.py` (`TASK_FIELDS` gains `tokens_on_completion`)
- Test: `apps/vault-server/tests/test_task_rules.py`

**Interfaces:**
- Produces:
  - `HEADS_UP_DAYS = {5: 7, 4: 5, 3: 3, 2: 2, 1: 1}`; `STALE_DAYS = 30`; `DONE_IN_INDEX_DAYS = 14`;
    `WORKING_DAYS = {6, 0, 1, 2, 3}` (Python weekday numbers for Sunday–Thursday).
  - `parse_duration(text: str) -> int | None`: `"7d"` → 7, `"2w"` → 14; anything else → `None`.
  - `heads_up_days(priority: int | None, override: str | None) -> int`: override wins; a missing
    priority is 3.
  - `heads_up_from(due: date, priority, override) -> date`: `due - heads_up_days(...)`.
  - `class RepeatRule(NamedTuple)`: `every: str` (`daily|weekly|monthly|yearly`),
    `weekday: int | None`, `last_working_day: bool`.
  - `parse_repeat(text: str) -> RepeatRule`, raising `ValueError` with a message naming the text.
    It accepts `daily`, `weekly`, `weekly, <weekday name>`, `monthly`,
    `monthly, last working day`, `yearly`, case-insensitive.
  - `next_due(rule: RepeatRule, after: date, anchor: date) -> date`: the first occurrence strictly
    after `after`.
    - `monthly` keeps `anchor`'s day of month, clamped to the month's length.
    - `last working day` is the last day of the month whose weekday is in `WORKING_DAYS`.
    - `weekly, <weekday>` is the next such weekday.
    - `yearly` keeps the anchor's month and day, with 29 Feb becoming 28 Feb.

- [ ] **Step 1: Write the failing tests**

```python
def test_heads_up_by_priority_and_override():
    assert heads_up_days(5, None) == 7 and heads_up_days(None, None) == 3
    assert heads_up_days(1, "10d") == 10
    assert heads_up_from(date(2026, 12, 31), 3, None) == date(2026, 12, 28)

def test_last_working_day_skips_friday_and_saturday():
    rule = parse_repeat("Monthly, last working day")
    # Oct 2026 ends on Saturday 31 → Thursday 29; Jan 2027 ends on Sunday 31, a working day
    assert next_due(rule, date(2026, 10, 1), date(2026, 9, 30)) == date(2026, 10, 29)
    assert next_due(rule, date(2026, 12, 31), date(2026, 12, 31)) == date(2027, 1, 31)

def test_monthly_clamps_and_yearly_leap():
    assert next_due(parse_repeat("monthly"), date(2027, 1, 31), date(2026, 12, 31)) == date(2027, 2, 28)
    assert next_due(parse_repeat("yearly"), date(2028, 2, 29), date(2024, 2, 29)) == date(2029, 2, 28)

def test_weekly_weekday_and_bad_rules():
    assert next_due(parse_repeat("weekly, thursday"), date(2026, 12, 20), date(2026, 12, 17)) == date(2026, 12, 24)
    with pytest.raises(ValueError):
        parse_repeat("every blue moon")
```

- [ ] **Step 2: Run them and check they fail** (ImportError).
- [ ] **Step 3: Implement `task_rules.py`** and add `tokens_on_completion` to `TASK_FIELDS`.
- [ ] **Step 4: Run them and check they pass**, then `tests/test_cards_model.py`.
- [ ] **Step 5: Commit** with `feat(tasks): deadline, repeat and staleness rules`.

---

### Task 2: TaskBook

**Files:**
- Create: `apps/vault-server/src/services/cards/taskbook.py`
- Modify: `apps/vault-server/src/services/cards/index.py`: `_shown()`, which feeds `index_lines()`
  and `names()`, also includes `done` cards whose `done` is within `DONE_IN_INDEX_DAYS` of today
  (spec §9.2).
- Test: `apps/vault-server/tests/test_taskbook.py`

**Interfaces:**
- Consumes: `CardIndex`, `CardStore` (step 1), `task_rules` (Task 1),
  `completion_log.append_completion` / `render_completion_log` (the habit parser,
  `services/completion_log.py`), `VaultService.update_tokens`.
- Produces: `class TaskBook(vault, index: CardIndex, store: CardStore, tz: str)`.

**Methods:**
- `tasks(statuses=("active",)) -> list[Card]`: cards tagged `task` with the given statuses.
- `legacy(card) -> dict`: the old task dict `{path, metadata, content}`.
  - `metadata` is the card's frontmatter plus read-only aliases: `due_date` = the due date,
    `category` = the first tag other than `task`/`habit` (or `"personal"`), and `status`.
  - It is never written back.
  - **The due date** is `due`, or the legacy `due_date` when `due` is absent (Review Focus 5).
- `list_active() -> list[dict]`: legacy dicts sorted as `VaultService.list_active_tasks` sorts
  today (priority descending, then due).
- `find(name_or_slug: str) -> Card | None`: by name or alias through the index; otherwise a unique
  filename-stem prefix.
- `create(name, *, priority=3, due=None, tags=(), belongs_to=None, repeat=None, heads_up=None, tokens_on_completion=5, body="", today) -> Card`.
  - Tags always include `task`.
  - `repeat` is validated with `parse_repeat`, and a repeating task needs a `due`.
- `complete(name, *, today) -> dict` returns `{name, path, tokens_earned, repeating: bool, next_due: str | None}`.
  - **Not repeating:** `status: done`, `done: today`, and tokens paid.
  - **Repeating:** append today to `## Completion Log`, pay tokens, set `due = next_due(rule, max(today, due), anchor=due)`.
  - **Too early:** `ALREADY_DONE` when the current `due` is later than its heads-up window from today
    (Review Focus 1).
- `decide(name, action, *, today, new_due=None) -> dict`, where `action` is `done | pause | drop | skip | resume | new_date`.
  - `drop` → `retired`.
  - `skip` (repeating only) advances `due` without logging a completion and pays nothing.
  - `new_date` needs `new_due`.
  - `resume` → `active`.
  - Any other action is `SCHEMA_INVALID`.
- `board(*, today) -> dict` returns `{today, coming_up, needs_decision, by_priority, repeating, done_today, dropped}`. Each
  active item is `{name, slug, priority, due, reason, kind, days, repeating}`, where `kind` is one of
  `coming_up`, `overdue`, `missed`, `idle` and `other`, and `days` is the count shown. `done_today`
  and `dropped` are `[{name, slug, priority}]` for tasks set `done` or `retired` today:
  - **`needs_decision`:** active tasks past due (reason `"overdue"`), or untouched for `STALE_DAYS`
    with no due (`"idle"`), going by `updated`. Repeating tasks with a missed due get reason
    `"missed"`.
  - **`coming_up`:** active tasks with `heads_up_from(due) <= today <= due`, and cards of any
    category whose `state.follow_up <= today`, with reasons `"due"` / `"follow_up"`. Nothing
    already in `needs_decision`.
  - **`repeating`:** repeating tasks before their heads-up.
  - **`by_priority`:** active tasks not in the two sections above.
  - **`done_today` / `dropped`:** tasks whose `done` is today, or which were retired today (the date
    is recorded in a `## History` line, or as `retired` set with `updated` today).
- `undo(name, action: "done" | "drop", *, today, prev_due=None) -> dict`:
  - **done, one-off:** back to `active`, `done` removed, tokens taken back;
  - **done, repeating:** the last Completion Log line for today is removed, `due` goes back to
    `prev_due`, and tokens are taken back;
  - **drop:** back to `active`.
  - `complete()` returns `prev_due` so the caller can pass it back.
- `needs_sync() -> list[dict]`: legacy dicts of active tasks with a due date and no
  `google_event_id`.

**Errors:** raise `CardWriteError` (step 1) with the `ErrorCode`, as the store does.

- [ ] **Step 1: Write the failing tests** (real `VaultService` + `CardIndex` + `CardStore` on `tmp_path`):
  - `test_create_is_an_activity_tagged_task` asserts the path `20-cards/activities/<Name>.md` and
    `"task" in tags`.
  - `test_complete_one_off_marks_done_and_pays`.
  - `test_complete_repeating_logs_advances_and_pays`.
  - `test_complete_repeating_twice_is_already_done` (Review Focus 1).
  - `test_board_overdue_only_in_needs_decision` (Review Focus 3).
  - `test_board_heads_up_and_follow_up`.
  - `test_board_idle_after_30_days`.
  - `test_decide_skip_advances_without_log`.
  - `test_decide_drop_retires`.
  - `test_legacy_due_date_is_read_not_written` (Review Focus 5).
  - `test_done_task_in_index_for_14_days_then_not`.
  - `test_undo_repeating_restores_previous_due_and_log`.
  - `test_board_done_today_and_dropped`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and check they pass**, then `tests/test_cards*`.
- [ ] **Step 5: Commit** with `feat(tasks): TaskBook over task cards`.

---

### Task 3: VaultService delegates to the book; wiring

**Files:**
- Modify:
  - `apps/vault-server/src/services/vault_service.py`: `attach_task_book`, plus delegation in
    `list_active_tasks`, `find_task_by_name`, `create_task`, `complete_task`, `archive_task`,
    `get_tasks_needing_sync`;
  - `apps/vault-server/src/main.py`: build the `TaskBook` after the card store, attach it, and warn
    at startup;
  - `apps/vault-server/src/services/hooks/sync_to_calendar.py`: a task card path counts as a task;
  - `apps/vault-server/src/services/calendar_service.py`: `_build_task_event` reads the due date
    through the alias.
- Test: `apps/vault-server/tests/test_vault_task_delegation.py`

**Interfaces:**
- Produces:
  - `VaultService.attach_task_book(book: TaskBook) -> None`.
  - **With a book attached:**
    - the six methods keep their current signatures and return shapes;
    - `create_task(name, priority, due_date, category, ...)` maps `category` to a tag and
      `due_date` to `due`, and returns `{"path", "metadata"}` as today;
    - `complete_task(path)` → `book.complete`, with today's return keys;
    - `archive_task(path)` → `book.decide(..., "drop")`;
    - nothing touches `40-tasks/active/`.
  - **Without one**, behaviour is unchanged (existing tests).
  - **At startup**, if `40-tasks/active/` still holds `.md` files, one WARNING: "N task files still
    in 40-tasks/active; run scripts/tasks_to_cards.py".
  - **The hook** treats a path under `20-cards/` whose card is tagged `task` as a task.

- [ ] **Step 1: Write the failing tests:**
  - `test_attached_list_reads_cards_not_folder`: a stray file in `40-tasks/active/` is not listed.
  - `test_attached_create_and_complete_round_trip`.
  - `test_hook_detects_task_card`.
  - `test_unattached_behaviour_unchanged` (one existing scenario).
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement**, then run `tests/test_vault_service.py tests/test_memory_service.py tests/test_calendar*`.
- [ ] **Step 4: Run the full server suite.**
- [ ] **Step 5: Commit** with `feat(tasks): the vault reads tasks from cards`.

---

### Task 4: The agent's task tools on cards

**Files:**
- Modify: `apps/vault-server/src/services/agent_service.py`
  - `_tool_list_tasks`;
  - `_tool_update_task`, which goes through `CardStore.update` (a changed field gets a
    `## History` line, replacing the old in-body change log), and maps `due_date` → `due`;
  - `_tool_delete_task` → `CardStore.delete`;
  - the schemas and descriptions of the task tools.
- Test: `apps/vault-server/tests/test_task_tools_cards.py`

**Interfaces:**
- Consumes: `TaskBook` (`self.vault`'s attached book, or `self.tasks`).
- Produces:
  - **`list_tasks` data** gains `coming_up` and `needs_decision`, from `book.board`.
    `file_tier_by_priority` and `overdue` are computed from cards.
  - **`create_task` schema:**
    - gains `due` (a deadline), `repeat`, `heads_up` and `belongs_to`;
    - `due_date` is accepted as an alias of `due`;
    - `scheduled_at` and `due_soft` are removed.
  - **Exact description addition for `create_task`:** "`due` is a deadline, never the day you plan
    to do it: for that, create_event with `card` set to this task."
  - **`complete_task`** returns `repeating` / `next_due` when set.
  - **`archive_task` description:** "Drop a task (status retired); it stays readable, not done."

- [ ] **Step 1: Write the failing tests:**
  - `test_list_tasks_has_board_sections`.
  - `test_create_task_rejects_scheduled_at`: the field is not accepted, and the tool result says
    to use `create_event`.
  - `test_update_task_due_date_alias_writes_due`.
  - `test_complete_repeating_returns_next_due`.
  - `test_delete_task_removes_card`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement**, then run `tests/test_agent_service.py tests/test_cards_tools.py`.
- [ ] **Step 4: Run the full server suite.**
- [ ] **Step 5: Commit** with `feat(tasks): agent task tools on cards`.

---

### Task 5: Promotion from todos

**Files:**
- Modify:
  - `apps/vault-server/src/services/tool_handlers/daily.py`: `promote_daily_task` creates the card
    through the book and leaves `[[<Card name>]]` in place of the todo's text link;
    `daily_rollover` adds `promote_candidates`;
  - `apps/vault-server/src/services/agent_service.py`: the `daily_rollover` description.
- Test: `apps/vault-server/tests/test_task_promotion.py`

**Interfaces:**
- Produces:
  - `daily_rollover` data gains `promote_candidates: [{text, first_seen, days}]`: rolled todos
    whose `moved from [[YYYY-MM-DD#Tasks]]` date is 3 or more days before today.
  - **Exact description addition:** "If `promote_candidates` is not empty, offer to make each of
    them a task (promote_daily_task); a todo that keeps rolling over is a task."
  - `promote_daily_task` returns the card's name and path. The note line becomes
    `- [ ] [[<Card name>]]`, keeping its annotation.

- [ ] **Step 1: Write the failing tests:**
  - `test_rollover_lists_candidates_after_three_days`.
  - `test_promote_creates_task_card_and_links_note`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and check they pass**, then `tests/test_daily*`.
- [ ] **Step 5: Commit** with `feat(tasks): promote a todo that keeps rolling over`.

---

### Task 6: Task API

**Files:**
- Modify: `apps/vault-server/src/api/routes/tasks.py`; `packages/shared-types/src/tasks.ts`
- Test: `apps/vault-server/tests/test_tasks_routes_cards.py`

**Interfaces:** follow `docs/plans/notes/2026-12-21-tasks-ui-spike.md` ("Server routes"),
backed by the `TaskBook` instead of the legacy files:
- **`GET /tasks`:** unchanged shape; `due_date` carries `due`.
- **`GET /tasks/board`:** `book.board(today)`. Shared types `TaskBoard` and `BoardItem` mirror Task
  2's shapes.
- **`GET /tasks/{slug}`:** the existing detail, plus `state` (the card's `state` dict or null) and
  `links: [{target, label}]`. Each label is the link's alias, else the note's frontmatter `name`, else
  the filename in words.
- **`GET /tasks/{slug}/links/{i}`:** `{name, content}` for the i-th distinct wikilink (embeds skipped),
  resolved as `read_knowledge` does; 404 when missing.
- **`POST /tasks/{slug}/decide`:** `{action: "done"|"drop"|"pause"|"resume"|"skip"|"new_date", new_due?}`
  → `{ok, name, toast, undo?: {action, prev_due?}}`.
- **`POST /tasks/{slug}/undo`:** `{action, prev_due?}` → `{ok, toast: "↶ Undone"}`. Stateless: the bot
  holds the last action.
- **`POST /tasks/{slug}/restore`:** a `retired` task back to `active` (the DROPPED row's ↶), with toast
  `↶ Back`; 409 when it was not retired.
- **`PATCH /tasks/{name}` (complete)** goes through the book.

Slugs are filename stems, resolved by exact match, then unique prefix. An unknown slug gives 404, and
a `CardWriteError` gives 409 with its message.

- [ ] **Step 1: Write the failing tests:**
  - `test_board_route_sections`.
  - `test_undo_done_and_drop`.
  - `test_restore_dropped`.
  - `test_detail_has_state_and_link_labels`.
  - `test_link_route_resolves_by_name`.
  - `test_decide_routes_each_action`.
  - `test_decide_prefix_slug`.
  - `test_unknown_slug_404`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement**, and add the types.
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5: Commit** with `feat(tasks): board and decide routes`.

---

### Task 7: `/tasks` in the bot

**Files:**
- Port from `spike/tasks-board` (reviewed as new code, onto the Task 6 API):
  - `apps/telegram-bot/src/formatters/task-screens-rich.ts`;
  - `apps/telegram-bot/src/formatters/md-rich.ts`, with `tests/formatters/md-rich.test.ts`;
  - `apps/telegram-bot/src/callbacks/task-screens.ts`;
  - the `api/client.ts` methods.
- Modify: `apps/telegram-bot/src/commands/tasks.ts`, `apps/telegram-bot/src/callbacks/index.ts`
- Test: `apps/telegram-bot/tests/formatters/task-screens-rich.test.ts`, `apps/telegram-bot/tests/callbacks/task-screens.test.ts`

**Interfaces:** the screens, symbols and callback data are exactly as described in
`docs/plans/notes/2026-12-21-tasks-ui-spike.md` (list variant F; the task screen with Links above the
spaced actions and one navigation row; the note screen with its title shown once; undo; `tb:`
callbacks), with one change: the overdue glyph on the task screen's small line is `▲` (U+25B2),
never `⚠︎`. It depends on Task 7b's `breadcrumbRow()`, so do 7b first.
- **Undo memory** stays in the bot, per chat, for 10 minutes, one level. It holds `{slug, action, prev_due}`
  from the decide response, and `tb:u` posts it to `/tasks/{slug}/undo`.
- **Removed from the old screens:** the numbered list and the old detail view. `task:view`,
  `task:done` and `nav:tasks` redraw the new list.

- [ ] **Step 1: Write the failing tests:**
  - `list renders the five sections in order and omits empty ones`.
  - `row has bullet cell, title with aligned details, and ✓ ✕ › pills`.
  - `no emoji glyph in any details or small line`: assert that none of `⚠ ⏰ 🔴` appear.
  - `callback data fits 64 bytes for a long Hebrew name`.
  - `task screen order: title, small line, state, quote, Links, actions, then one nav row (back left, pager right)`.
  - `undo banner after done, and undo posts the remembered action`.
  - `dropped row ↶ calls restore`.
  - `link button opens the note screen with Back to task`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Port and adapt.**
- [ ] **Step 4: Run the bot suite.**
- [ ] **Step 5: Commit** with `feat(bot): /tasks as settled in the sandbox`.

---

### Task 7b: Navigation conventions across screens

**Files:** port from `spike/tasks-board` commits `d5153e0`, `17e91ce`, `d275f2f`, `4d3166b` and
`6ab45ce`, reviewed as new code:
- `apps/telegram-bot/src/formatters/breadcrumbs.ts`, which gains `breadcrumbRow()`;
- `apps/telegram-bot/src/formatters/trip-screens-rich.ts`, covering `stopScreen` and every
  `tripPath` caller;
- `apps/telegram-bot/src/formatters/trip-card-rich.ts`;
- `apps/telegram-bot/src/formatters/block-edit-rich.ts`;
- the noop callback.

The tests that change are `breadcrumbs`, `bidi`, `block-edit-rich`, `trip-screens-rich`,
`trip-card-rich` and `trip-activities`, plus `conversations/location`.

**Interfaces:** as in `docs/plans/notes/2026-12-21-tasks-ui-spike.md`:
- **Back steps** render as `‹ <label>`, with an LRM in front so a Hebrew label can't flip the arrow.
  They sit at the bottom of every screen, on one left-aligned button row, with no current-location
  label.
- **Pagers** are `[‹] [n of N] [›]`, with a no-op counter pill. An arrow with nowhere to go is left
  out.
- **Centring:** centred rows use `<td align="center"><tg-button-row>`, so the pills stay compact.
- **Stop screen:**
  - What, then the answers and places, then `[Edit stop ›]`, as one single-cell table with one left
    edge.
  - Then `<hr/>`, then the navigation row: back steps left, pager right.
  - A map image or ⟲ ◐ row stays on top.

- [ ] **Step 1: Write or update the failing tests** for each screen's order and alignment
  constructs:
  - `breadcrumbs render back steps only`;
  - `stop screen: hr then one nav row with crumbs left and pager right`;
  - `block edit view ends with its back row`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Port.**
- [ ] **Step 4: Run the bot suite.**
- [ ] **Step 5: Commit** with `feat(bot): back steps at the bottom; centred actions; tidy stop screen`.

---

### Task 8: Migration script

**Files:**
- Create: `apps/vault-server/scripts/tasks_to_cards.py`
- Test: `apps/vault-server/tests/test_tasks_to_cards.py`

**Interfaces:**
- **CLI:** `python scripts/tasks_to_cards.py [--write] [--skip NAME ...] [--as-activity NAME ...] [--vault PATH]`.
- **Dry run** prints one line per file in `40-tasks/active/`: `<file> → task|activity|skip  <card name>  due=<…> priority=<…> tags=<…>  dropped: scheduled_at, due_soft`.
- **Mapping:**
  - `name` → the card name, and the file is title-named;
  - `due_date` → `due`;
  - `category` → a tag;
  - `priority` and `tokens_on_completion` kept;
  - `google_event_id` kept;
  - `scheduled_at` and `due_soft` dropped;
  - the status mapping is `active` → `active`;
  - the body is kept, and an old change log stays in the body as-is.
- **`--as-activity`** writes the card without the `task` tag and its task fields.
- **`--write`:**
  - creates each card through `CardStore.create`;
  - then moves the original to `40-tasks/migrated/` (never deleted; the vault may hold uncommitted
    work);
  - a file whose card name already exists is reported and skipped.

- [ ] **Step 1: Write the failing tests:**
  - `test_dry_run_writes_nothing`.
  - `test_write_maps_fields_and_moves_original`.
  - `test_skip_and_as_activity`.
  - `test_existing_card_is_not_overwritten`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5: Commit** with `feat(tasks): migrate active task files to cards`.

---

### Task 9: Docs, vault patch, deploy steps

**Files:**
- Modify: `CLAUDE.md`.
  - Update the tasks bullets: two-tier tasks, `list_tasks` shape, task tools, `/tasks`, the step-4
    status in the memory-cards bullet, and the new script in Quick Commands.
  - Add one bullet on the navigation conventions from Task 7b, so new screens follow them.
- Create (workspace, not committed): `vault-changes-step4.patch` for `memory/AGENTS.md`:
  - the Task File schema now points to task cards (`due` is a deadline, `repeat`, `heads_up`,
    statuses);
  - the `time-management` skill: `due` is a deadline; a planned day is `create_event` with
    `card`; offer promotion from `promote_candidates`.

  Check it with `git -C <vault> apply --check`. Never apply it.

- [ ] **Step 1:** Run both suites in full.
- [ ] **Step 2:** Edit `CLAUDE.md` and commit with `docs: memory cards step 4`.
- [ ] **Step 3:** Write the patch and run `apply --check` on it.
- [ ] **Step 4 (with the owner, at deploy):**
  Order matters: the live server is restarted only after the migration has written the cards.
  Between a restart on the new code and `--write`, `/tasks` and the agent see no tasks (the
  startup warning says so).
  1. Apply the vault patch.
  2. Pull.
  3. Run `tasks_to_cards.py` dry, triage with the owner, then `--write`.
  4. Restart the live server.
  5. Create the owner's first real task card from the vault playbook it concerns. Its body links
     the playbook; its `state` (`stage`, `waiting_on`, `next`, `follow_up`, `refs`) is taken from
     the playbook's current steps, and never copied into the repo.
