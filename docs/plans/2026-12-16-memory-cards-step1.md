# Memory Cards, Step 1: the Card Layer — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mazkir can hold person, group and activity cards in `memory/20-cards/`, load the right
ones into every agent turn by code, write them through one validated tool, and link ledger blocks
to them, so that a plan and a trip for the same activity are recognised as one.

**Architecture:** A new package, `src/services/cards/`, owns the card schema (`model.py`), an
in-memory index rebuilt from the vault when the folder changes (`index.py`), validated writes
(`store.py`) and per-message context selection (`context.py`). `AgentService` gets the index and
store. The index lines go into the cached static prefix, and the loaded cards go into the dynamic
tail. Ledger blocks carry `card: "[[Name]]"` in place of the unread `project` field. Fast-lane
matching and the trip writer treat a shared card as "the same activity".

**Tech Stack:** Python 3.14, FastAPI, `python-frontmatter`, pytest. No new dependencies.

**Spec:** `docs/specs/2026-12-16-memory-cards-design.md` (step 1 of §10; schema §6; relations §7;
ledger §8; loading §11; writing §13).

## Scope

In: spec §10 step 1, except the two items below.

Moved out of this plan:
- **Time tags (§7.1)** get their own plan. Retiring the block `activity` field touches about ten
  consumers (fast-lane matching and undo, the habit hook's tag, `create_event`/`update_event`,
  `/daily`, image generation). Nothing reads time tags until the weekly readout exists. It shares
  no code with the card layer.
- **Cards as location-guess context lines (§11, last bullet)** move to step 3, where place cards
  arrive. Without place cards, the trip trigger has nothing to load.

No existing kind moves: `20-habits/`, `40-tasks/` and `places.json` names are untouched.

## Global Constraints

- **The card folder is `20-cards/`** in the vault, with subfolders `activities/`, `places/`,
  `people/`, `groups/`. Files may also sit at its top (`Me.md`).
- **Categories:** `activity`, `place`, `person`, `group`. **Statuses:** `active`, `paused`,
  `done`, `retired`.
- **Core fields:** `type: card`, `category`, `name`, `aliases`, `status`, `belongs_to`, `tags`,
  `inferred`, `created`, `updated`.
- **Link fields** hold wikilinks (`"[[Name]]"` or a list of them): `belongs_to`, `place`, `with`,
  `member_of`, `home`, `people`.
- **File names are the card's title**, sanitised (§5 of the spec). They are not slugs.
- **No place cards in this plan.** `create_card` refuses `category: place` with the message "place
  cards arrive with the places migration".
- **Code chooses which cards load; the model never does.** The model writes cards only through
  the card tools (`create_card`, `update_card`, `delete_card`). A model may *add* cards to what
  loads, through the router's answer, only by naming a real card from a fixed list.
- **Coordinates never reach the vault, a model, a span or a log line.** Nothing in this plan reads
  coordinates.
- **Every tool returns `{ok, data|error, _items}`** via `src/services/tool_response.py`.
- **The code works with no `20-cards/` folder at all.** That covers tests and coding sessions.
- **Tests** run from `apps/vault-server`: `source venv/bin/activate && python -m pytest tests/<file> -q`.
  In a worktree, symlink `venv` from the main checkout first.
- **Commit after every task** with conventional prefixes, ending with the attribution line the
  session gives.

## Review Focus

These are the failure modes most likely to hit the owner that no task's main tests would catch.
Each one's test belongs to the task named in brackets.

1. **No `20-cards/` folder, or an empty one.** Startup, every turn and every tool work, and the
   prompt has no card sections at all, not even empty headings. [Task 2, Task 6]
2. **A card hand-edited in Obsidian while the server runs.** The next turn sees the edit with no
   restart. [Task 2]
3. **Bad YAML, a missing `name`, or an unknown `category`** in one card. That card is skipped and
   logged with its path, and every other card still loads. [Task 2]
4. **Two cards claiming the same alias.** `get` returns `None`; `update_card` refuses with
   `AMBIGUOUS_MATCH` and lists both; text matching loads both. [Task 2, Task 4]
5. **Hebrew names with a one-letter prefix** ("לדני", "ובלהקה") and short Latin names inside
   longer words ("Avi" in "aviation"). The first must match and the second must not. [Task 2]

---

### Task 1: Card model and schema

**Files:**
- Create: `apps/vault-server/src/services/cards/__init__.py`, `apps/vault-server/src/services/cards/model.py`
- Test: `apps/vault-server/tests/test_cards_model.py`

