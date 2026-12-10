# Trip card, map images and a UI sandbox: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A sandbox that runs the real bot and server on a copy of the data, map images rendered by the server, and the phone-tested trip card and tree `/day` rebuilt in the TypeScript bot behind a switch.

**Architecture:** Four parts, landing in order. (A) `infra/sandbox/sandbox.sh` plus a server-side guard: the worktree's server on port 8001 and its bot on the test token, every path pointing into `~/dev/mazkir-sandbox/`, Google switched off. (B) The prototype's cairo/Pillow renderer ported into `services/location/mapimg/`, with a roads table built next to the map index, served as a cached PNG per trip version. (C) A coordinate-free trip card JSON and an edit route that runs `edit_trip` through `AgentService.run_tool`, so no model is involved. (D) Bot formatters and a callback handler that draw the card and the tree `/day` from that JSON.

**Tech Stack:** FastAPI, pycairo, Pillow, osmium, SQLite R*Tree (server); grammY 1.46 rich messages, vitest (bot); bash (sandbox).

**Spec:** `docs/specs/2026-12-07-trip-card-sandbox-design.md`

**Prototype source (read-only reference, outside the repo):** `~/dev/mazkir-prototype/tripcard/`. The files are `viz.py`, `fine.py`, `store.py`, `mapdraw.py` and `render.py` (renderer), and `today2.py` (screens, callbacks, `build()`, `save_trip()`). Never copy its data paths, its `.proto_token`, or anything from `data/` into the repo.

**Branch:** `feat/trip-card-sandbox`, in a new worktree `.worktrees/trip-card-sandbox-impl`, branched from `docs/trip-card-sandbox` (which carries the spec and this plan). Never work in the main checkout: the live server reloads from it.

## Global Constraints

- No coordinate in a model call, span attribute, log line, the vault, a callback payload, an exception message, or a test's printed output. Log exceptions by type only (`model.safe_error` pattern). Map images go to Telegram only, and are cached only under `data/locations/maps/`.
- Map lookups stay local: no tile server and no network call in rendering.
- The sandbox must never write to Google, `~/dev/mazkir/data/` or `~/dev/mazkir/memory/`. Tests must not write to the live `data/logs/tool-calls.jsonl`; set `MAZKIR_AUDIT_LOG_PATH` to a tmp path in every test that runs a write tool.
- The test bot token is never printed, logged or committed. It lives in `~/.config/mazkir/sandbox.env` (mode 600), seeded from `~/.config/mazkir/sandbox-bot-token`.
- The repo is public: no names, places, dates of the owner's trips, or real trip ids in code, tests, fixtures, docs or commit messages. Tests use synthetic tracks (`tests/location_fixtures.py`: `at()`, `Track`).
- Bot: `TRIP_CARD` off by default. With it off, `/day` and every existing callback behave exactly as on master.
- Telegram limits: callback data ≤ 64 bytes (drop, never truncate, an oversize button); 1–8 buttons per `<tg-button-row>`; compact buttons only inside a `<td>`.
- Design rules from spec §6.3 are binding (glyphs ✓ ● ○, `<mark><i>unnamed</i></mark>`, the `┌ │ └ ⌂` frame with a 3-space step, icon-only unstyled row buttons apart from ✓ success / ✕ danger, `<tg-time>` formats `t`/`wD`/`r`, the week bar « ‹ today › »).
- Commit after each task; do not push or open a PR until the owner says so.

## Review Focus

1. **An old message tapped after the trip changed** (a stale `version`): it must redraw the current card with a toast, never apply an edit to the wrong stop. Owned by Task 9 (409 path) and Task 14 (bot handling).
2. **A trip still open** (no `back`, the tracker still writing): the card shows `└ still out`, ✓ on the trip is refused with a clear toast as in the prototype ("✓ waits until the trip ends"), and edits do not lose points arriving meanwhile (the overlay design). Owned by Tasks 8 and 9.
3. **Location awareness off** (the live default for some setups): every new route answers 404 "Location awareness is off", and `/day` with `TRIP_CARD=on` still renders without trip trees. Owned by Tasks 8 and 15.
4. **No roads table yet** (first start after deploy, before `map_update` has rebuilt): the card renders without an image and says nothing alarming. The map route answers 404, and the bot sends the card as text. Owned by Tasks 6 and 11.
5. **A sandbox started with a live setting** (a copied `.env` with the calendar on, or the live token): it must refuse to start, naming the setting but not its value. Owned by Tasks 1 and 2.

---

## Part A: the sandbox

### Task 1: Server startup guard

**Files:**
- Create: `apps/vault-server/src/sandbox_guard.py`
- Modify: `apps/vault-server/src/main.py` (top of `lifespan`, before any service is built)
- Test: `apps/vault-server/tests/test_sandbox_guard.py`

**Interfaces:**
- Produces: `problems(settings, live_root: Path) -> list[str]`, one human sentence per violation, naming the setting and never its value. `enforce(settings) -> None` raises `RuntimeError("; ".join(problems))` when `os.environ.get("MAZKIR_SANDBOX") == "1"` and there are problems; it is a no-op otherwise. `live_root` defaults to `Path(os.environ.get("MAZKIR_LIVE_ROOT", Path.home() / "dev" / "mazkir"))`.

