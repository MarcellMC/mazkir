# Trip card, map images and a UI sandbox

**Status:** approved 2026-12-07.
**Builds on:** `2026-11-10-location-trips-design.md`, `2026-11-14-location-map-design.md`,
`2026-11-24-location-trip-repair-design.md`, `2026-12-02-trip-naming-design.md`.

## 1. Why

From 2026-12-02 to 12-07 the trip card and a new `/day` were designed by trying them on a phone. A
throwaway Python bot drew them from real trip records, with a test bot token. It worked because
every idea could be seen in the chat within minutes, and nothing touched Mazkir until an explicit
💾 Save.

The prototype is the wrong place to keep that code:

- It is a second bot in a second language, so every screen would have to be rewritten in the
  TypeScript bot.
- It lives in a temporary folder, and lost all its files once already.
- Its Save sent edits to the agent as words and then read the audit log to see what landed.

This design keeps the way of working and drops the prototype. The real bot and server run as a
**sandbox** on a copy of the data, UI work happens in the real code on a branch, and what works
merges like any other change.

## 2. Goals, non-goals, anti-goals

**Goals**

1. A sandbox: the real bot (test token) and the real server, run from any worktree against a
   snapshot of today's data. It can be reset at any time, and it can never write to Google, the
   live vault or live `data/`.
2. Trip map images rendered by the server, from the local map copy, on demand.
3. The trip card and the tree-style `/day` built in the TypeScript bot, behind a switch, tried in
   the sandbox first.
4. Trip edits made by code, never through the agent.

**Non-goals**

