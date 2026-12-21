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

- **A model replaces code in choosing what loads, invents a card, or writes card fields freely.**
  The owner wants code-owned determinism, with the agent proposing and the owner approving. A
  model may *add* cards to what code loads, but only real ones (§11).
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
- **`time-matrix.yaml`** (`00-system/`) is the target vocabulary, with two independent facets
  ("two facets, not a tree", time-management design §2.2): *activities* (what you were doing:
  dev, music, fitness…) and *categories* (whose time: personal, work, house). No activity name may
  be hard-coded in Python. In practice the block `activity` field holds free text and `category`
  is set on no block; the `calendars:` map in the matrix is loaded and validated but applied
  nowhere.
- **Hashtags are read by code.** The fast lane extracts a clause's hashtags from the owner's own
  words onto the block's `tags` (`fast_lane/contract.py`); the model is never asked for tags.
  Some tags already route (`#idea` → knowledge, `#buy` → todo).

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
├── Me.md                   the card about the owner
├── activities/             habits, tasks, jobs, routines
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
belongs_to: "[[<activity>]]" # optional, §7
tags: [music, personal]     # time tags (§7.1) and behaviour tags (habit, task)
inferred: []
created: 2026-12-16
updated: 2026-12-16
```

**Tags switch behaviour on and count time; fields are data.** A field is read when present. The
`habit` and `task` tags must be explicit, because a dropped habit keeps its streak fields and code must not
keep ticking it just because they exist. The old habit `category: personal|…` values move into
`tags:`.

### 6.3 Fields per category

| Category | Fields beyond the core |
|---|---|
| activity | `place`; `with` (people and groups); `usually` (§8.1); `state` (§8.2); habit fields (`frequency`, `daily_target`, `streak`, `longest_streak`, `last_completed`, `tokens_per_completion`, `scheduled_at`, `google_event_id`) only while tagged `habit`; task fields (`due`, `priority`, `done`, `repeat`, `heads_up`) only while tagged `task` |
| place | `place_id` (key into `data/places.json`); `people` (whose place it is) |
| person | `relation`; `contact`; `home` (a place card); `member_of` (group cards); `birthday`; `species` (pets) |
| group | `kind` (band, client, school, company, authority); `contact`; `place` |

`Me.md` is a person card in the top folder, linked from nothing in particular. It holds facts about the owner that belong to no other card
(birthday, languages, home), and the empty `00-system/preferences/` folds into it.

## 7. Relations and time accounting

- **`belongs_to:`** is one optional link from a task or sub-activity to the activity it belongs to
  (an image-sending task belongs to the assistant's development; a concert belongs to the band's
  activity). There are no chains, no rollups and no root. Its use: when an activity loads, its
  open tasks come with it (§11).
- **Other links are fields named for what they point to:** `place`, `with`, `member_of`, `home`,
  `people`. There is no generic relation type.
- **Grouping by kind is a tag, not a link** ("everything music" is `#music`), following the
  owner's rule: tags mark category or status, links connect topics.
- **Wikilinks in the body stay loose.** They are indexed (the graph in `memory_service.py` already
  builds backlinks) but never followed to decide what loads.

### 7.1 Time accounting by tags

- **The time tags are the keys of `time-matrix.yaml`.** Each belongs to exactly one facet:
  `#dev`, `#music`, `#fitness` are activities; `#work`, `#personal`, `#house` are categories. Any
  other tag (`#idea`, `#green`, `#explore/watch`) does not count. A new time tag is added to the
  matrix, never hard-coded.
- **A block's time tags** are its own `tags`, plus the tags of the card it links (§8.1), which are
  inherited when read and never copied onto the block.
- **A missing facet is unaccounted** in that facet's column, never guessed silently ("no match →
  unaccounted, never other"). Mazkir may propose the missing tag.
- **Two tags of the same facet split the block's time evenly**, as the fast lane already splits
  one interval among several activities.
- **The block `activity` field retires.** Existing values become tags where they match a matrix
  key and are dropped where they do not. `category` was never set and needs nothing.
