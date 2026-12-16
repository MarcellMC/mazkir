# Memory Cards — Design

**Status:** design, approved approach (B: cards first, then one kind at a time). 2026-12-16.
**Brainstorm:** 2026-12-06 to 12-16. The owner's working copy, with real names and examples,
lives in the vault next to the original brief (`memory/60-knowledge/dev/`). This spec carries no
personal details, because this repo is public.

## 1. Intent

Mazkir keeps forgetting things it has been told about the owner's life, because there is nowhere
to put them. A plan for an employer's job is not matched to the trip that *was* that job, because
the two blocks were named differently. A friend's address is saved as a knowledge note. A birthday
is mistaken for a due date. A bureaucratic process spreads over five notes in three languages,
and the request number is buried in one of them. Location guesses at a stop have no idea what
usually happens there ("why didn't you guess it from my schedule?").

There is also a structural cause. The vault files things by type: `20-habits/`, `30-goals/`,
`40-tasks/`, a knowledge folder. But habits, tasks, jobs and routines are mostly the same thing,
something you do, with differences in how it relates to time. A people folder or a places folder
does not exist at all. When something changes type, its file has to move.

**Memory cards** are the fix. *Notes are the owner's knowledge; cards are Mazkir's knowledge about
the owner.* There is one card per person, place, group or activity. Cards link to each other, and
code loads the relevant ones, deterministically, into the context of every turn.

### 1.1 What success looks like

- "Heading to <employer>" loads that job: its people, how the work usually goes, and the upcoming
  booked dates. A plan and a trip for the same job are recognised as one thing.
- A stop at a known place brings what usually happens there, so the guess names it.
- A fact said once (an address, who someone is) lands on a card and comes back when it is needed.
- Habits and tasks are each one label on an activity, and switching between them never moves a file.
- Stale things retire gracefully instead of misleading the model or being deleted.

### 1.2 Non-goals

- **Goals.** The owner has not settled how goals fit the workflow. `30-goals/` is untouched, and so
  is any purpose link (a `serves:` field was discussed and deferred).
- **Payment tracking** (paid or unpaid per booking or invoice).
- **Prototype inheritance** (an `is:` field copying fields from a parent card). A parent's text
  as context covers today's cases.
- **The rest of `60-knowledge/`.** Notes stay notes. Only a few notes that are really cards move
  (§9.2).
- **Archived tasks** (`40-tasks/archive/`, 48 files) stay where they are, in their old schema.

### 1.3 Anti-goals

These would make the project a failure even if it technically worked:

- **The model decides what context loads, or writes card fields freely.** The owner wants
  code-owned determinism, with the agent proposing and the owner approving.
- **Coordinates reach the vault or a model.** This is an existing hard rule from the location work.
- **A second copy of anything with a time.** Booked dates on a card would drift from the ledger.
- **Required Obsidian plugins.** The vault must stay readable and editable in plain Obsidian.
- **A big-bang migration** of a system used every day.

## 2. Constraints from the existing system

- **The events ledger owns anything with a time** (`data/events/{date}.json`, Ship 2). Daily notes
  are a worksurface. Its purpose is the time-management loop *log → measure → plan → perform*
  (`docs/specs/2026-07-27-time-management-system-design.md`).
- **The completion log answers "did it count".** Habit completions are counted from the habit's
  `## Completion Log` (`completion_log.py`, `habit_completion.py`). `daily_target` and fast-lane
  undo depend on it.
- **Fast lane: code decides, the model only parses.** The same applies here: card selection and
  card writes are code paths.
- **Per-field provenance** (`user_set` on events) is the precedent for marking what the owner said
  versus what Mazkir inferred.
- **Coordinates** never reach a model, a span, a log line or the vault (location trips spec).
- **The vault is a separate private repo** (`MarcellMC/mazkir-memory`), versioned by hand.
  `data/` has no repo and no backup. Coding sessions may see an empty `memory/`, so code and tests
  must work with no cards at all.