- Changing how trips are detected, named or asked about.
- Folding (`<details>`) and different layouts per screen size. Both were tried and declined.
- Pre-rendering every map (§5.4 says why it isn't needed).
- Keeping the Python prototype.

**Anti-goals** (failure even if the code works)

- Any path by which a sandbox tap reaches Google Calendar, the live vault or live `data/`.
- A coordinate in a model call, span, log line, the vault, or a callback payload. A map image is
  sent to the owner's chat only: it is never logged, traced, cached outside `data/`, or shown to a
  model.
- The live bot changing its look before the owner turns the switch on.

## 3. The sandbox

### 3.1 Pieces

| Piece | Where |
|---|---|
| Script | `infra/sandbox/sandbox.sh` with `snapshot`, `up [worktree]`, `down`, `status` |
| Snapshot | `~/dev/mazkir-sandbox/` (outside every repo; holds `data/`, `memory/`, `logs/`) |
| Secrets | `~/.config/mazkir/sandbox.env`, mode 600: the test bot's token and `AUTHORIZED_USER_ID` |
| Server | the worktree's `apps/vault-server`, port **8001**, `--reload` on that worktree only |
| Bot | the worktree's `apps/telegram-bot`, `tsx watch`, `VAULT_SERVER_URL=http://localhost:8001` |

`up` defaults to the worktree it is run from, so a UI branch is tried by running
`infra/sandbox/sandbox.sh up` in that branch's worktree. The main checkout is never used. The live
server reloads from it.

### 3.2 `snapshot`

It copies the live data into `~/dev/mazkir-sandbox/`, replacing what is there:

- `data/events/`, `data/locations/` (raw, trips, derived, state, inbox, outbox), `data/places.json`,
  `data/eval/location/`, `data/timeline/`, `data/actions/` if present;
- `memory/`, without `.git/` and without `00-system/media/`;
- `data/map/` as **hard links** (194 MB), of the finished files only (`*.osm.pbf`, `index.sqlite`,
  `ways.sqlite`, `meta.json`), never the updater's lock or a `.part`. They are safe only because nothing writes those files in
  place: updates are switched off (§3.3), `map_lookup` already opens `index.sqlite` with `mode=ro`,
  the new roads table (§5.2) must be opened the same way, and a rebuild writes a new file and
  `os.replace`s it, which re-points only the sandbox's own name.

`logs/` starts empty, so the sandbox agent has no record of the tools it ran in the live chat. Past conversations still come along, because they live in the copied `memory/`. A snapshot is
about 60 MB of copies plus the hard links, and takes seconds. "Reset" means running `snapshot`
again.

### 3.3 What cuts it off

Environment variables set by `up` (they override `.env` in both apps):

| Variable | Sandbox value | Why |
|---|---|---|
| `ENABLE_CALENDAR_SYNC` | `false` | No `CalendarService` is built, so nothing reads or writes Google. The snapshot's stored calendar blocks still show, since a source that never answered deletes nothing. |
| `VAULT_PATH`, `MAZKIR_SKILLS_DIR`, `MEDIA_PATH` | under `~/dev/mazkir-sandbox/memory/` | vault writes land in the copy |
| `EVENTS_DATA_PATH`, `LOCATION_DATA_PATH`, `TIMELINE_DATA_PATH` | under `~/dev/mazkir-sandbox/data/` | `places.json`, `actions/` and `eval/` follow, since the server finds them from these |
| `LOCATION_MAP_PATH` | `~/dev/mazkir-sandbox/data/map` | the hard-linked copy |
| `LOCATION_MAP_MAX_AGE_DAYS` | `100000` | the sandbox downloads the map only when the snapshot has none; a newer `INDEX_VERSION` than the snapshot's still rebuilds it in the sandbox's own folder |
| `LOGS_DIR`, `MAZKIR_AUDIT_LOG_PATH` | `~/dev/mazkir-sandbox/logs/…` | the live audit log and turn memory stay untouched |
| `CODING_TASKS_DATA_PATH`, `MAZKIR_VAULT_REPO_PATH`, `AGENT_SESSIONS_ROOT` | under the snapshot | no coding sessions from the sandbox; the server also refuses `propose_coding_session` there |
| `TELEGRAM_BOT_TOKEN` | the test token (both apps) | server notices and bot replies go to the test chat |
| `LOCATION_INGEST`, `LOCATION_AWARENESS`, `FAST_LANE_MODE` | `log`, `on`, as live | the same code paths as live |
| `OTEL_SERVICE_NAME` | `vault-server-sandbox`, `telegram-bot-sandbox` | sandbox traces are easy to tell apart in Phoenix |

Model calls are real (the sandbox agent answers typed messages), so they cost what live ones do.

### 3.4 Guard

On start, `sandbox.sh up` refuses to run, and says why, if any of the following is true:

- the calendar switch is on;
- the bot token is the live one (compared with the live `.env` by hash, never printed);
- any path above resolves inside `~/dev/mazkir/data` or `~/dev/mazkir/memory`;
- the worktree is the main checkout.

The server adds one more check at startup when `MAZKIR_SANDBOX=1`, which the script sets. It
refuses to start if `enable_calendar_sync` is true or any configured path resolves inside the live
data or vault. A wrong `.env` then cannot slip past the script.

## 4. Trip data for the screens

### 4.1 `GET /locations/trips/{id}/card`

A JSON view the bot draws from, with no coordinates. It reuses `view.py`'s `_trip_view` and
`_stop_view` and adds what the screens need:

- the trip: id, name, state (`approved` / `pending` / `asked` / `dismissed`), left and back times
  (or open), km, and a version number that changes on every edit (a new field on the trip record,
  bumped wherever `rec["edits"]` or a part's block state changes). The state is read over all the
  trip's part blocks, since a trip with legs has no block of its own: `dismissed` when all are,
  `approved` when every one not dismissed is;
- its parts in time order, nested: stop or leg, a stable **part id** (`s3`, or for a leg its
  block key, `leg:s1-s2`: ruling R16), name or null, state (`approved`, `pending`, `asked`,
  `pause`, `dismissed`), start and end, depth, and `open` (a stop with no end yet);
- per stop: the guesses already made (names only), and the map places near it as lettered options
  (`A`–`E`, label and distance rounded to 10 m), the same list the stop map pins;
- whether undo is available.

`GET /locations/trips?date=` lists a logical day's trips in the same shape, for `/day`.

### 4.2 `POST /locations/trips/{id}/edit`

Body: `{version, ops: [...]}`. Each op is applied by code through `AgentService.run_tool("edit_trip")`
or the existing tap path, so the audit log, hooks and Google rules are the same as today. The model
is never involved.

- Ops: `edit_trip`'s own ten (`name_trip`, `name_stop`, `add_stop`, `split_stop`, `merge_stops`,
  `set_stop_times`, `remove_stop`, `split_trip`, `join_trips`, `restore_block`), plus `approve`,
  `dismiss` and `pause`, each addressed by **part id**, not by a line number in a message. ✓ and ✕
  still go through `set_event_state`, exactly as in `/day`.
- New: `end_trip_at` (the trip ends at this stop, and the rest is a stay). The prototype had it,
  and the server does not yet.
- A stale `version` answers 409 with the current card, so an old message cannot edit a trip that
  has changed since.
- The reply is the new card, plus a toast.

### 4.3 Saving: each tap applies at once (the owner's choice, 2026-12-07)

The prototype gathered changes and wrote them on 💾 Save, because it was not allowed to write.
In production each tap applies at once, the way ✓ in `/day` already does. ↶ on the card takes back
the last **edit** (a name, split, merge, removal, time change, pause, "end here", or a trip split or
join), restoring the record from a snapshot taken before it. One step per tap, up to 20 steps, kept
24 h. ✓ stays one-way, as in `/day`: it reaches Google and ticks habits, and an approved row keeps ✎
for fixing. ✕ is taken back by the ↶ on the struck-out row (`restore_block`).

## 5. Map images in the server

### 5.1 Code

The prototype's renderer moves into `apps/vault-server/src/services/location/mapimg/`:

| Prototype | Becomes | Does |
|---|---|---|
| `store.py` | `roads.py` | builds and queries the roads table (ways by class, R*Tree) from the kept `.osm.pbf` |
| `viz.py` | `canvas.py` | projection, the bounding box, the base map (roads, water, parks), light and dark themes, legend and title |
| `fine.py` | `route.py` | the route on the roads it follows, the moving parts only, stop markers |
| `mapdraw.py`, `render.py` | folded into `canvas.py` | labels, fonts, road classes |

`pycairo` is added to the server's dependencies. Pillow and osmium are already there. The code is
ported, not redesigned. Tests check the output by size, by colours at known pixels, and by a
non-empty route, never by coordinates.

### 5.2 Roads table

`data/map/ways.sqlite` is built by `map_update.py` next to `index.sqlite`, from the same kept file,
with the same md5 check, `os.replace`, and an `INDEX_VERSION` bump. Measured on the full country:
480 MB, built in about 45 s (plus the index), with about 1 GB of temporary disk. The 83 MB first
estimated was the prototype's table, limited to a box around the owner's trips.
A missing table means no map image (the card still works), never an error the owner sees.

### 5.3 Route

`GET /locations/trips/{id}/map.png?view=trip|stop&stop=<part id>&theme=light|dark` returns a PNG.

- The trip view shows the whole route with numbered stops.
- The stop view zooms to at least 330 m around the stop, with the lettered places of §4.1 pinned.

Light is the default. The theme is a per-chat setting the bot sends.

### 5.3a Street names

Street names are labelled on every view. The prototype's first renderer left them off trip maps
entirely, and dropped about half of them on stop maps (2026-12-07). The rules, as fixed in the
prototype before porting:

- One label per street name. The OSM pieces of a street are chained first, so a label can sit
  across a join.
- A label sits on a straight-enough run of the street (within about a third of the font height of
  its chord), wholly inside the map, and clear of other labels and of the map's own furniture:
  legend, title, stop markers, lettered pins, scale bar and credit.
- Order: streets the route follows, then bigger roads, then longer ones. A trip map takes at most
  14 labels; a stop map takes as many as fit.
- The font is about 1/56 of the image width (23 px on 1280 px), readable on a phone.
- Polylines are thinned to points at least 6 px apart, and a run spans at most 60 points, so placing
  labels stays under about 1.4 s on the largest trip map.

Measured on the full dataset after the fix, every trip map has 5–14 names. 141 of the 147 stop maps
have names (8.7 on average). The other 6 have no named road in view.

### 5.4 Render on demand, cache on disk

Measured on the full dataset (32 days, 46,808 points, 59 trips, 147 stops), the prototype took
about 0.4 s per trip map (25 s for all, 39 MB) and 0.2 s per stop map (32 s for all, 50 MB). Trip
detection over the whole history took 0.9 s and trip building 0.3 s. That is fast enough to render
when a card is first opened, so nothing is pre-rendered.

Images are cached at `data/locations/maps/{trip}-{version}-{fingerprint}-{view}-{stop}-{theme}.png`.
An edit bumps the version, and the 8-hex content fingerprint (ruling R13: the drawn points, stops,
times and title, and for a stop view its lettered pins) catches what bumps nothing, such as a new
point on an open trip, so a stale image is never served. The fingerprint is derived from positions,
so it lives only in the file name, never in a log, span or header. Files for old versions are deleted when a new
one is written. Growth is about 3 MB per day per theme if every trip is opened.

The bot sends the image once and keeps Telegram's `file_id` for that cache key in memory, the way
the prototype did, so redraws that keep the map do not upload it again.

## 6. Screens in the bot

### 6.1 Where they go

| File | Does |
|---|---|
| `formatters/trip-card-rich.ts` | the trip card: map image, heading, the tree table, the bottom menu |
| `formatters/trip-tree.ts` | the tree rows, shared by the trip card and `/day` |
| `formatters/trip-screens-rich.ts` | the stop view, naming, times nudge, split, the trip menu, "Not right" |
| `callbacks/trip-card.ts` | taps, as `tc:<trip>:<version>:<op>[:<part>[:<arg>]]` within 64 bytes |
| `formatters/day-rich.ts` | the new `/day` tree and week bar, behind the switch |

A rich message carries the map as `media` with `<img src="tg://photo?id=map">`, as the prototype
did. `send-rich.ts` gains that path, including the edit that keeps or swaps the image.

### 6.2 The switch

`TRIP_CARD` in the bot's environment turns on the new `/day` and opens the trip card from it.
It was planned off by default; on 2026-12-10 the owner made it **on by default**, so merging
switches the live bot to it, and `TRIP_CARD=off` puts the old `/day` back. The sandbox runs with it on. Trip messages
sent by the server (questions at a stop, the arrival message) are unchanged in this design.

### 6.3 What they look like

These were decided on the phone, 2026-12-06/07, and are binding:

- A tree, not columns: a borderless `<table compact>`, one row per line, buttons in a right-hand cell.
- Glyphs: ✓ settled, ● a guess waiting for ✓, ○ unnamed. The unnamed label is
  `<mark><i>unnamed</i></mark>`. The overnight sleep guess uses the same highlight.
- The frame: `┌` trip, the trip's parts one step in (`│` and 3 spaces, plus 3 more per level),
  `└ ⌂ HH:MM home`, or `└ still out` while the trip is open. No bold to mark a row with parts.
- Row buttons are icons only and unstyled, apart from ✓ success and ✕ danger: pending ✓ ✕ ✎,
  unnamed ✕ ✎, settled ✎. No emoji glyphs. "Just a pause" lives only in the stop's ✎ screen.
- The bottom menu, right-aligned in a cell: ✓ All right (success), ✕ Not right (danger), ✎ Edit trip.
- Times are `<tg-time>`: `t` for times, `wD` for the heading date, `r` for "home … ago".
- `/day` shows each trip as its full tree with the trip's own ✓ ✕ ✎. ✎ opens the trip card **in the
  same message** (owner, 2026-12-09: one menu message, not a new one per edit); the card and every
  screen lead with "↑ <day>", which draws that day's `/day` back in place.
- No "🏠 I was home from here" button (dropped by the owner, 2026-12-09); `end_trip_at` stays an
  agent op.
- A block of yours that is what a stop was (Sauna inside the stop at the sports club) names that
  stop and is its block, with the place kept (`2026-12-10-trip-activities-design.md` §3). The
  2026-12-09 "⇄ Join with <name>" button and name-match merge were reverted.
- The week bar: « (−7 days), ‹ (−1 day), today, › (+1 day), » (+7 days).
- ✕ on an unnamed stop strikes it out, and ↶ brings it back. Its time stays in the trip.

## 7. Order of work

1. **Sandbox** (§3): the script, the guard, and the server's startup check. Done when today's live
   bot code runs in the test chat on a snapshot, and the guard refuses each forbidden setting in a
   test.
2. **Map images** (§5): the roads table, the renderer and the route. Done when a card's map for a
   real trip renders in the sandbox, and the server tests pass with no data on disk.
3. **Card data and edits** (§4): `card`, the day list, `edit`, `end_trip_at`, and undo.
4. **Screens** (§6): trip card first, then `/day`, iterated in the sandbox until the owner is happy;
   then a PR with the switch off.

The scratchpad prototype is kept running until step 4 matches it, then it is deleted.

## 8. Calls made in this design (check these)

- No pre-rendering. Maps render when first opened and are cached per trip version (§5.4).
- The sandbox has no Google at all, rather than a read-only Google. Calendar blocks come from the
  snapshot.
- The sandbox agent keeps past conversations (they are in the copied `memory/`); only the tool-call history in `logs/` starts empty.
- `data/map/` is hard-linked into the snapshot rather than copied.
- Server-sent trip messages (questions, the arrival message) keep their current look for now.

## 9. Left to the builder

- The exact JSON field names in §4.1, and the callback grammar in §6.1, within the 64-byte limit.
- How undo snapshots are stored (beside the record, or in `data/actions/`).
- Font choice and anti-aliasing details in the renderer, matching the prototype's output.
- Whether `sandbox.sh` also offers `logs` (tail both apps) and `reset` (an alias of `snapshot`).
