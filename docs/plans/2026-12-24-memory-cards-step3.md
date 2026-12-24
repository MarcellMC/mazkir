# Memory cards, step 3: places — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A place's name and aliases live on a place card in the vault. `data/places.json` keeps only the
technical fields (id, kind, coordinates, radius, map id). Naming a place creates its card, and a trip stop
at a place brings that card into context.

**Architecture:**
- **One choke point for reads:** every reader already goes through `fast_lane.places.load_places`. With a
  card index attached at startup (`places.attach_cards`), it takes `name` and `aliases` from the place
  card whose `place_id` is the entry's `id`. The other fields still come from the JSON.
- **Writers create and edit cards** through one module, `cards/place_cards.py`: `add_place`,
  `learn_place`, `set_home`, `edit_place` and undo.
- **The rest:** a migration script moves the existing names, and two context hooks load place cards: one
  for the agent's turn, one for the trip guesser.

**Tech Stack:** Python 3.13, FastAPI, pytest; the card layer from steps 1 and 4 (`services/cards/`).

**Spec:** `docs/specs/2026-12-16-memory-cards-design.md` — §4 (what is not a card: pause spots), §5
(layout: `20-cards/places/`), §6 (place fields `place_id`, `people`), §10 step 3, §11 (a trip stop at a
place loads the place card, the activities usually there and their people).

## Global Constraints

- **Coordinates never enter the vault, a model, a span or a log line.** A place card holds `place_id`,
  never `lat`/`lng`/`radius_m`/`osm`.
- **The public repo holds no personal names, place names or coordinates.** Tests use made-up places
  ("Corner Café", "Dog park", "Sports club").
- **Each step works with an empty `memory/`.** With no card index attached, `load_places` behaves
  exactly as today.
- **Names are unique across all cards** (names and aliases, every category): the store already enforces
  this.
- **The JSON keeps id, kind, coordinates, radius and map id.** `home` gets a card. Pause spots
  (`kind: "pause"`) get none.
- **A JSON entry is never deleted because its card is missing.** It is only left unnamed.
- **`place_id` belongs to Mazkir.** The agent's `create_card`/`update_card` cannot set or change it.

## Review Focus

1. **The server restarts on the new code before the migration has run.** Every place still has the name
   the JSON gives it, and nothing is renamed or lost. Pinned by Task 2's
   `test_entry_without_a_card_keeps_its_json_name`.
2. **A name a non-place card already holds** (a person card "Sam", then the owner names a stop "Sam"):
   - the place is still learned and matchable by that name, kept in the JSON;
   - a warning is logged;
   - nothing raises.

   Pinned by Task 2's `test_learn_place_keeps_the_name_in_json_when_a_card_holds_it`.
3. **The owner deletes or retires a place card in Obsidian:**
   - the entry reads as unnamed and is never matched by name;
   - its coordinates stay in the JSON;
   - a new card with the same `place_id` links it again.

   Pinned by Task 2's `test_orphaned_entry_is_unnamed_and_relinks`.
4. **A place card the owner made by hand, with no `place_id`** is a known place by name. Its first visit
   (`learn_place`) gives it a JSON entry and writes the `place_id` onto the card. Pinned by Task 2's
   `test_hand_made_place_card_is_known_and_learns_coordinates`.
5. **Undoing a trip edit that named a new place** removes the JSON entry and the card that edit created,
   and leaves an older card with the same name alone. Pinned by Task 3's
   `test_undo_drops_the_created_place_card_only`.

---

### Task 1: Place cards in the card layer

**Files:**
- Modify: `apps/vault-server/src/services/cards/store.py` (lift `NO_PLACE_CARDS`; `place_id` settable only
  through the new `system_fields` argument)
- Modify: `apps/vault-server/src/services/cards/index.py` (lookups by `place_id`)
- Modify: `apps/vault-server/src/services/tool_handlers/cards.py` (the agent cannot set `place_id`)
- Test: `apps/vault-server/tests/test_cards_store.py`, `tests/test_cards_index.py`, `tests/test_card_tools.py`
  (or the existing card tool test file)