- **Habit blocks in the ledger are keyed by a slug of the habit's *name*** (`merger_service.py`,
  `source_ids.habit_slug`), not its file path. Moving or renaming habit files therefore detaches
  nothing in the ledger.
- **`time-matrix.yaml`** (`00-system/`) is the target vocabulary. No activity name may be
  hard-coded in Python.

## 3. Approaches considered

| | Approach | For | Against |
|---|---|---|---|
| A | **All at once.** One migration and every code path switched together. | One schema at all times; nothing reads two locations. | One huge change to a daily-use system, touching location and fast-lane code that is still being tuned; no value until it all lands. |
| **B** | **Cards first, then one kind at a time** (§10). Each kind switches fully in its own step. | Value from step 1; each step small enough to review and revert; still never a dual read. | Four rounds of work; the vault is half-migrated for a while. |
| C | **Cards as a view** over the current files; new cards only in `20-cards/`. | Lowest risk, fastest start. | Keeps the folder-per-type layout that started this, and skips the folder change the owner decided on. |

**Chosen: B.** Step 1 targets the failures that started this without touching anything that works
today. The riskiest moves (places inside the location code; tasks with a new lifecycle) each get
their own reviewable step.

## 4. What a card is

Make a card when all three hold:

1. The owner refers to it by name, again and again.
2. It lasts longer than a day.
3. Knowing it changes what Mazkir does: a better guess, a correct match, a reminder.