- [ ] **Step 1: Write the failing tests.** `test_live_settings_pass_outside_sandbox` (no env var → `enforce` does nothing even with live paths). `test_calendar_on_is_refused` (`enable_calendar_sync=True` → a problem mentioning `ENABLE_CALENDAR_SYNC`). `test_each_path_inside_live_root_is_refused`: parametrized over `vault_path`, `skills_dir`, `media_path`, `events_data_path`, `location_data_path`, `timeline_data_path`, `location_map_path`, `logs_dir`, `coding_tasks_data_path`, plus `MAZKIR_AUDIT_LOG_PATH` from the env. Each is set under `tmp_path/"live"/"data"` or `/"memory"` with `live_root=tmp_path/"live"`, and each gives one problem naming the setting. `test_symlinked_path_into_live_is_refused` (a path under the sandbox root that is a symlink into live; resolve before comparing). `test_missing_audit_path_is_refused` (in sandbox mode the audit path must be set). `test_problem_text_never_contains_the_path`.
- [ ] **Step 2:** Run `cd apps/vault-server && source venv/bin/activate && python -m pytest tests/test_sandbox_guard.py -v`. Expected: FAIL, module not found.
- [ ] **Step 3:** Implement `problems` and `enforce`. The paths count as live if `Path.resolve()` is relative to `live_root/"data"` or `live_root/"memory"`. Call `sandbox_guard.enforce(settings)` as the first line of `lifespan`.
- [ ] **Step 4:** Run the tests again. Expected: PASS. Then run the full server suite: `python -m pytest tests/ -q`.
- [ ] **Step 5:** Commit: `feat(sandbox): server refuses to start in sandbox mode with a live setting`.

### Task 2: `sandbox.sh`