**Interfaces:**
- Produces:
  - `CardStore.create(category, name, fields, body="", *, today, system_fields: dict | None = None) -> Card`:
    - `category="place"` is allowed;
    - `system_fields` may carry `place_id` (str) and is merged after validation;
    - `place_id` in `fields` is refused with `SCHEMA_INVALID` "place_id is managed by Mazkir".
  - `CardStore.update(..., system_fields: dict | None = None)`: the same rule for updates.
  - `CardIndex.place_card(place_id: str) -> Card | None`: the active or paused place card with that
    `place_id`. When several match, the first by path wins and the rest are logged.
  - `CardIndex.place_cards() -> list[Card]`: active and paused place cards, with or without a `place_id`.
- A place card file is `20-cards/places/<Title>.md`, with frontmatter `type: card`, `category: place`,
  `name`, `aliases`, `status`, `place_id`, optional `people`, and the body `# <Title>\n`.

- [ ] **Step 1: Write the failing tests:**
  - `test_store_creates_a_place_card_with_system_place_id`: the file lands in `20-cards/places/`,
    `meta["place_id"] == "corner-cafe"`, and no `lat` appears anywhere in the file.
  - `test_store_refuses_place_id_from_fields`: `create("place", "X", {"place_id": "x"}, today=…)` and
    `update("X", set_fields={"place_id": "y"}, today=…)` both raise `SCHEMA_INVALID`.
  - `test_index_finds_place_card_by_place_id`:
    - `place_card("corner-cafe")` returns the card;
    - a retired card with the same `place_id` is not returned;
    - `place_cards()` includes a hand-made place card with no `place_id`.
  - `test_create_card_tool_cannot_set_place_id`: the agent's `create_card`/`update_card` with `place_id`
    returns `ok: False` with `SCHEMA_INVALID`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.** Delete `NO_PLACE_CARDS` and its test. `place_id` leaves `_CATEGORY_FIELDS["place"]`
  for callers and is accepted only through `system_fields`.
- [ ] **Step 4: Run the card tests:** `python -m pytest tests/ -q -k card`.
- [ ] **Step 5: Commit** with `feat(cards): place cards, with place_id kept by Mazkir`.

---

### Task 2: Place names come from cards

**Files:**
- Create: `apps/vault-server/src/services/cards/place_cards.py`
- Modify: `apps/vault-server/src/services/fast_lane/places.py`
- Modify: `apps/vault-server/src/main.py` (attach at startup, after the card store is built)
- Test: `apps/vault-server/tests/test_place_cards.py`

**Interfaces:**
- Consumes: Task 1's `system_fields`, `place_card`, `place_cards`.
- Produces, in `fast_lane/places.py`:
  - `attach_cards(index: CardIndex, store: CardStore, today: Callable[[], date]) -> None`;
  - `detach_cards() -> None` (for tests);
  - `cards_attached() -> bool`.
  - **`load_places(path) -> list[Place]`, with cards attached** (unchanged otherwise):
    - an entry whose card is `place_card(entry.id)` takes `name` and `aliases` from the card;
    - a `pause` entry keeps its JSON name;
    - `home` with no card is named "Home";
    - any other entry with no card keeps its JSON `name` if it has one (before the migration); if it has
      none it is an **orphan**, left out of the result and logged once per id;
    - each active place card with no `place_id`, or with a `place_id` matching no entry, is added as
      `Place(id=<slug of its name>, name, aliases)` with no coordinates.
  - **`save_places(path, places)`, with cards attached,** writes `name`/`aliases` only for entries with no
    card. The `id`, `kind`, `lat`, `lng`, `radius_m` and `osm` fields are always written.
  - **`add_place`, `learn_place`, `set_home`** keep their signatures and return values. With cards
    attached, a new named place gets a card via `place_cards.ensure_card`. `learn_place` on a hand-made
    card with no entry creates the entry, using the card's slug as its id, and writes `place_id` onto the
    card.