- **The `calendars:` map becomes calendar → tags**, and is worth using only for a calendar that
  holds one kind of event. Its one current rule (the assistant's own calendar → dev, personal) is
  wrong, since that calendar holds everything the assistant creates, and is removed.
- **The weekly readout itself is not built here.** This design only makes the data it will read
  consistent.

## 8. Cards and the ledger

### 8.1 The `card:` link, bookings, and `usually`

- **Every ledger block may carry `card: "[[<card name>]]"`.** It replaces the `project` field,
  which `events_service.FAST_FIELDS` and the fast-lane parse already carry and nothing reads.
- **A booking is a plan block with a `card:` link**, never a list on the card. An unsure date is a
  tentative pending plan. A trip overlapping a plan for the same card is the same activity,
  whatever the names say. This is the fix for the unmatched plan and trip.
- **On load, a card shows derived facts from the ledger:** next plans, last seen, time spent.
- **A linked block inherits the card's time tags** (§7.1).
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

`follow_up` puts the card under *Coming up* in `/tasks` from that day (§9.6). `waiting_on` feeds a "waiting on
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

**Stale tasks:** active and past due, or untouched for 30 days with no due date. They are listed
under *Needs a decision* in `/tasks` (§9.6), with done, new date, pause and drop.

### 9.3 Deadlines

The card stores one date, `due`. The heads-up is a rule in code: a few days before `due`, earlier
for higher priority, shown under *Coming up* in `/tasks` (§9.6). `heads_up: 7d` on a card overrides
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
  cycle, new date) under *Needs a decision*. It never moves on by itself.

### 9.5 Completions and time

The ledger answers "where did the time go"; `## Completion Log` answers "did it count". These are
different facts (a bare tick has no block, and a block may tick nothing), so both stay. The log
stays in the vault, which is versioned.

### 9.6 Where tasks surface: only when the owner looks (decided 2026-12-20, designed 2026-12-21)

Mazkir does not message the owner first about tasks. Everything shows when the owner opens `/tasks`.
Scheduled notifications (a daily message) belong to a future time-awareness spec. The screens were
settled with the owner in the sandbox, over ten rounds of a prototype. The full anatomy, routes and
callback scheme are in `docs/plans/notes/2026-12-21-tasks-ui-spike.md`.