**Files:**
- Create: `infra/sandbox/sandbox.sh` (executable), `infra/sandbox/sandbox.env.example`
- Create: `apps/vault-server/scripts/sandbox_check.py` (a thin CLI over `sandbox_guard.problems`, used by the script before starting anything)
- Test: `apps/vault-server/tests/test_sandbox_script.py` (runs the script's `env` and `check` subcommands with `HOME` and `MAZKIR_LIVE_ROOT` pointed at `tmp_path`)

**Interfaces:**
- Consumes: `sandbox_guard.problems` (Task 1).
- Produces these subcommands:
  - `snapshot`: copy per spec §3.2 into `${MAZKIR_SANDBOX_ROOT:-$HOME/dev/mazkir-sandbox}`. `rsync -a --delete` for copies, `cp -al` for `data/map/`; `memory/` excludes `.git/` and `00-system/media/`; `logs/` is emptied.
  - `env`: print the `export` lines of spec §3.3 (never the token: the token line reads `TELEGRAM_BOT_TOKEN=<from sandbox.env>`).
  - `check [worktree]`: run every guard.
  - `up [worktree]`: check, then start the server (`uvicorn --reload --port 8001`) and the bot (`npx tsx watch src/index.ts`) from the worktree, each in the background, with pids and logs under the sandbox root.
  - `down`, `status`, `logs`.
  - `up`/`check` also verify that the worktree is not `$MAZKIR_LIVE_ROOT`, and that `sha256(token)` differs from the live bot `.env`'s token hash. Port 8001 must be free.

- [ ] **Step 1: Write the failing tests.** `test_env_points_everything_into_the_sandbox`: every path variable in `env` output lies under the sandbox root, `ENABLE_CALENDAR_SYNC=false`, `MAZKIR_SANDBOX=1`, `LOCATION_MAP_MAX_AGE_DAYS=100000`, `OTEL_SERVICE_NAME` ends in `-sandbox`. `test_env_never_prints_the_token`: a fake `sandbox.env` holds a sentinel token, which is absent from stdout and stderr. `test_check_refuses_main_checkout`. `test_check_refuses_live_token`: a fake live `apps/telegram-bot/.env` holds the same token, so it exits non-zero, and the message says "live bot token" without the token. `test_snapshot_copies_and_excludes`: a fake live tree with `memory/.git/x` and `memory/00-system/media/x`. Both are absent from the copy, `data/map/f` is a hard link (same inode), and `logs/` is empty.
- [ ] **Step 2:** Run `python -m pytest tests/test_sandbox_script.py -v`. Expected: FAIL.
- [ ] **Step 3:** Write `sandbox.sh` (`set -euo pipefail`, every path quoted) and `sandbox_check.py`. Seed `~/.config/mazkir/sandbox.env` on first `up` from `sandbox-bot-token` with `install -m 600` if it is missing, and ask for `AUTHORIZED_USER_ID` by copying it from the live bot `.env` (not a secret).
- [ ] **Step 4:** Run the tests again. Expected: PASS.
- [ ] **Step 5: Manual check.** Run `infra/sandbox/sandbox.sh snapshot && infra/sandbox/sandbox.sh up` in this worktree. In the test chat, `/day` answers with today's day. `curl -s localhost:8001/health` is ok. The live server's `data/logs/tool-calls.jsonl` line count is unchanged after tapping ✓ on a block in the test chat. `infra/sandbox/sandbox.sh down`.
- [ ] **Step 6:** Commit: `feat(sandbox): sandbox.sh snapshot/up/down on a copy of the data`.

### Task 3: Docs: UI work goes through the sandbox

The owner asked for this explicitly: future UI development starts in the sandbox.

**Files:**
- Create: `docs/sandbox.md`. It covers what the sandbox is and the guarantees (spec §3); the loop (worktree → `sandbox.sh snapshot` → `up` → try it in the test chat → commit → `down`); resetting; what costs money (model calls); and how to look at sandbox traces (`OTEL_SERVICE_NAME`).
- Modify: `CLAUDE.md`. Add a short section **"UI development goes through the sandbox"** under Development Guidelines: any change to how the bot looks or behaves is tried in `infra/sandbox/sandbox.sh up` from a worktree before a PR, never in the main checkout and never on live data. Add `sandbox.sh` lines to Quick Commands, and the sandbox doc and this spec/plan to Related Documentation.
- Modify: `docs/README.md` (Key docs: `docs/sandbox.md`; the index: this spec and plan).
- Modify: `infra/sandbox/sandbox.env.example` (comments only).

- [ ] **Step 1:** Write the three docs edits.
- [ ] **Step 2:** Check that every command in `docs/sandbox.md` exists: `infra/sandbox/sandbox.sh --help` lists each subcommand the doc names.
- [ ] **Step 3:** Commit: `docs: UI development goes through the sandbox`.

## Part B: map images

### Task 4: Roads table

**Files:**
- Create: `apps/vault-server/src/services/location/mapimg/__init__.py`, `mapimg/roads.py` (from the prototype's `store.py` and the data half of `viz.py`: `extract`, `DETAIL`, `detail_for`)
- Modify: `apps/vault-server/src/services/location/map_update.py` (`_update` builds `ways.sqlite.part` beside `index.sqlite.part` from the same `source`, and `os.replace`s it in the same step; add it to the leftovers cleanup)
- Modify: `apps/vault-server/src/services/location/map_index.py` (`INDEX_VERSION += 1`, so existing installs rebuild from the kept `.osm.pbf` with no download)
- Modify: `apps/vault-server/pyproject.toml` (add `pycairo>=1.26`)
- Test: `apps/vault-server/tests/test_location_mapimg_roads.py`, extend `tests/test_location_map_update.py`

**Interfaces:**
- Produces: `roads_path(map_dir: Path) -> Path` (`map_dir/"ways.sqlite"`); `build_roads(pbf: Path, dest: Path) -> dict[str, int]` (counts by table); `query(db: Path, box: tuple[float, float, float, float]) -> list[tuple[dict, list[tuple[float, float]], bool]]`, which opens with `file:…?mode=ro` and returns `[]` when the file is missing. `box` is in Web Mercator metres, as in the prototype.

- [ ] **Step 1: Write the failing tests.** Build from a small synthetic `.osm` written in the test, the way `test_location_map_index.py` already does, with three named residential ways forming one street plus one footway. `test_query_returns_ways_in_box`, `test_query_missing_db_is_empty`, `test_detail_drops_minor_roads_on_wide_boxes`, `test_update_builds_roads_with_index` (after `update_map`, both files exist, and a failure in `build_roads` keeps the old pair), `test_index_version_bump_rebuilds_without_download`.
- [ ] **Step 2:** Run `python -m pytest tests/test_location_mapimg_roads.py tests/test_location_map_update.py -v`. Expected: FAIL.
- [ ] **Step 3:** Port `store.py`'s schema (`street` and `region` tables, each with an R*Tree) and its query. Drop the prototype's pickle caches.
- [ ] **Step 4:** Run the tests again. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(location): roads table built beside the map index`.

### Task 5: The renderer

**Files:**
- Create: `mapimg/canvas.py` (from `viz.py`'s `Canvas`, themes `LIGHT`/`DARK`, `box_for`, `moving`, the base map, `finish`, `_street_names`, plus `mapdraw.py`/`render.py` helpers they use), and `mapimg/route.py` (from `fine.py`: `draw_fine`, `_leg_colors`, legend entries)
- Create: `mapimg/fonts.py` (font paths: Noto Sans, Noto Sans Hebrew; a missing font falls back to Pillow's default, never raises)
- Test: `apps/vault-server/tests/test_location_mapimg_render.py`

**Interfaces:**
- Consumes: `roads.query` (Task 4).
- Produces: `render_trip(db: Path, points: list[tuple[datetime, float, float]], stops: list[dict], *, title: str, theme: str) -> bytes` (PNG) and `render_stop(db, points, stops, stop_id: str, pins: list[tuple[str, str, float, float]], *, theme: str) -> bytes`. `stops` items are `{id, n, lat, lng, start, end}`. Both return PNG bytes of 1280×1280. Each also returns the label count via an optional `info: dict` out-parameter (`info["labels"]`) for tests.

The port keeps the prototype's output, including the street-name rules of spec §5.3a as now in the prototype's `viz.py`: one label per name; pieces chained; straight-enough runs fully inside; collision boxes for legend, title, stops, pins, scale bar and credit; route streets first; at most 14 labels on a trip map; font `max(13, round(size / 56))`; polylines thinned to 6 px; runs of at most 60 points.

- [ ] **Step 1: Write the failing tests** on a synthetic grid of named streets around `at(0, 0)` and a `Track` walking two blocks with one stop:
  - `test_trip_png_is_1280_square`;
  - `test_route_pixels_present` (the route colour appears along the walked street);
  - `test_trip_map_labels_streets` (`info["labels"] >= 2`);
  - `test_labels_avoid_furniture` (no label box intersects the legend or title box; expose the placed boxes in `info["boxes"]`);
  - `test_trip_map_caps_at_14` (30 named parallel streets give 14);
  - `test_stop_map_pins_drawn`;
  - `test_dark_theme_background`;
  - `test_no_coordinates_in_logs`: `caplog` during a render with a forced exception inside label placement holds no digit run of 5 or more.
- [ ] **Step 2:** Run `python -m pytest tests/test_location_mapimg_render.py -v`. Expected: FAIL.
- [ ] **Step 3:** Port the code. Replace the prototype's globals (`P.S["theme"]`, `DATA`, `HERE`) with parameters. Replace `ZoneInfo("Asia/Jerusalem")` with `settings.vault_timezone`.
- [ ] **Step 4:** Run the tests again. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(location): trip and stop map renderer, ported from the prototype`.

### Task 6: Map route and cache

**Files:**
- Create: `mapimg/cache.py`
- Modify: `apps/vault-server/src/services/location/records.py` (add `version_of(rec) -> int`, which is `int(rec.get("version") or 0)`)
- Modify: `apps/vault-server/src/api/routes/locations.py` (add `GET /trips/{trip_id}/map.png`)
- Test: `apps/vault-server/tests/test_location_map_route.py`

**Interfaces:**
- Consumes: `render_trip`, `render_stop` (Task 5), `roads_path` (Task 4), `trip_of` (`edits.py`), the runtime's `deps.records` and its raw points reader (`raw.py`).
- Produces:
  - The route `GET /locations/trips/{trip_id}/map.png?view=trip|stop&stop=<stop id>&theme=light|dark` returns `image/png`. It answers 404 for an unknown trip or stop, 404 `"No map yet"` when the roads table is missing, 422 for a bad view or theme, and 404 when awareness is off.
  - `cached(root: Path, trip_id, version, view, stop, theme, make: Callable[[], bytes]) -> bytes` writes `root/f"{trip_id}-{version}-{view}-{stop or 'all'}-{theme}.png"` atomically, and deletes that trip's files with a lower version.
- Lettered pins for the stop view come from the same function Task 7 uses for the card's lettered places (`card.near_places`). Task 6 calls it with the stop and takes `(letter, label, lat, lng)`, so the letters on the map and on the buttons agree.

- [ ] **Step 1: Write the failing tests.** `test_map_png_served_and_cached` (a second call does not render: patch `render_trip` and count calls); `test_new_version_renders_again_and_drops_old_file`; `test_unknown_stop_404`; `test_no_roads_table_404`; `test_awareness_off_404`; `test_response_and_logs_carry_no_coordinates`.
- [ ] **Step 2:** Run `python -m pytest tests/test_location_map_route.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the route. Rendering runs in `asyncio.to_thread`.
- [ ] **Step 4:** Run the tests again. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(location): GET trip map image, cached per trip version`.

## Part C: card data and edits

### Task 7: The card view and the day list

**Files:**
- Create: `apps/vault-server/src/services/location/card.py`
- Modify: `apps/vault-server/src/api/routes/locations.py` (`GET /trips/{trip_id}/card`, `GET /trips?date=YYYY-MM-DD`)
- Modify: `packages/shared-types/src/location.ts` (`TripCard`, `TripCardPart`, `TripCardPlace`, `TripCardList`)
- Test: `apps/vault-server/tests/test_location_card.py`

**Interfaces:**
- Consumes: `view._trip_view` pieces, `trip_of`, `records.version_of` (Task 6), `map_lookup.map_near`, `places.load_places`, the events store for block states (`approval.resolve_state`).
- Produces `card(rec, deps) -> dict`, matching this TypeScript shape:
  ```ts
  interface TripCard { id: string; version: number; name: string | null;
    state: "approved" | "pending" | "asked"; left: string; back: string | null; // ISO with offset
    open: boolean; km: number | null; parts: TripCardPart[]; can_undo: boolean; has_map: boolean }
  interface TripCardPart { id: string; kind: "stop" | "leg"; name: string | null;
    state: "approved" | "pending" | "asked" | "pause" | "dismissed"; start: string; end: string;
    depth: number; guesses: string[]; places: TripCardPlace[] }
  interface TripCardPlace { letter: string; label: string; distance_m: number }   // rounded to 10 m
  ```
  It also produces `near_places(deps, stop) -> list[tuple[str, str, float, float]]` (letters A–E; server-only, since it carries positions) and `day_cards(deps, date) -> list[dict]`. A trip's state is `approved` when every part block is approved, `pending` when it has a name, and `asked` otherwise (the prototype's `build()` rule).

- [ ] **Step 1: Write the failing tests** on a record built by the pipeline fixtures (`tests/location_pipeline_fixtures.py`):
  - `test_card_shape_has_no_coordinates`: walk the JSON and assert no key in `{lat, lng, lon, centre, points}` and no float with more than 2 decimals;
  - `test_states_follow_blocks`;
  - `test_unnamed_stop_is_asked`;
  - `test_paused_stop`;
  - `test_dismissed_stop_kept_and_marked`;
  - `test_open_trip_has_null_back`;
  - `test_places_lettered_and_rounded`;
  - `test_version_reported`;
  - `test_day_list_uses_logical_day` (a trip at 02:00 belongs to the previous day, with the 05:00 boundary).
- [ ] **Step 2:** Run `python -m pytest tests/test_location_card.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `card.py` and the two routes.
- [ ] **Step 4:** Run the tests again and `cd packages/shared-types && npx tsc --noEmit`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(location): coordinate-free trip card view and day list`.

### Task 8: The edit route

**Files:**
- Modify: `apps/vault-server/src/api/routes/locations.py` (`POST /trips/{trip_id}/edit`)
- Create: `apps/vault-server/src/services/location/card_edit.py`
- Modify: `apps/vault-server/src/services/location/edits.py` (bump `rec["version"]` in the one place a record is saved after an edit, and wherever a block state for a trip part changes: `events._settle_trip_parts` and the tap path)
- Test: `apps/vault-server/tests/test_location_card_edit.py`

**Interfaces:**
- Consumes: `AgentService.run_tool("edit_trip", params, source="trip_card")` via `main.get_agent()`. Outside an agent turn `turn_receipts.add` does nothing, so no receipt leaks into a later reply. Also `runtime.tap(trip_id, stop_id, "p")` for pause, and `events_route.set_event_state` for approve and dismiss (exactly as `tap_trip` does), and `card.card` (Task 7).
- Produces the body `{version: int, op: str, part?: str, args?: object}`, one op per call. The bot sends one tap at a time.
  - `op` is one of `edit_trip`'s ten ops, or `approve`, `dismiss`, `pause`, `end_trip_at` (Task 9) or `undo` (Task 10).
  - `part` is `trip`, a stop id or `legN`. For a stop op the route maps it to `stop_id`.
  - The reply is `{card, toast}`. A stale version gets 409 `{card, toast: "That trip changed; here it is now"}`.
  - `approve` on an open trip gets 409 `{card, toast: "✓ waits until the trip is over"}`.
  - The agent unavailable gets 503. Awareness off gets 404.

- [ ] **Step 1: Write the failing tests** with `MAZKIR_AUDIT_LOG_PATH` set to a tmp path:
  - `test_name_stop_goes_through_run_tool` (the audit row has `tool: edit_trip`, and no Claude client is called: patch `ClaudeService` to raise);
  - `test_version_bumps_on_each_edit`;
  - `test_stale_version_409_with_current_card`;
  - `test_approve_part_sets_block_state`;
  - `test_approve_open_trip_refused`;
  - `test_dismiss_then_restore_block`;
  - `test_pause_marks_stop_and_remembers_place` (`places.json` gains a pause spot);
  - `test_unknown_part_404`;
  - `test_error_text_has_no_coordinates`.
- [ ] **Step 2:** Run `python -m pytest tests/test_location_card_edit.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Map `edit_trip`'s `{ok: false, error}` to 409 (`STATE_CONFLICT`) or 404 (`PATH_NOT_FOUND`) with its message as the toast.
- [ ] **Step 4:** Run the tests again, then the full location suite (`python -m pytest tests/ -q -k location`). Expected: PASS.
- [ ] **Step 5:** Commit: `feat(location): trip card edits by code, addressed by part and version`.

### Task 9: `end_trip_at`

**Files:**
- Modify: `apps/vault-server/src/services/location/edits.py` (add `end_trip_at` to `OVERLAY_OPS` and to the agent tool's enum in `agent_service.py`'s `edit_trip` schema)
- Test: extend `apps/vault-server/tests/test_location_edits.py`

**Interfaces:**
- Produces the op `end_trip_at {stop_id}`. It records an overlay edit using the existing `window` mechanism: the trip's `back` becomes the stop's `start`, the stop and every later stop and leg leave the trip, and blocks for removed parts go through `_free` / `_cancel_block` exactly as `remove_stop` does. It is refused with ValueError on an open trip whose tracker is still at that stop.

- [ ] **Step 1: Write the failing tests.** `test_end_trip_at_moves_back_and_drops_later_stops`, `test_end_trip_at_frees_their_blocks`, `test_end_trip_at_survives_tracker_rewrite` (feed more points after the edit: the overlay holds), `test_end_trip_at_unknown_stop_keyerror`.
- [ ] **Step 2:** Run `python -m pytest tests/test_location_edits.py -v -k end_trip_at`. Expected: FAIL.
- [ ] **Step 3:** Implement it in `_overlay` / `_overlay_edit`.
- [ ] **Step 4:** Run the tests again. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(location): edit_trip end_trip_at`.

### Task 10: Undo

**Ruling (refines spec §4.3):**
- ↶ takes back the last **edit** (names, splits, merges, removals, times, pause, end here, split/join trips).
- ✓ stays one-way, as it is in `/day`. It reaches Google and ticks habits. An approved row keeps ✎ for fixing.
- ✕ is taken back by `restore_block` (the ↶ shown on a struck-out row), which already exists.

This avoids a second, weaker copy of the fast lane's Google-aware undo.

**Files:**
- Modify: `card_edit.py` (snapshot before each undoable op), `card.py` (`can_undo`)
- Test: extend `tests/test_location_card_edit.py`

**Interfaces:**
- Produces:
  - Before an undoable op, `rec["undo"]` gets a snapshot appended: `{at, op, edits, purpose, stop_answers, blocks_part_map, version}`, using the record keys the op can change, read off `edits.apply_edit`'s writes.
  - The stack holds 20 entries. Entries older than 24 h are dropped on read.
  - The op `undo` pops one entry, restores those keys under `TripRecords.lock_for`, re-plans through the same `pipeline` call `apply_edit` uses (`_replan`), and bumps the version.
  - A `split_trip` or `join_trips` undo is refused with 409 "Can't take back a split or join yet; use join or split instead" when the other record changed since. This is spelled out because it spans two records.

- [ ] **Step 1: Write the failing tests.** `test_undo_name_stop`, `test_undo_merge_restores_both_stops_and_blocks`, `test_undo_twice_walks_back`, `test_undo_empty_409`, `test_undo_after_24h_gone`, `test_approve_is_not_undoable` (`can_undo` false after only an approve), `test_undo_split_trip_when_other_unchanged`.
- [ ] **Step 2:** Run `python -m pytest tests/test_location_card_edit.py -v -k undo`. Expected: FAIL.
- [ ] **Step 3:** Implement it.
- [ ] **Step 4:** Run the tests again. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(location): undo for trip card edits`.

## Part D: screens in the bot

### Task 11: API client, rich messages with a map

**Files:**
- Modify: `apps/telegram-bot/src/api/client.ts` (`tripCard(id)`, `tripsOn(date)`, `tripEdit(id, body)`, `tripMap(id, view, stop, theme): Promise<Uint8Array | null>` with 404 → null)
- Modify: `apps/telegram-bot/src/bot-utils/send-rich.ts` (`sendRichWithPhoto(ctx, html, photo)`, `editRichWithPhoto(ctx, html, photo)`)
- Create: `apps/telegram-bot/src/state/map-file-ids.ts` (an in-memory `Map<cacheKey, file_id>`, cacheKey `trip-version-view-stop-theme`; 500 entries, LRU)
- Create: `apps/telegram-bot/src/state/map-theme.ts` (per-chat `light|dark`, default `light`, in memory)
- Modify: `apps/telegram-bot/src/config.ts` (`tripCard: process.env.TRIP_CARD === "on"`)
- Test: `tests/api/client.test.ts`, `tests/bot-utils/send-rich.test.ts`, `tests/state/map-file-ids.test.ts`

**Interfaces:**
- Produces: `photo` is `{ key: string; bytes?: Uint8Array }`. With a cached `file_id` the media is `{type: "photo", media: fileId}`. Otherwise it is an `InputFile` upload as `attach://m`. The message body begins with `<img src="tg://photo?id=map"/>`, as in the prototype's `rich_html` and `_send_rich`. The `file_id` is read back from the result's rich `photo` block (largest size) and stored.
  - `editRichWithPhoto` with `photo: null` sends a card with no image.
  - "Message is not modified" is a no-op, as `editRich` already treats it.
  - `config.tripCard` defaults to false.

- [ ] **Step 1: Write the failing tests.** The client hits the right paths and bodies. A map 404 resolves to null. A send with no cache uploads and stores the `file_id`. A send with the cache sends the `file_id` and no upload. A rejected rich payload falls back the same way `sendRich` does today. `TRIP_CARD` unset means false.
- [ ] **Step 2:** Run `cd apps/telegram-bot && npx vitest run tests/api tests/bot-utils tests/state`. Expected: FAIL.
- [ ] **Step 3:** Implement it.
- [ ] **Step 4:** Run the tests again and `npx tsc --noEmit`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(bot): trip card API calls and rich messages carrying a map`.

### Task 12: The tree and the trip card

**Files:**
- Create: `apps/telegram-bot/src/formatters/trip-tree.ts`, `apps/telegram-bot/src/formatters/trip-card-rich.ts`
- Test: `tests/formatters/trip-tree.test.ts`, `tests/formatters/trip-card-rich.test.ts`

**Interfaces:**
- Consumes: `TripCard` (Task 7), `escapeHtml`, the `button`/`cellButtons` pattern from `day-rich.ts` (move both to `formatters/rich-buttons.ts` and import them in both places; `day-rich.ts` output must not change).
- Produces:
  - `treeRows(card: TripCard, opts: {withButtons: boolean}): string[]` (`<tr>` strings);
  - `tripCardRich(card: TripCard, opts: {hasMap: boolean, note?: string}): string` (the html, with the image tag when `hasMap`);
  - `cb(card, op, part?, arg?): string`, which builds `tc:<id8>:<version>:<op>[:<part>[:<arg>]]` and returns `""` when it would exceed 64 bytes. A button with empty data is dropped.
- Ops in callback data are short codes: `ok`, `no`, `ed` (open part), `nm` (name screen), `pz`, `rs` (restore), `un` (undo), `all`, `nall`, `tm` (trip menu), `nr` (not right), `tt` (times), `sp` (split), `mg` (merge with previous), `eh` (end here), `st` (split trip), `jn` (join next), `th` (theme), `a<i>` (guess i), `p<L>` (place letter), `ty` (type it), `bk` (back).

- [ ] **Step 1: Write the failing tests** on a fixture `TripCard`:
  - the first row starts `┌ ` with the trip glyph, the name and `<tg-time … format="t">`;
  - a part row starts `│` plus `&nbsp;` ×3 per depth level (`depth=1` gives 3, `depth=2` gives 6);
  - the closing row is `└ ⌂ <b><tg-time…></b>  home`, or `└ <i>still out</i>` when open;
  - an unnamed part shows `○` and `<mark><i>unnamed</i></mark>`;
  - pending row buttons are exactly ✓(success) ✕(danger) ✎; asked rows ✕(danger) ✎; approved rows ✎; dismissed rows struck through with ↶; no `primary` style anywhere;
  - no `<b>` on a row with children;
  - the bottom menu is ✓ All right (success), ✕ Not right (danger), ✎ Edit trip, right-aligned in a `<td>`;
  - every callback ≤ 64 bytes, and an over-long one is dropped;
  - names are escaped;
  - the heading uses `format="wD"`, and "home … ago" uses `format="r"`;
  - the 💾 button never appears; ↶ shows only when `can_undo`.
- [ ] **Step 2:** Run `npx vitest run tests/formatters/trip-tree.test.ts tests/formatters/trip-card-rich.test.ts`. Expected: FAIL.
- [ ] **Step 3:** Implement it, following the prototype's `tree()`, `stop_line()`, `row_buttons()` and `tree_table()` in `today2.py`.
- [ ] **Step 4:** Run the tests again and the existing `tests/formatters` (`day-rich` unchanged). Expected: PASS.
- [ ] **Step 5:** Commit: `feat(bot): trip tree and trip card formatter`.

### Task 13: The other trip screens

**Files:**
- Create: `apps/telegram-bot/src/formatters/trip-screens-rich.ts`
- Test: `tests/formatters/trip-screens-rich.test.ts`

**Interfaces:**
- Consumes: `cb`, `treeRows` (Task 12).
- Produces, each returning html plus whether it carries the stop map:
  - `stopScreen(card, partId)`: the stop map, its times, the name or `<mark><i>unnamed</i></mark>`, ✓ Right if not approved, then Name it, Times, Split, Join with previous, End the trip here, Remove, and "Just a pause", with a line explaining what a pause does;
  - `nameScreen(card, partId)`: guesses as buttons, then the lettered places matching the map pins, then ✎ Type it;
  - `timesScreen(card, partId, ds, de)`: nudge pads −15/−5/+5/+15 for start and end, with the accumulated draft in the callback like `adj:`, then Save;
  - `splitScreen(card, partId)`: split points at quarter, half and three quarters, rounded to 5 min;
  - `tripMenu(card)`: Rename (guesses plus Type it), Split trip at a stop, Join with next trip, theme toggle ◐;
  - `notRightScreen(card)`: what's wrong (wrong name, wrong stops, not a trip), each leading to its screen or to `dismiss` on the trip.
  - Every screen has `↑ Trip` and `↑ <day>` breadcrumbs, as the prototype's `nav()` did.

- [ ] **Step 1: Write the failing tests.** Every callback ≤ 64 bytes. Letters on the name screen equal `part.places[].letter` in order. The times draft accumulates (two +5 taps encode +10). "Just a pause" appears only on the stop screen. Breadcrumbs are present. No coordinates appear in any html (no digit run with a decimal point beyond 2 places).
- [ ] **Step 2:** Run `npx vitest run tests/formatters/trip-screens-rich.test.ts`. Expected: FAIL.
- [ ] **Step 3:** Implement it from the prototype's `scr_stop`, `scr_name`, `scr_times`, `scr_split`, `scr_tripmenu`, `scr_no` and `scr_rename_trip`.
- [ ] **Step 4:** Run the tests again. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(bot): stop, naming, times, split and trip menu screens`.

### Task 14: The tap handler

**Files:**
- Create: `apps/telegram-bot/src/callbacks/trip-card.ts`
- Modify: `apps/telegram-bot/src/callbacks/index.ts` (register it only when `config.tripCard`)
- Test: `tests/callbacks/trip-card.test.ts`

**Interfaces:**
- Consumes: Tasks 11–13 and `takeOpenQuestion` / `noteOpenQuestion` (`state/open-question.ts`).
- Produces the pattern `^tc:([0-9a-f]{8}):(\d+):([a-z0-9]{1,4})(?::([a-z0-9]{1,8}))?(?::([-a-z0-9]{1,12}))?$`.
  - Navigation ops (`ed`, `nm`, `tt`, `sp`, `tm`, `nr`, `bk`, `th`) fetch the card and redraw locally.
  - Edit ops call `tripEdit` with the version from the callback. A 409 redraws the returned card with its toast. A 404 toasts "That trip is gone".
  - `ty` arms the open question so your next message names the part. The answer reaches the agent with the trip and part in `reply_to` text, as `set_trip_purpose` already handles.
  - Every redraw restores the pending open question, as `callbacks/trip.ts` does.
  - Map: the trip view uses `tripMap(id, "trip")` and the stop screen uses `tripMap(id, "stop", part)`. A null map sends the card without an image.

- [ ] **Step 1: Write the failing tests** with a mocked api:
  - `ok` on a part calls `tripEdit` with `{version, op: "approve", part}` and redraws;
  - a 409 redraws with the toast;
  - `un` sends `undo`;
  - `pz` sends `pause`;
  - `eh` sends `end_trip_at`;
  - the theme toggle changes `map-theme` and the map key;
  - a version mismatch never sends a second request;
  - the handler is not registered with `TRIP_CARD` off (an existing `trip:` tap still goes to `callbacks/trip.ts`).
- [ ] **Step 2:** Run `npx vitest run tests/callbacks/trip-card.test.ts`. Expected: FAIL.
- [ ] **Step 3:** Implement it.
- [ ] **Step 4:** Run the tests again, then the full bot suite `npx vitest run` and `npx tsc --noEmit`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(bot): trip card tap handler`.

### Task 15: The tree `/day`

**Files:**
- Modify: `apps/telegram-bot/src/formatters/day-rich.ts` (a `buildDayTreeRich(data: DailyResponse, trips: TripCard[])` beside `buildDayRich`, used only when `config.tripCard`)
- Modify: `apps/telegram-bot/src/commands/day.ts`, `apps/telegram-bot/src/callbacks/day-actions.ts` (when `config.tripCard`, fetch `tripsOn(date)` alongside `getDaily(date)` and draw the tree version; a failure of `tripsOn` falls back to the trees-less tree view, never an error)
- Test: `tests/formatters/day-tree-rich.test.ts`, extend `tests/commands/day.test.ts`

**Interfaces:**
- Consumes: `treeRows` (Task 12), `DailyResponse`.
- Produces the tree `/day`:
  - Each trip is drawn as its full tree in time order, with the trip's own ✓ ✕ ✎. ✎ is `tc:<id>:<v>:ed:trip`, which opens the trip card in a new message.
  - Blocks that belong to a trip (`DailyBlock.trip`) are not drawn again.
  - Other blocks and gaps use the same row style (glyph, time, name, icon buttons). The overnight sleep proposal uses `<mark><i>…</i></mark>`.
  - The week bar is « (`day:<date−7>`), ‹ (`day:<date−1>`), today (`day:today`), › (`day:<date+1>`), » (`day:<date+7>`).
  - `buildDayRich` (switch off) is untouched.

- [ ] **Step 1: Write the failing tests.**
  - With the switch off, the existing `/day` test snapshots are unchanged.
  - With it on, a trip renders `┌ … └ ⌂`, its parts are not duplicated as blocks, and the sleep gap proposal is in `<mark><i>`.
  - The week bar callbacks are `day:` minus 7, minus 1, `today`, plus 1 and plus 7 days around the selected date (month and year boundaries included).
  - A failed `tripsOn` still renders.
- [ ] **Step 2:** Run `npx vitest run tests/formatters/day-tree-rich.test.ts tests/commands/day.test.ts`. Expected: FAIL.
- [ ] **Step 3:** Implement it, following the prototype's `scr_dayview`, `trip_rows`, `block_rows`, `gap_rows` and `week_bar`.
- [ ] **Step 4:** Run the tests again and the full bot suite. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(bot): tree /day with trips and a week bar, behind TRIP_CARD`.

### Task 16: Sandbox pass and hand-off

- [ ] **Step 1:** `infra/sandbox/sandbox.sh snapshot && TRIP_CARD=on infra/sandbox/sandbox.sh up`. The script passes `TRIP_CARD=on` through to the bot in the sandbox by default.
- [ ] **Step 2:** In the test chat, walk the owner's checklist against the running prototype:
  - `/day` on a day with trips;
  - ✎ on a trip opens its card, with the map and street names;
  - ✓ on a stop, ✕ on an unnamed stop, then ↶;
  - name a stop from a guess and from a letter;
  - times nudge and save;
  - split a stop, join with previous;
  - end the trip here, then ↶;
  - "Just a pause";
  - ✓ All right;
  - the theme toggle;
  - « ‹ today › ».

  Note any difference from the prototype as a follow-up task, and fix it before Step 3 if the owner wants.
- [ ] **Step 3:** Confirm nothing live moved: the live `tool-calls.jsonl` and `data/events/` modification times are unchanged since the snapshot, and the live calendar has no new entries from the session (count the Mazkir calendar's events for today before and after via the live server's `/calendar`).
- [ ] **Step 4:** Run the full suites (`npx turbo test`), then use superpowers:finishing-a-development-branch. The PR opens only when the owner says so, with `TRIP_CARD` off.
- [ ] **Step 5:** After the owner switches `TRIP_CARD=on` live and is satisfied, stop the prototype bot and delete `~/dev/mazkir-prototype/` and the scratchpad `tripcard/`.