**Interfaces:**
- Produces:
  - `CATEGORIES: tuple[str, ...]`, `STATUSES: tuple[str, ...]`, `LINK_FIELDS: frozenset[str]`
  - `FOLDER_FOR: dict[str, str]`: `{"activity": "activities", "place": "places", "person": "people", "group": "groups"}`
  - `@dataclass(frozen=True) class Card`, with fields:
    - `path: str` (vault-relative), `name: str`, `category: str`, `status: str`;
    - `aliases: tuple[str, ...]`, `tags: tuple[str, ...]`;
    - `links: dict[str, tuple[str, ...]]`, mapping a link field to its target names, wikilink-stripped;
    - `meta: dict`, the whole frontmatter;
    - `body: str`.
  - `class CardError(Exception)`, with `.problems: list[str]`.
  - `validate_metadata(meta: dict, *, folder: str | None) -> list[str]`: empty means valid.
    `folder` is the card's subfolder name, or `None` at the top.
  - `parse_card(rel_path: str, meta: dict, body: str) -> Card`, which raises `CardError`.
  - `wikilink_targets(value) -> tuple[str, ...]`: `"[[X]]"`, `"[[X|label]]"`, a list of those, or
    a bare string `"X"` all give `("X",)`; `None` gives `()`.
  - `name_key(text: str) -> str`: casefold, collapse whitespace, strip it.
  - `card_filename(name: str) -> str`: the name with each of `/ \ : * ? " < > |` replaced by
    `-`, leading dots stripped, and `.md` appended.
  - `ACTIVITY_FIELDS: frozenset[str]` (`place`, `with`, `usually`, `state`, and the habit and
    task fields listed in spec §6.3), `PERSON_FIELDS`, `GROUP_FIELDS`, `PLACE_FIELDS`, all per
    spec §6.3.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_minimal_activity():
    card = parse_card("20-cards/activities/Band practice.md",
                      {"type": "card", "category": "activity", "name": "Band practice",
                       "status": "active", "aliases": ["rehearsal"], "tags": ["music"],
                       "with": ["[[The band]]"], "belongs_to": "[[Music]]"}, "Body.")
    assert card.name == "Band practice" and card.category == "activity"
    assert card.links["with"] == ("The band",) and card.links["belongs_to"] == ("Music",)
    assert card.aliases == ("rehearsal",) and card.tags == ("music",)

def test_validate_reports_each_problem():
    problems = validate_metadata({"type": "note", "category": "thing", "status": "gone"}, folder="people")
    assert any("type" in p for p in problems)
    assert any("category" in p for p in problems)
    assert any("name" in p for p in problems)
    assert any("status" in p for p in problems)

def test_category_must_match_folder():
    meta = {"type": "card", "category": "person", "name": "X", "status": "active"}
    assert validate_metadata(meta, folder="activities")
    assert validate_metadata(meta, folder="people") == []
    assert validate_metadata(meta, folder=None) == []      # top of 20-cards, e.g. Me.md

def test_habit_fields_only_on_activities():
    meta = {"type": "card", "category": "person", "name": "X", "status": "active", "streak": 3}
    assert any("streak" in p for p in validate_metadata(meta, folder="people"))

def test_wikilink_targets_forms():
    assert wikilink_targets("[[A]]") == ("A",)
    assert wikilink_targets(["[[A|alias]]", "[[B]]"]) == ("A", "B")
    assert wikilink_targets("A") == ("A",) and wikilink_targets(None) == ()

def test_card_filename_sanitises():
    assert card_filename("Work: day/night") == "Work- day-night.md"
    assert card_filename(".hidden") == "hidden.md"
```

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_cards_model.py -q`. Expected: an ImportError for `src.services.cards.model`.

- [ ] **Step 3: Implement `model.py`**

**Validation is strict about what code relies on and lenient about the rest:**
- **Strict:** `type`, `category`, `name`, `status`, list-typed `aliases`/`tags`/`inferred`, the
  category-to-folder match, and habit/task fields appearing only on activities.
- **Lenient:** unknown other keys pass, because a hand edit in Obsidian may add one. The card store
  is where strictness about unknown keys lives (Task 3).
- **A missing `status`** is a problem, not defaulted.

- [ ] **Step 4: Run the tests and check they pass**

Run: `python -m pytest tests/test_cards_model.py -q`. Expected: PASS.

- [ ] **Step 5: Commit** with `feat(cards): card model and schema validation`.

---

### Task 2: Card index

**Files:**
- Create: `apps/vault-server/src/services/cards/index.py`
- Test: `apps/vault-server/tests/test_cards_index.py`