- Produces, in `cards/place_cards.py` (all no-ops returning `None` when cards are not attached):
  - `ensure_card(name: str, place_id: str) -> Card | None`:
    - creates the place card, or links an existing place card of that name with no `place_id`;
    - returns `None` and logs a WARNING when a non-place card holds the name;
    - then the caller keeps the name in the JSON.
  - `rename(place_id: str, new_name: str) -> None` uses `CardStore.rename`, which keeps the old name as an
    alias.
  - `add_alias(place_id: str, alias: str) -> None`.
  - `retire(place_id: str) -> None` sets `status: retired` with a History line.
  - `delete_created(place_id: str) -> None` deletes the card, for undo.

- [ ] **Step 1: Write the failing tests** (a tmp vault, `attach_cards` in a fixture, `detach_cards` in its
  teardown):
  - `test_names_come_from_the_card`: the entry is `{"id": "corner-cafe", "lat":…}` and the card is
    "Corner Café" with alias "the café"; `load_places` gives that name and alias, and
    `match_place("at the café", …)` finds it.
  - `test_entry_without_a_card_keeps_its_json_name`: before the migration, the JSON entry has a name and no
    card exists; the name reads as before, and a `learn_place` on another place does not strip it.
  - `test_orphaned_entry_is_unnamed_and_relinks`:
    - after the card is deleted (or retired), `load_places` omits the entry and the JSON still holds its
      coordinates;
    - a new card with that `place_id` brings it back.
  - `test_hand_made_place_card_is_known_and_learns_coordinates`: a card with no `place_id` is matched by
    name; `learn_place(name, lat, lng, 20)` creates entry `<slug>` and writes `place_id: <slug>` onto the
    card.
  - `test_learn_place_creates_a_card_and_no_name_in_json`: a new name creates
    `20-cards/places/<Name>.md`, and the JSON entry has no `name` key.
  - `test_learn_place_keeps_the_name_in_json_when_a_card_holds_it`: a person card "Sam" exists;
    `learn_place("Sam", …)` writes the entry with `name: "Sam"`, no place card, and a logged warning.
  - `test_set_home_gets_a_home_card_once`: a second `set_home` does not create a second card.
  - `test_pause_spots_get_no_card`.
  - `test_without_cards_attached_nothing_changes`: the existing `test_fast_lane_places*`/location place
    tests pass untouched; run them in this step.
  - `test_no_coordinates_in_any_card_file`: after the above, grep every file under `20-cards/` for the
    test coordinates.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.** `attach_cards` is called in `main.py` right after
  `vault.attach_task_book(...)`, with `lambda: datetime.now(vault.tz).date()`.
- [ ] **Step 4: Run** `python -m pytest tests/ -q -k "place or location or fast_lane"`, then the full
  server suite.
- [ ] **Step 5: Commit** with `feat(places): names and aliases live on place cards`.

---

### Task 3: The writers and direct readers that bypass `load_places`

**Files:**
- Modify: `apps/vault-server/src/services/location/places_edit.py` (`edit_place`)
- Modify: `apps/vault-server/src/services/location/card_undo.py` (`_drop_places`)
- Modify: `apps/vault-server/src/services/fast_lane/context.py` (`_places` reads the JSON directly: switch
  it to `load_places`)
- Modify: `apps/vault-server/src/services/tool_handlers/cards.py` and `agent_service.py` (`create_card`
  with `category: "place"`)
- Test: `tests/test_places_edit.py` (or the existing edit_place tests), `tests/test_card_undo.py`,
  `tests/test_fast_lane_context.py`, `tests/test_card_tools.py`

**Interfaces:**
- Consumes: Task 2's `place_cards.*` and `load_places`.
- **`edit_place` ops with cards attached:**
  - `rename` → `place_cards.rename`;
  - `add_alias` → `place_cards.add_alias`;
  - `forget` → removes the JSON entry and `place_cards.retire`;
  - `move_to` touches only the JSON.

  With no card for the place (before the migration), each op works on the JSON as today. The return dict
  is unchanged.
