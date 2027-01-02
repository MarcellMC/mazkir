# Tags — design

Status: approved in conversation with the owner on 2026-12-26 (scope, the tag list as a vault file,
how a new tag is added, MOC notes left out of the schema). Builds on the memory cards spec
(`docs/specs/2026-12-16-memory-cards-design.md` §7.1), which deferred tags to their own design.

## 1. Intent

Mazkir should handle the owner's tags the way the owner did by hand in Obsidian: one vocabulary,
used the same way everywhere, with Mazkir never inventing words of its own. Tags tie together
notes, cards, ledger blocks and daily-note todos, so that "what's on my watch list?" or "everything
`#dev`" has one answer. They are also the data a future time readout will count. The readout
itself belongs to a later time-management update, not here.

**Why now:** the drift has started. Before Mazkir, the vault used singular tags (`dev` and `task`
since 2022). Every plural or long variant (`development`, `learning`, `tasks`; 10 files) appeared
after Mazkir started writing to the vault in early 2026:
- the create tools turn a category into a tag with their own words (`['goal', category]`, with a
  fixed category list that includes "learning");
- `save_knowledge` takes free-text tags;
- nothing in Mazkir knows the owner's list.

## 2. Goals, non-goals, anti-goals

**Goals**
1. **One tag list** in the vault, editable by the owner, known to Mazkir.
2. **Every tag Mazkir writes is mapped to that list.** Variants become the canonical tag.
3. **A new tag is added only with the owner's yes** (§5).
4. **Ledger blocks carry tags**, and a block linked to a card inherits the card's tags when read.
   The free-form block `activity` field retires into tags.
5. **Tag search** across notes, cards, blocks and daily-note todos, where a parent tag includes its
   children.
6. **A one-off cleanup** of the existing vault: variants fixed, unknown tags listed for triage, and
   the Explore board's items tagged.

**Non-goals**
- **The weekly time readout** (a later time-management update).
- **Migrating Google Keep.** That is its own plan, and the tag list is what it will map Keep's
  labels onto.
- **Maintaining MOC notes or generating Obsidian views** of tags. A generated read-only view may
  come later.
- **Tags as memory cards.**

**Anti-goals** (failure even if it works)
- **Mazkir writes a tag that is not on the list** without the owner's yes, which is how the drift
  started.
- **The owner's own word is lost.** A tag the owner typed is never dropped silently.
- **A sweep through old notes becomes a stream of questions.**
- **The owner's notes are rewritten** without a dry run they approved.

## 3. Approaches considered

- **A. One vault file, `00-system/tags.yaml` (chosen).** It works like `time-matrix.yaml`: plain,
  owner-editable, and re-read when it changes. It is small enough to stay right by hand and to sit
  in the agent's prompt.
- **B. Each tag as a memory card.** This means ~150 files for words with nothing to remember, which
  breaks the cards spec's own rule for what deserves a card (§4 there), and it more than doubles the
  card index in every prompt. A tag that carries real knowledge (music, City Watch) has, or can
  get, a card of its own.
- **C. The MOC notes as the list,** through their Breadcrumbs `BC-tag-note` fields. Only 7 tags
  have a MOC; the other ~140 would need a home anyway, which is A plus a second source of truth.

**MOC notes are not in the schema.** A MOC held two things:
- **Meaning** (how tags relate: explore is input, idea is processing, create is output). This moves
  into `tags.yaml` as `about` lines and the `/` hierarchy.