**Interfaces:**
- Consumes: Task 1's `parse_card`, `CardError`, `name_key`, `Card`.
- Produces: `class CardIndex`, with:
  - `__init__(self, vault_path: Path, folder: str = "20-cards")`.
  - `refresh(self, force: bool = False) -> bool`: rescans when the signature (file count, newest
    mtime) under the folder has changed, or when forced. Returns whether it rebuilt. Every other
    method calls it first.
  - `problems: dict[str, list[str]]`: skipped cards by path. Each is logged at WARNING once per
    rebuild.
  - `all(self, include_retired: bool = False) -> list[Card]`.
  - `candidates(self, name: str) -> list[Card]`: every card whose name or alias has this
    `name_key`.
  - `get(self, name: str) -> Card | None`: exactly one candidate, else `None`.
  - `mentioned_in(self, text: str) -> list[Card]`: non-retired cards whose name or alias appears
    in the text, in order of first appearance, each once.
  - `belonging_to(self, name: str) -> list[Card]`: cards whose `belongs_to` names this card.
  - `linked_from(self, name: str) -> list[tuple[str, Card]]`: `(field, card)` for every link
    field naming this card.
  - `index_line(self, card: Card) -> str` and `index_lines(self) -> list[str]`.
  - `names(self) -> list[str]`: the names of non-retired cards, sorted (the router's list).
  - `suggestions(self, name: str, limit: int = 3) -> list[Card]`: the "did you mean" for a lookup
    that matched nothing. Cards whose name or alias has a `difflib.SequenceMatcher` ratio ≥ 0.75
    against `name`, compared on `name_key`, or equal after dropping a trailing "s" or "ing" from
    each word. Best first. Never used to pick a card, only to list them.

**Matching rules for `mentioned_in`:**
- **Whole words only:** `(?<!\w)` before and `(?!\w)` after the alias, case-insensitive, Unicode
  `\w`.
- **Hebrew prefixes:** an alias written in Hebrew letters may also be preceded by one or two of
  ו ה ב ל מ ש כ.
- **Overlaps:** the longer alias wins.
- **Short aliases:** an alias under 3 characters is never matched in free text.

**Index line format:** `<name> (<alias>, <alias>) · <category> · #<tag> #<tag>`. A part with
nothing to show is dropped along with its separator. Lines cover `active` and `paused` cards, sorted
by category and then name.

- [ ] **Step 1: Write the failing tests**

```python
def write_card(root, rel, meta, body=""):
    path = root / "20-cards" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(frontmatter.dumps(frontmatter.Post(body, **meta)))

def test_no_folder_is_empty(tmp_path):
    idx = CardIndex(tmp_path)
    assert idx.all() == [] and idx.index_lines() == [] and idx.mentioned_in("anything") == []

def test_get_by_alias_and_ambiguity(tmp_path):
    write_card(tmp_path, "people/Dani.md", {"type": "card", "category": "person", "name": "Dani",
               "status": "active", "aliases": ["דני", "LCD guy"]})
    write_card(tmp_path, "people/Robin.md", {"type": "card", "category": "person", "name": "Robin",
               "status": "active", "aliases": ["LCD guy"]})
    idx = CardIndex(tmp_path)
    assert idx.get("dani").name == "Dani" and idx.get("דני").name == "Dani"
    assert idx.get("LCD guy") is None and len(idx.candidates("lcd guy")) == 2

def test_mentions_whole_words_and_hebrew_prefix(tmp_path):
    write_card(tmp_path, "people/Avi.md", {"type": "card", "category": "person", "name": "Avi",
               "status": "active", "aliases": ["אבי"]})
    idx = CardIndex(tmp_path)
    assert [c.name for c in idx.mentioned_in("heading to Avi now")] == ["Avi"]
    assert idx.mentioned_in("aviation news") == []
    assert [c.name for c in idx.mentioned_in("נוסע לאבי")] == ["Avi"]

def test_malformed_card_is_skipped_not_fatal(tmp_path):
    write_card(tmp_path, "people/Good.md", {"type": "card", "category": "person", "name": "Good", "status": "active"})
    (tmp_path / "20-cards/people/Bad.md").write_text("---\nname: [unclosed\n---\n")
    idx = CardIndex(tmp_path)
    assert [c.name for c in idx.all()] == ["Good"]
    assert "20-cards/people/Bad.md" in idx.problems

def test_hand_edit_is_seen_without_restart(tmp_path):
    write_card(tmp_path, "people/Tal.md", {"type": "card", "category": "person", "name": "Tal", "status": "active"})
    idx = CardIndex(tmp_path)
    assert idx.get("Tal").aliases == ()
    time.sleep(0.01)
    write_card(tmp_path, "people/Tal.md", {"type": "card", "category": "person", "name": "Tal",
               "status": "active", "aliases": ["טל"]})
    assert idx.get("טל").name == "Tal"

def test_retired_leaves_index_but_resolves(tmp_path):
    write_card(tmp_path, "activities/Old job.md", {"type": "card", "category": "activity",
               "name": "Old job", "status": "retired"})
    idx = CardIndex(tmp_path)
    assert idx.index_lines() == [] and idx.mentioned_in("the old job") == []
    assert idx.get("Old job").status == "retired"

def test_suggestions_for_near_miss(tmp_path):
    write_card(tmp_path, "activities/Band practice.md", {"type": "card", "category": "activity",
               "name": "Band practice", "status": "active"})
    idx = CardIndex(tmp_path)
    assert idx.get("band practise") is None
    assert [c.name for c in idx.suggestions("band practise")] == ["Band practice"]
    assert idx.suggestions("dentist") == []

def test_index_line_and_reverse_links(tmp_path):
    write_card(tmp_path, "activities/Mazkir dev.md", {"type": "card", "category": "activity",
               "name": "Mazkir dev", "status": "active", "tags": ["dev", "personal"]})
    write_card(tmp_path, "activities/Image sending.md", {"type": "card", "category": "activity",
               "name": "Image sending", "status": "active", "belongs_to": "[[Mazkir dev]]"})
    idx = CardIndex(tmp_path)
    assert idx.index_line(idx.get("Mazkir dev")) == "Mazkir dev · activity · #dev #personal"
    assert [c.name for c in idx.belonging_to("Mazkir dev")] == ["Image sending"]
    assert idx.linked_from("Mazkir dev")[0][0] == "belongs_to"
```

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_cards_index.py -q`. Expected: an ImportError.

- [ ] **Step 3: Implement `CardIndex`.** Read files with `frontmatter.load`. A YAML error becomes
  a problem entry, never an exception out of the index.

- [ ] **Step 4: Run the tests and check they pass.** Expected: PASS.

- [ ] **Step 5: Commit** with `feat(cards): in-memory card index with alias matching`.

---

### Task 3: Card store (validated writes)

**Files:**
- Create: `apps/vault-server/src/services/cards/store.py`
- Test: `apps/vault-server/tests/test_cards_store.py`

**Interfaces:**
- Consumes: `VaultService.write_file(rel_path, metadata, content)` and
  `VaultService.read_file(rel_path) -> {"metadata", "content"}`; `CardIndex` (Task 2); Task 1's
  `validate_metadata`, `card_filename`, `FOLDER_FOR`.
- Produces:
  - `class CardWriteError(Exception)` with `.code: ErrorCode` and `.message: str`.
  - `class CardStore`, with:
    - `__init__(self, vault, index: CardIndex)`.
    - `create(self, category: str, name: str, fields: dict, body: str = "", *, today: date) -> Card`.
    - `update(self, name: str, *, set_fields: dict | None = None, unset: list[str] | None = None, append_body: str | None = None, history: str | None = None, today: date) -> Card`.
    - `rename(self, name: str, new_name: str, *, today: date) -> Card`.
    - `delete(self, name: str) -> str`: removes the card's file and returns its vault-relative
      path. It raises the same not-found and ambiguous errors as `update`. Links to the card are
      left as they are: the tool's preview reports them first (Task 4).

**Rules:**
- **Allowed fields:** `fields` and `set_fields` may only use the core fields plus that category's
  field set from Task 1. Anything else raises `SCHEMA_INVALID`, naming the field. `type`, `path`,
  `created` and `updated` are always the store's.
- **`create`:**
  - writes `20-cards/<FOLDER_FOR[category]>/<card_filename(name)>` with `type: card` and
    `status: active` unless given, plus `created` and `updated` set to `today`;
  - raises `STATE_CONFLICT` if the name, or any new alias, already resolves to another card, or
    the file exists;
  - raises `SCHEMA_INVALID` for `category: place`, with the message "place cards arrive with the
    places migration".
- **`update`, `rename` and `delete`:** an unknown name raises `PATH_NOT_FOUND`, and the message
  ends with "Did you mean: <names>?" from `index.suggestions` when there are any. More than one
  match raises `AMBIGUOUS_MATCH`, listing the candidates' names.
- **Link fields** are normalised to wikilinks on write: `"X"` becomes `"[[X]]"`, and a list
  becomes a list of wikilinks.
- **When `set_fields` touches a field listed in `inferred`, that field leaves `inferred`.** An
  owner statement replaces a guess (spec §6.1 rule 3). The caller sets `inferred` explicitly only
  when it writes a guess.
- **`history`** appends `- <today>: <text>` under `## History` (creating the section at the end of
  the body). **`append_body`** goes before `## History` when that section exists, else at the end.