- **Naming paths:** a stop answer, a tapped map letter (`card.near_place`, whose OSM id goes through
  `run_tool`'s `_fast`) and the fast lane's "+ place" tap (`routes/fast_lane._add_place`) must all end in
  `learn_place` or `add_place`. Trace each one, and add a test for any that writes `places.json` another
  way.
- **`_drop_places(ids, rec, deps)`** also calls `place_cards.delete_created(id)` for each place it drops.
- **The agent's `create_card` with `category: "place"`:**
  - creates the place through `places.add_place(name)`, so it has a JSON entry and an id;
  - then applies the remaining fields (`aliases`, `people`, `tags`, body) with `CardStore.update`;
  - returns the card as `create_card` does for other categories;
  - with no location data path configured, it creates the card alone, with no `place_id`.

- [ ] **Step 1: Write the failing tests:**
  - `test_edit_place_rename_renames_the_card`: the card file is renamed, the old name becomes an alias,
    and the JSON has no name.
  - `test_edit_place_add_alias_goes_on_the_card`.
  - `test_edit_place_forget_retires_the_card_and_drops_the_entry`.
  - `test_edit_place_on_an_uncarded_entry_edits_json`: the before-the-migration case.
  - `test_undo_drops_the_created_place_card_only`:
    - an edit that learned "Dog park" is undone, so its card and entry are gone;
    - an older place card "Corner Café", used by another trip, stays.
  - `test_fast_lane_context_places_come_from_cards`: a card name appears in `context.places`, and a JSON
    name shadowed by its card does not.
  - `test_create_card_place_gets_a_place_id`: `create_card({"category": "place", "name": "Dog park",
    "aliases": ["the park"]})` leaves a JSON entry `dog-park` and a card with `place_id: dog-park` and
    that alias.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full server suite.**
- [ ] **Step 5: Commit** with `feat(places): editing, undo and the agent work on place cards`.

---

### Task 4: A stop at a place brings its card

**Files:**
- Modify: `apps/vault-server/src/services/cards/context.py` (`triggered_cards`, `loaded_cards`)
- Modify: `apps/vault-server/src/services/agent_service.py` (pass the place the owner is at now)
- Modify: `apps/vault-server/src/services/location/context.py` and `location/pipeline.py` (`_guess`)
- Test: `tests/test_cards_context.py`, `tests/test_location_context.py` (or the existing location guess
  tests)

**Interfaces:**
- `triggered_cards(..., at_place: str | None = None)` and `loaded_cards(..., at_place=None)`.
  - `at_place` is a place name.
  - When it names a place card, that card is added after the mention triggers, followed by the active
    activity cards whose `place` link is that card, all within `MAX_CARDS`.
  - People are not loaded in full: `render_card` already names an activity's `with`.
- **AgentService** passes `at_place` from `location.now.where_now(rt, chat_id)`: `at_stop.place` while a
  trip's open stop is at a known place. Otherwise it passes `None`, and a failure there is swallowed.
- **`location/context.py`:**
  - `place_card_lines(index: CardIndex | None, place_ids: list[str]) -> list[tuple[str, str]]` returns one
    `("card", text)` per known place, with the text
    `"<Place> — <first body line, if any>; usually here: <activity names>; with: <people names>"`;
  - `gather_context(..., place_lines: list[tuple[str, str]] = ())` appends them before numbering, so the
    model can cite them.
- **`pipeline._guess`** passes the place ids of the trip's stops (the current stop and earlier ones, with
  `home` left out) via `deps.cards`.
- **No coordinates, no OSM ids, no distances** in these lines.