**Not cards:**
- one-off dated things, whose details go on the calendar event (the owner's stated preference);
- holidays;
- places with nothing to remember (pause spots);
- the owner's own knowledge (book notes, tips), which a card may link to but never owns.

## 5. Layout

```
memory/20-cards/            (replaces 20-habits/)
├── Me.md                   root card: who the owner is
├── activities/             habits, tasks, jobs, routines, and the time-matrix activities
├── places/
├── people/                 pets too, with species:
└── groups/                 bands, clients, schools, companies, authorities
```

- **Folders hold only what never changes.** A place never becomes a person. Status and labels are
  fields, so no card moves when its life changes.
- **Files are named by their title** (`Band practice.md`), so a `[[Band practice]]` wikilink
  resolves in Obsidian (it matches file names, not aliases). For cards this replaces the vault's
  lowercase-hyphen rule.
- **Nothing depends on a plugin.** Breadcrumbs and Dataview can read the fields; Mazkir never
  needs them.

## 6. Card schema

### 6.1 Three rules

1. **The frontmatter is the current truth; the body is the story and the history.** Code reads and
   validates the frontmatter, and the agent writes the body in prose. A changed fact's old value
   moves to the body's `## History`, with dates.
2. **Each link is stored in one direction, and code derives the rest.** A child names its parent,
   an activity names its place and people, and a person names their groups. Reverse links, last
   seen, next plans and counts are derived from the cards and the ledger, and are never stored.
3. **What Mazkir guessed is marked.** `inferred: [field, …]` lists the fields Mazkir worked out
   rather than heard. The model is told these are guesses, and an owner statement replaces one
   and drops it from the list.

### 6.2 Core fields (every card)

```yaml
type: card
category: activity          # activity · place · person · group
name: Band practice
aliases: [rehearsal]        # any language; matched by code
status: active              # active · paused · done · retired
part_of: ["[[Music]]"]      # the one hierarchy, §7; several parents allowed
tags: []                    # labels that switch behaviour on: habit, task
inferred: []
created: 2026-12-16
updated: 2026-12-16
```

**Tags switch behaviour on; fields are data.** A field is read when present. The `habit` and
`task` tags must be explicit, because a dropped habit keeps its streak fields and code must not
keep ticking it just because they exist. The old habit `category: personal|…` values move into
`tags:`.

### 6.3 Fields per category

| Category | Fields beyond the core |
|---|---|
| activity | `place`; `with` (people and groups); `usually` (§8.1); `state` (§8.2); habit fields (`frequency`, `daily_target`, `streak`, `longest_streak`, `last_completed`, `tokens_per_completion`, `scheduled_at`, `google_event_id`) only while tagged `habit`; task fields (`due`, `priority`, `done`, `repeat`, `heads_up`) only while tagged `task` |
| place | `place_id` (key into `data/places.json`); `part_of` (an area, when useful); `people` (whose place it is) |
| person | `relation`; `contact`; `home` (a place card); `member_of` (group cards); `birthday`; `species` (pets) |
| group | `kind` (band, client, school, company, authority); `contact`; `place` |

`Me.md` is a person card at the root. It holds facts about the owner that belong to no other card
(birthday, languages, home), and the empty `00-system/preferences/` folds into it.

## 7. Relations

- **`part_of:` is the only hierarchy.**
  - It feeds **time accounting**: the activities in `time-matrix.yaml` become top-level activity
    cards. A block's time rolls up its card's `part_of` chain into them. `time-matrix.yaml` stays,
    keyed by card names.
  - It **bounds what context loads** (§11).
  - A card with several parents rolls up into each. Only chains that end in a time-matrix activity
    count towards the matrix.
- **Other links are fields named for what they point to:** `place`, `with`, `member_of`, `home`,
  `people`. There is no generic relation type.
- **Wikilinks in the body stay loose.** They are indexed (the graph in `memory_service.py` already
  builds backlinks) but never followed to decide what loads.

## 8. Cards and the ledger

### 8.1 The `card:` link, bookings, and `usually`

- **Every ledger block may carry `card: "[[<card name>]]"`.** It replaces the `project` field,
  which `events_service.FAST_FIELDS` and the fast-lane parse already carry and nothing reads.
- **A booking is a plan block with a `card:` link**, never a list on the card. An unsure date is a
  tentative pending plan. A trip overlapping a plan for the same card is the same activity,
  whatever the names say. This is the fix for the unmatched plan and trip.
- **On load, a card shows derived facts from the ledger:** next plans, last seen, time spent.
- **`usually`** records expectations: `{days, time, duration, place, with, getting_there}`. Mazkir
  proposes it from ledger history (marked `inferred`), and it feeds location guesses, gap proposals,
  plan-to-trip matching and "this didn't happen".

### 8.2 `state`: processes

```yaml
state:
  stage: waiting for flight details
  waiting_on: "[[<person or group>]]"
  next: plan the visit days
  follow_up: 2026-12-20
  refs: {request: "<number>"}
```

`follow_up` surfaces the card on that day (morning view, `/day`). `waiting_on` feeds a "waiting on
others" list. A message mentioning the card lets the agent move the stage, and the owner's words
count as confirmation. Waiting is a field, never a status.

## 9. Tasks

### 9.1 A task is an activity tagged `task`

Checkbox todos stay in daily notes, as now. A task card is for anything that takes more than one
sitting, has steps, or waits on someone. Task fields:

- `due`: a deadline, and the only date the card stores;
- `priority`: 1–5;
- `done`: the date it ended as done;
- `repeat`: optional (§9.4);
- `heads_up`: optional override of the warning lead (§9.3).

A planned date is a plan block in the ledger with `card:`. `scheduled_at` and `due_soft` retire
from tasks: `due_soft` is written by the task tools and read by nothing, and three archived tasks
carry it.

### 9.2 Lifecycle

1. **Created** from a message, or by promoting a todo (`promote_daily_task`, which leaves a
   `[[link]]` in the daily note). Mazkir proposes promotion when a todo has rolled over 3 times;
   the rollover already records the `moved from` chain.
2. **Active.** Steps are checkboxes in the card's `## Steps`, or daily todos linking the card.
   A step lives in exactly one of those places, and the card shows both, the linked todos derived
   from backlinks. Time worked is ledger blocks with `card:`.
3. **Paused.** Out of `/tasks`, still in the index.
4. **Done.** `status: done` and `done:`. Tokens are paid and the Google entry is marked complete
   (existing hooks). It stays in the index for 14 days, then leaves it.
5. **Retired.** Dropped without doing it, kept apart from done.
6. **Deleted.** Only for mistakes.

A context trigger (§11) also surfaces linked open todos. For example, a todo linking a friend's
card comes up with a plan or trip to that friend's place.

**Stale tasks:** active and past due, or untouched for 30 days with no due date. Mazkir asks: done,
new date, pause or drop.

### 9.3 Deadlines

The card stores one date, `due`. The heads-up is a rule in code: a few days before `due`, earlier
for higher priority, shown in `/tasks` and the morning view. `heads_up: 7d` on a card overrides
the lead. Because warnings are derived, the rule can grow later without touching any card, for
example to the owner's earlier "blackline / redline / orangeline" idea, or to a "start by" date
from remaining work and free time.

### 9.4 Repeating tasks

A chore that comes back is **one task card with `repeat:`**, for example
`repeat: monthly, last working day`.
- Marking it done appends to the card's `## Completion Log` (the same section and parser as
  habits), pays tokens, and moves `due` to the next occurrence.