- **`rename`** moves the file to the new title, adds the old name to `aliases`, and sets `name`.
  It raises `STATE_CONFLICT` if the target exists. Ledger `card:` links written before keep
  resolving through the alias.
- **After every write:** `index.refresh(force=True)`, and the new `Card` is returned.

- [ ] **Step 1: Write the failing tests**
  - `test_create_writes_title_named_file` asserts the path `20-cards/people/Dani.md`, that
    `created == updated == today`, and `type: card`.
  - `test_create_rejects_unknown_field` asserts a `SCHEMA_INVALID` code whose message names the field.
  - `test_create_rejects_place_category` asserts the exact message above.
  - `test_create_rejects_taken_alias` asserts `STATE_CONFLICT`.
  - `test_update_owner_value_clears_inferred`: a card with `inferred: ["usually"]`, updated with
    `set_fields={"usually": {...}}`, ends with `inferred == []`.
  - `test_history_appends_dated_line` asserts `"## History\n- 2026-12-19: moved studio"` is in the body.
  - `test_rename_keeps_old_name_as_alias` asserts the old file is gone, the new file exists, and
    `index.get(old).name == new`.
  - `test_update_ambiguous_lists_candidates` asserts `AMBIGUOUS_MATCH` with both names in the message.
  - `test_link_fields_normalised` asserts `with="Dani"` is stored as `["[[Dani]]"]`.
  - `test_delete_removes_file_and_index_entry` asserts `index.get(name) is None` afterwards.
  - `test_not_found_message_lists_suggestions` asserts that `update("Band practise", …)` raises
    `PATH_NOT_FOUND` with "Band practice" in the message.

- [ ] **Step 2: Run the tests and check they fail.** Expected: an ImportError.
- [ ] **Step 3: Implement `CardStore`.**
- [ ] **Step 4: Run the tests and check they pass.**
- [ ] **Step 5: Commit** with `feat(cards): validated card writes`.

---

### Task 4: The card tools, and wiring

**Files:**
- Create: `apps/vault-server/src/services/tool_handlers/cards.py`
- Modify:
  - `apps/vault-server/src/services/agent_service.py`: `__init__` (new kwargs), `_register_tools`
    (four tools; the `save_knowledge` description), `_register_destructive_previews` (the
    `delete_card` preview);
  - `apps/vault-server/src/main.py`: build the index and store after `memory.initialize()`, and
    pass them to `AgentService`.
- Test: `apps/vault-server/tests/test_cards_tools.py`, and a registration assertion in
  `tests/test_agent_service.py::TestToolRegistry`.

**Interfaces:**
- Consumes: `CardIndex`, `CardStore`, `CardWriteError`; Task 5's `card_facts` (read_card shows
  derived facts; until Task 5 lands, it omits them).