- **The list** has five sections, in this order: *Coming up* (inside the heads-up window, or a
  `state.follow_up` that has arrived), *Needs a decision* (overdue, then idle 30+ days), *Everything
  else* (by priority), *Done today*, and *Dropped* (today's drops).
  - **A row** is a `○` bullet in its own cell, then the name with a small second line aligned under
    it (`22 Dec · tomorrow`, `19 Nov · 32 days overdue`, `idle 78 days`, plus priority in words when
    it isn't normal: top, high, low, someday), then `[✓] [✕] [ › ]`.
  - **Done rows** show `●`; **dropped rows** show a struck name and `[↶]` to bring the task back.
  - **After ✓ or ✕**, one line at the top offers `[↶ Undo]`. ✕ drops (status `retired`), it never
    deletes.
- **The task screen**, top to bottom:
  - the title, then one small line (`◷`/`○`/`▲` · due · relative · priority);
  - at most two state rows, *Waiting on* and *Next*;
  - the first lines of the notes as rich text, with links taken out;
  - **Links**: one button per linked note;
  - a gap, then `[✓ Done] [✕ Delete]`, centred;
  - one navigation row: `[‹ Tasks]` on the left, `[‹] [n of N] [›]` on the right.
- **A linked note** opens in the same message as rich text. Its own leading heading is the title,
  shown once, and the back steps `[‹ Tasks] [‹ <task>]` sit at the bottom.
- **Navigation in every menu** (the task screens, the trip and stop screens, `/day`'s block edit):
  - the back steps sit at the bottom as `‹ <label>` pills, on one left-aligned line, with no
    current-location label;
  - a previous/next pager `[‹] [n of N] [›]` sits on the same row, at the right;
  - actions are centred and kept apart from navigation;
  - on the stop screen, *Edit stop* is an action, not navigation, and a thin rule sets the
    navigation row apart.
- **Symbols** are text symbols that shrink with small text: `◷` coming up, `○` idle or pending, `▲`
  overdue, `●` done. Never emoji: Android draws emoji, including `⚠`, at full size inside small text.
- **A new date, pause or skip** is a conversation with the agent (`update_task`, `complete_task`),
  not a button.

## 10. Build order (approach B)

Each step ships alone, switches its kind completely, and works with an empty `memory/`.

### Step 1: the card layer and the new cards

- **Card index** (`services/cards/` or similar): scans `20-cards/**`, validates frontmatter against
  per-category schemas, and keeps an in-memory index of names and aliases (normalised, all
  languages), reverse links and `belongs_to`. Rebuilt at startup and updated on every card
  write. A malformed card is skipped and logged, never fatal.
- **Context loading** in `MemoryService.assemble_context` (§11).
- **Card tools (§13):** `read_card`, `create_card`, `update_card`, `delete_card`.
- **The router also picks cards** (§11).
- **`card:` on ledger blocks**, replacing `project`. Plans and trips match by card (fast-lane
  matching and the trip writer's merge rules).
- **Time tags (§7.1):** blocks inherit a linked card's tags; the `activity` field retires into
  tags; the `calendars:` map becomes calendar → tags.
- **Person, group and activity cards can be created.** Place cards wait for step 3, so a place
  name never lives in two stores. `Me.md` is seeded. People and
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

Code's triggers always load; a model may add cards from the index, never invent or remove
one.

- **Always in the prompt:** one line per active card,
  `<name> (<aliases>) · <category> · <tags>`. These lines sit in the cached static part
  of the system prompt when possible, since they change rarely.
- **A card loads in full when code finds:**
  - a name or alias in the message;
  - a ledger block with `card:` the message is about (reply-to, the selected block, a receipt);
  - a trip stop at a place, which loads the place card, the activities usually there, and their
    people;
  - a `usually` window open now.
- **The router adds up to 3 cards.** The router already makes one Haiku call per agent turn,
  with structured output, to pick the skill. Its answer gains a `cards` list whose items are an
  enum of the index's card names, so it can name only real cards. It sees the index lines, and
  catches what exact matching cannot: indirect references ("my boss", "the job tonight") and
  inflected forms. Code caps the list at 3. When the fast lane already chose the skill there is no
  router call, and only code's triggers apply.
- **What loads with it:**
  - the card itself;
  - the activity it `belongs_to`, one line, and the open tasks that belong to it;
  - linked cards, by name only;
  - derived facts: last seen, next plans, streak, open `state`, linked open todos.
- **Nothing more loads unless the agent asks** (`read_card` or `get_related`).
- **Exact matching, with a "did you mean".** Names and aliases match exactly after case-folding,
  as whole words, with Hebrew one- or two-letter prefixes allowed; aliases under 3 letters never
  match in running text. A tool lookup that matches nothing answers with the closest cards and
  never picks one itself.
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

- **Frontmatter** only through the card tools, validated against the schema:

  | Tool | Risk | Does |
  |---|---|---|
  | `read_card` | safe | the card, its links, and its derived facts |
  | `create_card` | write | a new card |
  | `update_card` | write | fields, body, `## History`, status (pause or retire), rename |
  | `delete_card` | destructive | removes the file; always previews and confirms |

- **Retiring is the normal way out; deleting is for mistakes.** The `delete_card` preview lists
  what still links to the card (ledger blocks and other cards), which would then point at
  nothing, and its description steers the agent to `update_card` with `status: retired`.
- **New cards are proposed** when a name keeps recurring in blocks or messages, as ✓/✕.
- **The owner's edits in Obsidian count.** Cards are re-read on change or at the next index
  refresh, and the index never overwrites a hand edit with a cached value.

## 14. Calls made in the design, to check

- **Renaming a card through `update_card`** renames the file and keeps the old name as an alias, so
  ledger `card:` links and wikilinks written before still resolve.
- **Done tasks stay in the index for 14 days**, so "did I send it?" can be answered.
- **Promotion is proposed after 3 rollovers.**
- **Two time tags of the same facet split a block's time evenly**; a missing facet is
  unaccounted, and Mazkir may propose it.
- **The `calendars:` rule for the assistant's own calendar is removed**, since that calendar holds
  every kind of event.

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
- **The weekly readout** over time tags.
- **Backup of `data/`.** Unrelated to cards but surfaced here: the ledger, trips and
  `places.json` have no history at all.