- It never reaches `done`; it ends only when paused or retired.
- `/tasks` shows it from its heads-up onwards, and lists it under *Repeating* before that.
- A missed cycle waits: when `due` passes undone, it stays overdue and Mazkir asks (done, skip this
  cycle, new date). It never moves on by itself.

### 9.5 Completions and time

The ledger answers "where did the time go"; `## Completion Log` answers "did it count". These are
different facts (a bare tick has no block, and a block may tick nothing), so both stay. The log
stays in the vault, which is versioned.

## 10. Build order (approach B)

Each step ships alone, switches its kind completely, and works with an empty `memory/`.

### Step 1: the card layer and the new cards

- **Card index** (`services/cards/` or similar): scans `20-cards/**`, validates frontmatter against
  per-category schemas, and keeps an in-memory index of names and aliases (normalised, all
  languages), reverse links and the `part_of` graph. Rebuilt at startup and updated on every card
  write. A malformed card is skipped and logged, never fatal.
- **Context loading** in `MemoryService.assemble_context` (§11).
- **`edit_card` tool** (write tier): creates and updates frontmatter through the schema, appends
  body prose and `## History` entries, renames, and changes status.
- **`card:` on ledger blocks**, replacing `project`. Plans and trips match by card (fast-lane
  matching and the trip writer's merge rules).
- **Person, group and activity cards can be created.** Place cards wait for step 3, so a place
  name never lives in two stores. The time-matrix activities and `Me.md` are seeded. People and
  groups are seeded from the ledger and notes as proposals, and `save_knowledge` stops filing
  facts about people as notes.
- **No existing kind moves in this step.** Habits stay in `20-habits/`, tasks in `40-tasks/`, and
  place names in `places.json`.

### Step 2: habits

- **Move 9 files** from `20-habits/*.md` to `20-cards/activities/<Title>.md`: `type: card`,
  `category: activity`, tag `habit`, old `category` into `tags`, and the body (with
  `## Completion Log`) unchanged.
- **Switch every reader to the card index** filtered by tag `habit`:
  - `vault_service` habit methods (`get_habit`, `list_active_habits`, `create_habit`);
  - `day_assembly` (its `20-habits` existence check);
  - `fast_lane/habits.py` (`match_habit`);
  - `location/names.py` (`known_names`);
  - the `sync_to_calendar` hook, which detects item type by path prefix today;
  - the habit tools and `/habits`.
- **`20-habits/` is removed** once empty.

### Step 3: places

- **Each named place in `data/places.json`** gets a place card holding its name, aliases and
  `place_id`. The JSON keeps id, kind, coordinates, radius and map id. `home` gets a card, and
  pause spots get none.
- **Switch every reader of place names and aliases to the card index:** `fast_lane/places.py`,
  `location/places_edit.py` (`edit_place`), `location/view.py`, `location/edits.py`,
  `location/pipeline.py`, `fast_lane/context.py`.
- **Naming a place creates its card.** That covers an answer at a stop, a tapped map option and
  `edit_place`.

### Step 4: tasks

- **Move the 8 files in `40-tasks/active/`** to task cards, after the owner triages them, since
  several are really plans or ongoing activities. Drop `scheduled_at` and `due_soft`.
- **Switch the task tools to cards:** `list_tasks`, `create_task`, `update_task`, `complete_task`,
  `archive_task`, `delete_task` and `promote_daily_task`, plus the calendar hook and `/tasks`.
- **New behaviour:** the §9 lifecycle, stale-task questions, heads-up, `repeat`, and the
  promotion proposal after 3 rollovers.
- **`40-tasks/archive/` is left as it is.**

### Every step

- Keep each API response shape the bot and webapp read, so the bot changes only where it adds
  something.
- Update `memory/AGENTS.md` and the skill files that name tools or folders. These are vault
  commits, in the vault repo.
- Update `CLAUDE.md`.

## 11. How cards load

Code decides; the same message always brings the same cards.

- **Always in the prompt:** one line per active card,
  `<name> (<aliases>) · <category> · <first part_of>`. These lines sit in the cached static part
  of the system prompt when possible, since they change rarely.
- **A card loads in full when code finds:**
  - a name or alias in the message;
  - a ledger block with `card:` the message is about (reply-to, the selected block, a receipt);
  - a trip stop at a place, which loads the place card, the activities usually there, and their
    people;
  - a `usually` window open now.
- **What loads with it:**
  - the card itself;
  - its `part_of` chain, one line per card;
  - linked cards, by name only;
  - derived facts: last seen, next plans, streak, open `state`, linked open todos.
- **Nothing more loads unless the agent asks** (a `read_card` tool or `get_related`).
- **The location guesser** receives loaded cards as citable context lines, like the existing
  ones in `location/context.py`.

## 12. Change and retirement

- **`paused`:** stays in the index, so a mention can bring it back. A paused habit stops ticking.
- **`retired`:** leaves the index; links still resolve.
- **`done`** (tasks only): see §9.2.
- **A changed fact** replaces the field value, and the old value moves to `## History` with a
  date. A volatile fact may carry `as_of`.
- **Retiring is suggested, never done silently.** Code derives last seen from `card:` links, and
  after a long silence proposes a pause as ✓/✕.

## 13. Who writes cards

- **Frontmatter** only through `edit_card`, validated against the schema.
- **New cards are proposed** when a name keeps recurring in blocks or messages, as ✓/✕.
- **The owner's edits in Obsidian count.** Cards are re-read on change or at the next index
  refresh, and the index never overwrites a hand edit with a cached value.

## 14. Calls made in the design, to check

- **Renaming a card through Mazkir** renames the file and keeps the old name as an alias, so
  ledger `card:` links and wikilinks written before still resolve.
- **Done tasks stay in the index for 14 days**, so "did I send it?" can be answered.
- **Promotion is proposed after 3 rollovers.**
- **The always-loaded index line** carries only the first `part_of` parent.
- **The block `activity` field stays** for blocks with no `card:`. A block with `card:` takes its
  time-matrix activity from the card's `part_of` chain. Reclassifying old blocks is out of scope.

## 15. Left to the builder

- Module layout of the card index and its exact API.
- Alias normalisation: reuse `fast_lane/habits.py._norm` and `location/names.py.name_key`, or unify
  them.
- The exact heads-up lead per priority.
- How `repeat:` rules are written and parsed (monthly, weekly, last working day; the owner's week
  ends Friday–Saturday).
- How the index notices Obsidian edits (mtime polling, a watcher, or reloading on read).
- The format of the cards' context lines in the prompt.
- The stale-task and retirement thresholds, beyond the 30 days stated above.
- Where seeding and recurring-name proposals appear (a receipt-style ✓/✕ message, or in
  conversation).
- File-name sanitising for titles containing `/`, `:` or other characters a file system refuses.

## 16. Deferred

- **Goals and `serves:`.**
- **Payment tracking.**
- **`is:` / prototype inheritance.**
- **Backup of `data/`.** Unrelated to cards but surfaced here: the ledger, trips and
  `places.json` have no history at all.