- Produces:
  - `AgentService.__init__(…, cards: CardIndex | None = None, card_store: CardStore | None = None)`,
    stored as `self.cards` and `self.card_store`.
  - Handlers in `tool_handlers/cards.py`, each returning the `{ok, data|error, _items}` shape.
    `CardWriteError` maps to `err(e.code, e.message)`.

| Tool | Risk | Handler | `params` | Success data |
|---|---|---|---|---|
| `read_card` | safe | `read_card(index, events, vault, params, today)` | `name` | `{name, category, status, path, fields, body, guessed, belongs_to, belonging, linked_from, facts}` |
| `create_card` | write | `create_card(store, params, today)` | `category`, `name`, `fields`, `body`, `_confidence`, `_reasoning` | `{name, path}` |
| `update_card` | write | `update_card(store, params, today)` | `name`, `fields`, `unset`, `body`, `history`, `new_name`, `_confidence`, `_reasoning` | `{name, path, changed: [field, …]}` |
| `delete_card` | destructive | `delete_card(store, params)` | `name`, `_confidence`, `_reasoning` | `{name, path}` |

  - **`read_card` data:**
    - `fields` is the frontmatter minus `type`;
    - `guessed` is the `inferred` list;
    - `belongs_to` is the parent's index line, or `None`;
    - `belonging` lists the names of active cards that belong to it;
    - `linked_from` is `[{field, name}]`;
    - `facts` is Task 5's `CardFacts` as a dict.
  - **`update_card`** renames when `new_name` is given (after any field changes); a `status`
    change is just a field.
  - **Each write returns `_items=[path]`.**
  - **The `delete_card` preview:** `Would delete card: **<name>** (<category>)`. When something
    links to it, the preview adds `Still linked from: <n> ledger blocks, <cards>. Those links will
    point at nothing; retiring keeps them working.` The ledger count comes from Task 5's facts
    scan once it exists, and is left out before that.
  - **All four tools are absent from the registry when `self.cards is None`.** The registry can
    then be built by a constructor without cards, as in `tests/test_agent_service.py`'s fixture.

**Tool descriptions.** Exact text, because the model reads it:
- `read_card`: "Read a memory card: what Mazkir knows about a person, group or activity, with its
  links and what the ledger shows (last seen, next plans, open todos). Cards already loaded for
  this message are in the system prompt; use this for any other card."
- `create_card`: "Create a memory card for a person, group or activity Mazkir should remember. Put
  a field in `inferred` only when you worked it out yourself rather than heard it."