- [ ] **Step 1: Write the failing tests:**
  - `test_at_place_loads_place_and_its_activities`: "Sports club" (place) with activity "Sauna" whose
    `place: "[[Sports club]]"`; with `at_place="Sports club"` both load, the place first.
  - `test_at_place_unknown_or_none_loads_nothing_extra`.
  - `test_place_card_lines_cite_activities_and_people`: the line text is exact as above, there is no line
    for `home`, and there are no digits apart from those in the names.
  - `test_guess_context_includes_place_card_lines`: `_guess` with a stop at `place_id: "sports-club"`
    passes a line of kind `card` to `guess`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full server suite.**
- [ ] **Step 5: Commit** with `feat(cards): a stop at a place loads its card`.

---

### Task 5: Migration script

**Files:**
- Create: `apps/vault-server/scripts/places_to_cards.py`
- Test: `apps/vault-server/tests/test_places_to_cards.py`

**Interfaces:**
- **CLI:** `python scripts/places_to_cards.py [--write] [--rename "Old=New" ...] [--vault PATH] [--places PATH]`.
  The defaults are taken the way `tasks_to_cards.py` takes them (settings).
- **Dry run** prints one line per JSON entry:
  `<id> → card|has card|skip (pause)|clash <card name> (<category>)  <name>  aliases=<…>`. It never prints
  coordinates.
- **`--write`:**
  1. copies `places.json` to `places.json.bak-<YYYYMMDD-HHMMSS>` next to it;
  2. creates each card through `place_cards.ensure_card` (`home` becomes "Home");
  3. then rewrites the JSON through `save_places`, which strips the carded names.

  A clash is reported and left in the JSON, unless `--rename` gives it a free name. Re-running finds "has
  card" and writes nothing new.

- [ ] **Step 1: Write the failing tests:**
  - `test_dry_run_writes_nothing`.
  - `test_write_creates_cards_and_strips_names`: the entries keep `lat`/`lng`/`radius_m`/`osm`/`kind`, and
    a backup exists.
  - `test_pause_spots_untouched`.
  - `test_clash_is_reported_and_kept`, plus `--rename` resolving it.
  - `test_rerun_is_a_no_op`.
  - `test_output_has_no_coordinates`.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.**
- [ ] **Step 5: Commit** with `feat(places): migrate place names to cards`.

---

### Task 6: Docs, vault patch, deploy

**Files:**
- Modify: `CLAUDE.md`:
  - the memory-cards bullet (step 3 status; "place cards are refused" removed);
  - the location bullets that say names live in `data/places.json`;
  - the data-layout line for `places.json`;
  - the script under Quick Commands.
- Create (workspace, not committed): `vault-changes-step3.patch` for `memory/AGENTS.md` (the place card
  schema: `place_id` is Mazkir's, coordinates stay on the machine, a pause spot is no card) and the skills
  (`create_card` may make places; the agent never sets `place_id`). Check it with
  `git -C <vault> apply --check`, and never apply it.

- [ ] **Step 1:** Run both suites in full.
- [ ] **Step 2:** Edit `CLAUDE.md` and commit with `docs: memory cards step 3`.
- [ ] **Step 3:** Write the patch and run `apply --check` on it.
- [ ] **Step 4 (with the owner, at deploy).** No deploy-order trap: before the migration the JSON names
  still read.
  1. Apply the vault patch.
  2. Pull, which restarts the server and the bot.
  3. Run `places_to_cards.py` dry and go through any clash with the owner.
  4. Run it again with `--write`.
  5. Check that `/day`, a trip card and `find_place` show the same names as before.

  **Deploy note.** Run steps 3 and 4 with nothing else writing `places.json`: stop the live server for the
  minute they run, then start it again. The places lock is per process, so a save by the server's trip
  worker or routes between the script's read and its write would be lost. If the server cannot be stopped,
  run them while no location is being shared and no message or tap is sent. `--write` exits 1 when an
  entry kept its names because its card could not take one, or when it refuses unknown fields; a clash
  exits 0, listed by the dry run and left named in the JSON, so read the dry run first. A dry run always
  exits 0. Go
  through any triage with the owner before running `--write` again.