- **Contents** (lists of things under a tag, such as the Explore board's Watch column). These are
  computed by tag search instead of kept by hand. The boards stopped being updated in January 2026,
  and 43 `#explore/*` todos in daily notes never reached them: keeping a second copy in sync is the
  chore that failed.

The MOC notes stay as the owner's own notes, untouched by Mazkir apart from the one-off tagging in
§8.

## 4. The tag list: `00-system/tags.yaml`

```yaml
version: 1
tags:
  dev:           { about: "software work, day job and own projects", variants: [development] }
  learn:         { variants: [learning] }
  task:          { variants: [tasks] }
  explore:       { about: "input: taking in what others made, by channel" }
  explore/watch: {}
  explore/read:  {}
  idea:          { about: "processing: my own thoughts, drafts that may grow" }
  create:        { about: "output: making something" }
  create/write:  {}
  green:         { about: "reserved; kept on a block, never routed" }
```

- **A key is the canonical tag,** spelled as the owner writes it, without `#`.
  - Matching is case-insensitive and ignores a leading `#`.
  - Hebrew and other scripts are allowed.
- **A tag's parent is the part before its last `/`.** A child can exist only with its parent listed
  too; the seeding adds missing parents.
- **`variants`** are other spellings that map to this tag. A variant may not be a key or another
  tag's variant.
- **`about`** is optional: one line of meaning for the agent. It is the only semantic field;
  relationships beyond the hierarchy stay out of the schema.
- **The time matrix stays a separate file.** On load, every key of `time-matrix.yaml`
  (activities and categories) must also be a tag, and a missing one is logged at WARNING. The
  matrix's `calendars:` map keeps its shape (calendar → activity/category). Its one rule, the
  assistant's own calendar → dev/personal, is removed, because that calendar holds every kind of
  event (cards spec §7.1).
- **Reading:**
  - the file is re-read when its mtime or size changes, as the card index notices hand edits;
  - a missing file means no list, and tags pass through as given, with no questions;
  - a malformed file (bad YAML, a variant clash) is logged at ERROR and treated as missing, never
    fatal.
- **Writing:** only "add a tag" (§5) and the seeding (§8) write the file. A write keeps the
  owner's ordering and comments where the YAML library allows, otherwise appends. It is atomic.
- **In the prompt:** the list as compact lines (`tag — about`, with variants omitted) goes in the
  cached static prefix, with the rule "use only these tags; to suggest a new one, propose it".

## 5. Normalising, and adding a new tag

`normalize(tag) -> canonical | None` maps a tag to its key through case-folding, the stripped `#`
and `variants`. `None` means unknown.

**Every write path normalises:**
- the card tools (`create_card`, `update_card`);
- `save_knowledge`;
- the task, habit and goal create tools;
- `create_event` / `update_event`;
- the fast lane's hashtags;
- the location writer, when it writes a block.

**The create tools stop inventing tags.** A category becomes a tag only if it normalises to a listed
tag; otherwise it stays in the category field alone.

**Unknown tags, by where they come from:**

1. **The owner typed it** (a hashtag or a whole word in the owner's message; see call 1 in §10):
   - it is written on the item as typed, so the owner's word is never lost;
   - the reply carries one line: `#piano is new: [✓ Add] [✕]`;
   - when it is close to a listed tag (edit distance or prefix, threshold left to the builder), the
     line reads `did you mean #music? [#music] [✓ Add #piano] [✕]`.
2. **The taps:**
   - **✓** adds it to the list. A `/` tag goes in under its parent, and the parent is added too if
     missing.
   - **`#music`** replaces the tag on the item.
   - **✕** removes it from the item and suppresses the question for that tag until the end of the
     day (bot memory, like the dismissed gap proposals).
3. **The line is ignored:** the tag stays on the item, unlisted. The cleanup report (§8) lists such
   tags later.
4. **Mazkir originated it** (the agent or the fast lane chose a tag): only listed tags are written.
   A wanted tag that is not listed is proposed on the same kind of line (`tag this #cooking? It's
   not on your list [✓] [✕]`), and nothing is written until ✓.
5. **Found in a note the owner wrote in Obsidian:** it is never asked about one by one. It goes to
   the cleanup report.

**The question line** is a rich button row under the agent's reply, or on a fast-lane receipt.
- Its callback carries the tag and a reference to the item, as a path or an event id with its date.
- Server routes (`POST /tags/add`, `/tags/swap`, `/tags/remove`, or one route with an action) do the
  edit, so the agent is not involved.
- Callback data must fit Telegram's 64 bytes. A long tag or path goes through a short hashed key,
  as `/habits` does for long names.

## 6. Tags on ledger blocks

- **Stored tags:** `tags` is already an allowed block field (`events_service.FAST_FIELDS`), but no
  block carries it yet.
  - `create_event` / `update_event` accept `tags`.
  - The fast lane writes a clause's hashtags (normalised; unknown ones as in §5).
  - `#green` keeps its current meaning.
- **Inherited tags:** a block's tags as read are its own tags plus those of the card it links
  (`card:`). They are computed when read, never copied onto the block, and exposed by
  `list_events` and tag search.
- **The block `activity` field retires:**
  - Today 140 of 692 blocks carry a free-form `activity` (walk, meal, work, sleep, social…), mostly
    not matrix keys.
  - The cleanup (§8) maps each distinct value to listed tags through a table the owner confirms in
    the dry run (e.g. walk → dog, meal → eat, workout → fitness). A value with no mapping is
    reported and dropped only once the owner confirms; nothing is dropped silently.
  - After the migration, writers stop setting `activity`, and the tool schemas lose it.
  - Its readers switch to tags: `daily.py`'s block output, `fast_lane/actions.py`,
    `fast_lane/habits.py` (which uses a block's activity as a tag when matching habits) and
    `events_service`'s legacy normalisation.
  - The location trip card's `activity` (what was done at a stop, such as "Sauna") is a different
    thing and is unchanged.
- **Time tags,** for the future readout: a block's time tags are its tags as read, intersected with
  the matrix keys. No reader is built here (cards spec §7.1 rules stand: a missing facet is
  unaccounted, and two tags of one facet split the time).

## 7. Tag search

- **A new agent tool, `find_by_tag(tag, open_only=True, kinds=None)`,** risk `safe`.
  - **Normalising:** the tag is normalised first. An unknown tag answers with the closest listed
    tags and searches for nothing.
  - **Hierarchy:** a parent includes its children (`explore` finds `explore/watch`).
  - **Sources:**
    - knowledge notes (frontmatter `tags` and inline `#tag`);
    - cards;
    - ledger blocks (stored and inherited);
    - daily notes: checkbox lines that carry the tag inline, open vs done by the checkbox;
    - other vault notes with the tag in frontmatter or inline (MOC boards included).
  - **Results** are grouped by source, each with name or line text, path or date, and done-ness,
    capped at a sensible size with a count of the rest.
  - **`open_only`** drops done todos, done tasks and past blocks, which is what makes "my watch
    list" useful.
- **Granted to** `mazkir`, `knowledge-management` and `time-management` (vault skill files, a vault
  commit).
- **No new bot command.** The owner asks in words.

## 8. Seeding and cleanup (one-off, with the owner)

`scripts/tags_seed.py` and `scripts/tags_cleanup.py`. Both are dry runs by default. Each writes only
with `--write`, after the owner has read the dry run.

- **Seed:**
  - It scans the vault (frontmatter and inline tags, with conversation logs excluded) and proposes
    `tags.yaml`: each tag in use with its count, variants grouped under the singular form the owner
    used first (by date), and missing parents added.
  - Main tags get `about` lines drafted from the owner's Workbench concept, marked for the owner to
    edit.
  - The output is a file the owner reviews and edits before `--write` installs it.
- **Cleanup:**
  - **Variant tags** rewritten to canonical, in frontmatter and inline, listed per file.
  - **Unknown tags** listed with counts, for the owner to add, map or leave.
  - **Block `activity` values** migrated per §6.
  - **The Explore board's items** tagged by their column (`#explore/watch`, `#explore/read`,
    `#explore/listen`, `#explore/play`), inline on each checkbox line, so tag search finds them.
  - **`--write` safety:** it backs up every file it changes to `data/backups/tags-<timestamp>/`
    first (several vault files are uncommitted or untracked). It edits a file only if it is
    unchanged since the dry run read it, and re-running it is a no-op.

## 9. Constraints

- **Works with an empty `memory/`:** no `tags.yaml` means tags pass through as given, there are no
  questions, and search still works on what exists.
- **No personal names or real place names** in the public repo; tests use made-up tags.
- **Vault writes are atomic** (`VaultService.write_file`). Card writes go through the card store.
- **The vault half** (the tag list itself, the skill grants, `AGENTS.md`) is a vault change, prepared
  as a patch and applied with the owner at deploy.

## 10. Calls made in the design, to check

1. **Who "typed" a tag.** The server cannot see intent in a tool argument, so the rule is checked in
   code:
   - **The owner's:** a tag is the owner's when it, or one of its variants, appears in the owner's
     message, whether as a hashtag or as a whole word (case-insensitive).
   - **Mazkir's:** any other tag in a tool argument is Mazkir's.
   - **Why:** the agent cannot forge this, since the message text comes from the request, not from
     the model.
2. **System tags are listed, never asked about.** `habit`, `task`, `daily`, `goal` and `moc` mark
   what a file is. The seeding lists them, with `about: "system: …"`, and normalising passes them
   through. Habit and task creation never waits on a question.
3. **A task's or habit's category is a tag, under the same rule.** Task and habit cards have no
   category field: their category is the first tag after `habit`/`task`, as `taskbook` reads it
   now. So the §5 rule applies to it with no schema change:
   - a category the owner named is written and asked about;
   - one the agent chose on its own must be listed, or it is proposed.
   - **Correction to §5:** for cards there is no separate category field to keep an unlisted
     category in. For goals, which still have a `category` field, an unlisted category stays in
     that field alone.
4. **Block matching after `activity` retires.** "Same activity" (`fast_lane/matching.same_activity`,
   the habit matching in `fast_lane/habits.py`) compares a block's **stored** tags intersected with
   the matrix's activity keys, which is what the old `activity` value meant.
   - Inherited card tags never make two blocks "the same activity"; the shared card already has its
     own rule (cards spec §8.1).
   - Category tags never do either.
5. **Fast-lane hashtags:**
   - The tags stored are the hashtags as typed, normalised.
   - A parent is not stored next to its child, since the hierarchy covers it in search.
   - A prefix the extraction derives (`dev` out of `#dev-session`) is used for routing only, never
     stored.
   - `#dev-session` itself is an unknown tag the owner typed, so it is written and asked about,
     where "did you mean #dev" applies.
   - Routing (`KNOWLEDGE_TAGS`, `TODO_TAGS`) matches on normalised tags and stays in code.
6. **Where the time matrix is loaded:** the tag list's loader also loads `time-matrix.yaml` for the
   check in §4, the first time anything reads it, since nothing else loads the matrix yet.

## 11. Left to the builder

- Module layout (e.g. `services/tags.py` for the list, normalising and closeness, and
  `services/tag_search.py`).
- The closeness threshold for "did you mean", and how Hebrew prefixes are treated (reuse the card
  index's rules where they fit).
- The inline-tag regex edge cases (URLs with `#`, code blocks, headings). Reuse
  `fast_lane/contract.extract_hashtags` where it fits.
- The exact callback grammar and the routes' shape for the question line.
- The result cap and grouping format of `find_by_tag`.
- Whether the seed script's `about` drafts come from a model call or from fixed text (no model call
  is preferred).