- `update_card`: "Change a memory card: fields, body text, status, or its name (`new_name`; the old
  name stays as an alias). When a fact changes, also pass `history` (\"moved studio\") so the old
  value is kept with its date. To retire a card nobody needs any more, set `status: retired`."
- `delete_card`: "Delete a memory card. Only for a card created by mistake: for anything that was
  real, set `status: retired` with update_card instead, which keeps links to it working."
- Append to `save_knowledge`'s description: " Not for facts about a person, group or activity:
  those go on a memory card (create_card or update_card)."

- [ ] **Step 1: Write the failing tests**
  - `test_read_card_unknown_is_path_not_found_with_suggestion`.
  - `test_read_card_returns_links_and_guessed`, built from a real `CardIndex` on `tmp_path`.
  - `test_create_then_update_roundtrip`.
  - `test_update_ambiguous_maps_to_error_code` asserts `result["error"]["code"] == "AMBIGUOUS_MATCH"`.
  - `test_update_rename_keeps_alias`.
  - `test_delete_card_removes_card`.
  - `test_delete_card_is_destructive_with_preview` asserts the risk is `destructive`, and that
    `render_preview("delete_card", {"name": "X"}, agent)` starts with "Would delete card".
  - `test_tools_absent_without_cards(agent)` asserts none of the four names are in `agent.tools`.
  - `test_tools_registered_with_cards` asserts the risks `safe`, `write`, `write` and
    `destructive`, using an `AgentService` built with `cards=CardIndex(tmp_path)`.

- [ ] **Step 2: Run the tests and check they fail.**
- [ ] **Step 3: Implement the handlers, the registration, the preview and the `main.py` wiring.**
  Build `CardIndex(settings.vault_path)` and `CardStore(vault, cards)` in the lifespan beside
  `memory`, and pass them to `AgentService`. Keep a module-level `cards` with a `get_cards()`
  accessor, like `get_memory()`.
- [ ] **Step 4: Run the tests and check they pass, then the whole server suite.** Run:
  `python -m pytest tests/ -q`. Expected: no new failures.
- [ ] **Step 5: Commit** with `feat(cards): read, create, update and delete card tools`.

---

### Task 5: The `card:` link on ledger blocks, and derived facts

**Files:**
- Modify:
  - `apps/vault-server/src/services/events_service.py:68-73`: in `FAST_FIELDS`, replace
    `"project"` with `"card"`;
  - `apps/vault-server/src/services/fast_lane/actions.py`: `_fields` and `PlanInputs`;
  - `apps/vault-server/src/services/fast_lane/turn.py`: `FastDeps` and the `PlanInputs(...)` call;
  - `apps/vault-server/src/services/agent_service.py`: the `create_event` and `update_event`
    schemas and handlers.
- Create: `apps/vault-server/src/services/cards/facts.py`
- Test: `apps/vault-server/tests/test_cards_facts.py`, `apps/vault-server/tests/test_fast_lane_cards.py`

**Interfaces:**
- Consumes: `CardIndex.get`.
- Produces:
  - `card_ref(index: CardIndex | None, *names: str | None) -> str | None`: the first name that
    resolves through `index.get` becomes `"[[<card.name>]]"`, else `None`.
  - `block_card(index: CardIndex | None, block: dict) -> Card | None`: resolves a block's `card`
    value through `wikilink_targets` and then `index.get`, so a renamed card still resolves.
  - `PlanInputs.cards: CardIndex | None = None` and `FastDeps.cards: CardIndex | None = None`.
  - `_fields` writes `"card": card_ref(inputs.cards, c.project, c.name)` in place of `"project"`.
  - `create_event` and `update_event` take an optional `card` (a card name). The handler stores
    `card_ref(self.cards, params["card"])`, and an unresolvable name returns `PATH_NOT_FOUND`
    ("no card named …; create it with create_card first"). An `update_event` with `card: null`
    removes the link.
  - `@dataclass(frozen=True) class CardFacts`: `last_seen: str | None`,
    `next_plans: tuple[str, ...]`, `open_todos: tuple[str, ...]`, `time_spent_30d_min: int`.
  - `card_facts(card: Card, index: CardIndex, events, vault, today: date) -> CardFacts`:
    - **ledger window:** 60 days back and 60 ahead, matching blocks with
      `block_card(index, b) == card`;
    - **`last_seen`:** the latest date ≤ today with a non-dismissed, non-plan block;
    - **`next_plans`:** up to 5 dates ≥ today of plan or proposed blocks, each written
      `YYYY-MM-DD`, with ` (unsure)` added when the block's name or note says "unsure";
    - **`time_spent_30d_min`:** minutes of complete, non-dismissed blocks over the last 30 days;
    - **`open_todos`:** unchecked todos (`parse_all_todos`) in the last 14 daily notes whose text
      contains `[[<card.name>]]` or `[[<alias>]]`, up to 5, newest first.

    A missing events file or daily note is skipped.
  - `read_card` (Task 4) now fills `facts` from `card_facts`.

- [ ] **Step 1: Write the failing tests**
  - `test_read_card_includes_facts`: extends Task 4's read test with one past block linked to the card.
  - `test_fast_lane_block_gets_card_from_project_or_name`: with an index holding "Work with Dani",
    a clause named "Work with Dani" plans a step whose `_fast.fields.card == "[[Work with Dani]]"`,
    and no `project` key is left.
  - `test_unknown_name_gets_no_card`.
  - `test_create_event_with_unknown_card_is_path_not_found`.
  - `test_facts_last_seen_next_plans_and_todos`: three event files, past, today and future, plus
    two daily notes. Asserts each `CardFacts` field.
  - `test_renamed_card_still_owns_old_links`: a block with `card: "[[Old]]"` and a card renamed so
    `Old` is an alias, so `block_card` returns it.

- [ ] **Step 2: Run the tests and check they fail.**
- [ ] **Step 3: Implement.** Before the change, run
  `grep -rn '"project"' src/` and check `FAST_FIELDS` and `_fields` are its only writers. The live
  ledger has no `project` values (checked 2026-12-06: none of 610 blocks), so nothing needs migrating.
- [ ] **Step 4: Run the tests and check they pass, then `tests/test_fast_lane*` and `tests/test_events*`.**
- [ ] **Step 5: Commit** with `feat(cards): card links on ledger blocks and derived facts`.

---

### Task 6: Matching by card (fast lane and trips)

**Files:**
- Modify:
  - `apps/vault-server/src/services/fast_lane/matching.py`: `same_activity`, `match_record`, and
    their caller in `actions.py`;
  - `apps/vault-server/src/services/location/writer.py`: `BlockSpec`, `_user_blocks`, `_match`,
    `apply_blocks`, and the `_create` fields;
  - `apps/vault-server/src/services/location/pipeline.py`: `TripDeps`, and the call at line 332.
- Test: `apps/vault-server/tests/test_fast_lane_cards.py` (extend), `apps/vault-server/tests/test_location_writer_cards.py`

**Interfaces:**
- Consumes: `card_ref`, `block_card` (Task 5).
- Produces:
  - `same_activity(name, tags, block, card: str | None = None) -> bool`: also true when `card`
    and the block's card resolve to the same card.
  - `match_record(…, card: str | None = None)`. With an end or start, a plan or proposal of the
    same card that has **no start time** on a candidate day is matched `confirm` before the
    existing rules.
  - `BlockSpec.card: str | None = None`. `apply_blocks(…, cards: CardIndex | None = None)` sets
    each spec's card with `card_ref(cards, spec.name)` before matching, and `_create` writes it in
    `_fast.fields`.
  - `_user_blocks` also returns proposed blocks, but only those whose card equals one of the
    specs' cards.
  - `_match` pairs a spec with a user block of the same card when the block is a plan (writer
    `_is_plan`) or proposed, on the spec's day, and either untimed or within `SAME_PLAN_WINDOW`
    (2 h) of the spec's start. Score `0.75`, so a real overlap ≥ 0.5 plus nearness still wins
    ties as today.
  - `TripDeps.cards: CardIndex | None = None`.

- [ ] **Step 1: Write the failing tests**
  - `test_trip_confirms_untimed_booked_plan_of_same_card`: an untimed proposed plan
    `{"name": "Work with Dani", "card": "[[Work with Dani]]", "proposed": True, "intent": "plan"}`
    on the trip's day, and a trip named "LCD setup" whose spec resolves to the same card through an
    alias. Asserts the trip merged into that block rather than creating one.
  - `test_trip_does_not_take_plan_of_other_card`.
  - `test_trip_without_cards_behaves_as_before`: `cards=None` gives the same result as the
    existing writer tests.
  - `test_fast_lane_record_confirms_untimed_plan_by_card`: "Finished at Dani's job at 04:00" with
    a clause named "Work with Dani" gives a `confirm` on the untimed plan.
  - `test_names_differ_but_card_same_counts_as_same_activity`.

- [ ] **Step 2: Run the tests and check they fail.**
- [ ] **Step 3: Implement.** Wire `cards` into `FastDeps`/`TripDeps` where `main.py` and
  `location/runtime.py` build them.
- [ ] **Step 4: Run the tests and check they pass, then `tests/test_location*` and `tests/test_fast_lane*`.** Expected: no regressions.
- [ ] **Step 5: Commit** with `feat(cards): a shared card makes a plan and a trip the same activity`.

---

### Task 7: Loading cards into every turn

**Files:**
- Create: `apps/vault-server/src/services/cards/context.py`
- Modify:
  - `apps/vault-server/src/services/memory_service.py`: `ConversationContext` gains `cards: str = ""`;
  - `apps/vault-server/src/services/agent_service.py`: the turn method that calls
    `assemble_context` (around line 1572), `_build_static_prefix`, `_build_system_prompt`.
- Test: `apps/vault-server/tests/test_cards_context.py`, plus one prompt test in `tests/test_agent_service.py`.

**Interfaces:**
- Consumes: `CardIndex`, `card_facts`, `block_card`.
- Produces:
  - `triggered_cards(index: CardIndex, events, *, text: str, reply_text: str | None, now: datetime, limit: int = 5) -> list[Card]`.
    Triggers, in this order, deduplicated and capped at `limit`:
    1. `mentioned_in(text)`, then `mentioned_in(reply_text)`;
    2. `event_id (\S+) on (\d{4}-\d{2}-\d{2})` in `reply_text` (the bot's edit-view reply note):
       that block's card;
    3. activity cards whose `usually.days` (3-letter lowercase weekday names) holds today's
       weekday and whose `usually.time` (`"HH:MM-HH:MM"`) contains `now`.
  - `render_card(card: Card, index: CardIndex, facts: CardFacts) -> str`. A `### <name> (<category>)`
    heading, then:
    - one `key: value` line per frontmatter field except `type`, `name`, `category`, `created`,
      `updated` and `inferred`;
    - `guessed by Mazkir: <fields>` when `inferred` is non-empty;
    - `belongs to: <parent's index line>`;
    - `open tasks here: <names>`;
    - `linked from: <field> ← <name>, …`;
    - one line for each non-empty fact;
    - the body, cut at 800 characters with ` …`.
  - `card_section(index, events, vault, *, text, reply_text, now) -> str`: the rendered cards
    joined by blank lines, or `""` when none. It never raises: an exception is logged and gives `""`.
  - `_build_static_prefix` appends:
    - `## Memory cards`;
    - the line "Cards are what Mazkir remembers about the owner. Fields listed as guessed are
      Mazkir's guesses; anything the owner says replaces them. Use read_card for a card not loaded
      below, create_card or update_card to change what Mazkir remembers.";
    - the index lines.

    It appends this only when `self.cards` has at least one line.
  - `_build_system_prompt` appends `## Memory cards loaded for this message` and
    `context.cards`, only when non-empty.
  - The turn method sets `context = dataclasses.replace(context, cards=card_section(...))`, with
    `reply_text = (reply_to or {}).get("text")`, before the prompt is built. It does nothing when
    `self.cards is None`.

- [ ] **Step 1: Write the failing tests**
  - `test_mention_and_reply_block_and_usually_window`: one card per trigger, all found.
  - `test_cap_and_dedupe`: a name in both text and reply text loads once, and at most 5 load.
  - `test_render_marks_guesses_and_cuts_body`.
  - `test_empty_index_gives_no_prompt_sections`: with no cards, neither `## Memory cards` heading
    is in the static prefix or the system prompt.
  - `test_section_failure_is_silent`: an events double whose `get_events` raises still gives a
    system prompt, without facts.

- [ ] **Step 2: Run the tests and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests and check they pass, then the whole server suite.**
- [ ] **Step 5: Commit** with `feat(cards): code-chosen cards in every turn's context`.

---

### Task 8: The router adds cards

**Files:**
- Modify:
  - `apps/vault-server/src/services/claude_service.py`: `create_router_choice`;
  - `apps/vault-server/src/services/router_service.py`: `RouterDecision` and `RouterService.pick`;
  - `apps/vault-server/src/services/skill_executor.py`: after the decision, before the first hop;
  - `apps/vault-server/src/services/agent_service.py`: pass the index and a card-adding callback
    to `SkillExecutor`.
- Test: `apps/vault-server/tests/test_router_cards.py`

**Interfaces:**
- Consumes: `CardIndex.names()`, `CardIndex.index_lines()`, `CardIndex.get` (Task 2);
  `render_card`, `card_facts` (Tasks 5 and 7).
- Produces:
  - `create_router_choice(user_msg, recent_messages, skill_catalog, card_lines: list[str] | None = None, card_names: list[str] | None = None) -> dict`.
    - With `card_names`, the system prompt gains `Memory cards (pick up to 3 the message is
      about, directly or indirectly, or none):` plus the card lines.
    - The schema gains `"cards": {"type": "array", "items": {"type": "string", "enum": card_names}}`,
      which joins `required`.
    - `max_tokens` becomes 192.
    - Without `card_names` (or with an empty list), the schema and prompt are exactly as today.
  - `RouterDecision.cards: tuple[str, ...] = ()`. `RouterService.pick(…, cards: CardIndex | None = None)`
    passes `card_lines=cards.index_lines()` and `card_names=cards.names()`. It keeps the first 3
    names that still resolve with `cards.get`, and records them on the `router.pick` span as
    `router.cards`.
  - `SkillExecutor(…, add_cards: Callable[[Any, Sequence[str]], Any] | None = None)`. After the
    decision, when `decision.cards` is non-empty and `add_cards` is set, it runs
    `context = add_cards(context, decision.cards)` before the first hop's system prompt is built.
  - `AgentService._add_router_cards(context, names) -> ConversationContext` renders the named
    cards that code's triggers did not already load, appends them to `context.cards`, and returns
    the new context. It never raises: a failure leaves the context unchanged.

- [ ] **Step 1: Write the failing tests**
  - `test_router_schema_has_card_enum_only_when_cards_exist`: a fake `client.messages.create`
    captures `output_config`. The `cards` enum is present with names, absent without.
  - `test_router_drops_unknown_and_caps_at_three`: the fake answers 4 names, one stale. 3
    resolving names come back.
  - `test_router_failure_still_falls_back_without_cards`: the existing fallback behaviour is
    unchanged, and `cards == ()`.
  - `test_executor_adds_router_cards_once`: a card loaded by a trigger and also picked by the
    router appears once in the system prompt.
  - `test_fast_lane_chosen_skill_skips_router_cards`: with `skill="time-management"` passed in,
    `router.pick` is not called and only trigger cards load.

- [ ] **Step 2: Run the tests and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests and check they pass, then `tests/test_router*` and `tests/test_skill*`.**
- [ ] **Step 5: Commit** with `feat(cards): the router adds cards the message is about`.

---

### Task 9: Seeding script

**Files:**
- Create: `apps/vault-server/scripts/cards_bootstrap.py`
- Test: `apps/vault-server/tests/test_cards_bootstrap.py`

**Interfaces:**
- Consumes: `CardStore.create`, `CardIndex`.
- Produces:
  - **CLI:** `python scripts/cards_bootstrap.py [--write]`. By default it prints candidates and
    writes nothing.
  - **`candidates(vault_path: Path, events_path: Path) -> list[Candidate]`**, where `Candidate` is
    `(category: str, name: str, evidence: list[str])`. Sources:
    - knowledge notes under `60-knowledge/notes/` tagged `people`, `person` or `contacts` become
      person candidates, with the note's path as evidence;
    - ledger block names of the form `with <Name>` or `<Name>'s place`, where `<Name>` is
      capitalised and seen on ≥ 3 distinct days, become person candidates, with the dates as
      evidence;
    - names already resolving in the index are excluded.
  - **`--write`** does two things:
    - creates `20-cards/Me.md` if absent, as `{category: person, name: Me, status: active}`;
    - creates each candidate card with `inferred: ["name"]` and body `Seeded from: <evidence>`.

    The owner then edits or deletes these. They are proposals in file form, like
    `fast_lane_bootstrap_places.py`.

- [ ] **Step 1: Write the failing tests**
  - `test_candidates_from_notes_and_ledger`.
  - `test_existing_card_not_proposed`.
  - `test_dry_run_writes_nothing`.
  - `test_write_creates_me_once`.

- [ ] **Step 2: Run the tests and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests and check they pass.**
- [ ] **Step 5: Commit** with `feat(cards): seeding script for Me and people candidates`.

---

### Task 10: Documentation and vault

**Files:**
- Modify (repo): `CLAUDE.md`. Add a memory-cards architecture bullet, the four card tools in the
  tool list and risk levels, the tool count (41 → 45), `20-cards/` in the structure tree, and
  `scripts/cards_bootstrap.py` in Quick Commands.
- Modify (vault, on the host, a separate repo): `memory/AGENTS.md` (the card schema, from spec
  §6) and the skill files in `memory/00-system/skills/`:
  - `read_card` goes in every skill's `tools:`;
  - `create_card` and `update_card` go in `knowledge-management`, `time-management` and `mazkir`;
  - `delete_card` goes in `knowledge-management` and `mazkir`;
  - the knowledge-management prompt says facts about people, groups and activities go to cards.

- [ ] **Step 1:** Run `python -m pytest tests/ -q` from `apps/vault-server`, and
  `npx vitest run` in `apps/telegram-bot`. Expected: both green.
- [ ] **Step 2:** Edit `CLAUDE.md` and commit with `docs: memory cards step 1`.
- [ ] **Step 3:** Edit the vault files and check the server's startup skill validation reports no
  unknown tools (`skill_registry.validate`). Commit in the vault repo with
  `skills: card tools`.
- [ ] **Step 4:** Run `python scripts/cards_bootstrap.py`. The owner reviews the output before any `--write`.
