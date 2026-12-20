# Trip Messages with Maps Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mazkir's question at a stop and its message when you get home become the trip card's own screens with their maps; every trip screen gets `day / trip / stop` breadcrumbs; four parked fixes land.

**Architecture:** The server's outbox items name their trip and stop. The bot draws a question as `stopScreen` and the home message as the trip card, sent as a new map-led rich message (`sendRichWithPhoto`), falling back to the receipt. Breadcrumbs are one formatter (`formatters/breadcrumbs.ts`) used by every trip screen and the `/day` block edit screen.

**Tech Stack:** Python 3 / FastAPI / pytest (vault-server); TypeScript / grammY / vitest (telegram-bot); bash (sandbox).

**Spec:** `docs/specs/2026-12-10-trip-messages-map-design.md`

**Starting point:** the prototype in this worktree (uncommitted) already has `breadcrumbs.ts` (three looks), `state/crumb-style.ts`, `tripPath`, `sendTripScreen` / `screenForStop` / exported `cardScreen`, `deliverAsCard`, `commands/try-trip.ts`, the `LocationNotify` fields, and an outbox `serve` that parses the stop from the key. Each task below turns its part of that into the real thing.

## Global Constraints

- No coordinate reaches a model, span, log line, the vault, `data/logs/`, or a callback payload. Logs name error types only.
- With `TRIP_CARD=off`, location messages are the receipts of today, unchanged.
- Breadcrumbs are look **b**: every step but the last is a pill button labelled `<label> ›`, all in one `<tg-button-row>` in one `<td>`; the last step is `<b>label</b>` in the next `<td>`. No `style` on these buttons.
- Labels longer than 18 characters are cut to 17 plus `…`. The day label is `Sun 6 Dec` (`en-GB`, weekday short, day numeric, month short) of the calendar day the trip left.
- Tests never write to `data/logs/tool-calls.jsonl`. Sandbox tests use stubs and temp dirs, never real data.
- Commit messages end with the session's attribution lines.

## Review Focus

1. A question about a stop that was removed or merged before the bot draws it → the card is drawn instead, never an error. (Task 5 test.)
2. The card route failing (404, 500, network) → today's receipt is sent and the item acked; nothing lost. (Task 5 test.)
3. A notice item (no trip) → always the receipt, even with the card on. (Task 5 test.)
4. A trip or stop name with `<`, `&` or 30+ characters in a breadcrumb → escaped and cut, never breaking the HTML. (Task 4 test.)
5. A map letter whose place is a street or an address → the stop is named, but no place is learned, as in today's answer path. (Task 2 test.)

---

### Task 1: Outbox items name their trip and stop

**Files:**
- Modify: `apps/vault-server/src/services/location/outbox.py` (`add`, `serve`)
- Modify: `apps/vault-server/src/services/location/pipeline.py:217` (the question's `add`)
- Test: `apps/vault-server/tests/test_location_outbox.py`, `apps/vault-server/tests/test_location_pipeline.py`

**Interfaces:**
- Produces: `Outbox.add(kind, receipt, trip_id, key=None, stop=None) -> str | None`; `serve()` items are `{id, kind, receipt, trip_id, stop}` (`stop` is None except on a question).

- [ ] **Step 1: Tests.** Change `test_serve_shape` to expect `{"id": i, "kind": "arrival", "receipt": {"text": "a"}, "trip_id": "1a2b3c4d", "stop": None}`. Add `test_a_question_names_its_stop`: `ob.add("question", {...}, "t1", key="q:t1:s2", stop="s2")` serves `stop == "s2"`. Add `test_an_old_item_without_stop_serves_none` (an item persisted before this change, written straight into the JSON without `stop`, serves `stop: None`). In `test_location_pipeline.py`, add an assertion to an existing test that sends a stop question: the served item has `trip_id == rec["id"]` and `stop == <that stop id>`.
- [ ] **Step 2:** `pytest tests/test_location_outbox.py tests/test_location_pipeline.py -q` → the new assertions fail.
- [ ] **Step 3:** Store `stop` on the item in `add`; `serve` returns `item.get("trip_id")` and `item.get("stop")`. Remove the prototype's key parsing. The question at `pipeline.py:217` passes `stop=sid`.
- [ ] **Step 4:** Same command → pass. Then `pytest tests/ -q -k location` → pass.
- [ ] **Step 5:** Commit `feat(location): trip messages name their trip and stop`.

### Task 2: A map letter teaches the place

**Files:**
- Modify: `apps/vault-server/src/services/location/card.py` (add `near_place`)
- Modify: `apps/vault-server/src/services/location/card_edit.py` (`_edit_trip`, for `name_stop`)
- Modify: `apps/vault-server/src/services/location/edits.py:339` (`name_stop` reads the card's osm)
- Modify: `apps/telegram-bot/src/callbacks/trip-card.ts:184-187` (the letter tap)
- Test: `apps/vault-server/tests/test_location_card_edit.py`, `apps/telegram-bot/tests/callbacks/trip-card.test.ts`

**Interfaces:**
- Produces: `card.near_place(deps, stop, letter: str) -> MapPlace | None` (the same list and order `near_places` letters). The bot's letter tap sends `{op: "name_stop", part, args: {letter: "a"}}`.

- [ ] **Step 1: Tests.** `test_a_map_letter_names_the_stop_and_learns_the_place`: a card edit `name_stop` with `args={"letter": "a"}` on a stop whose map has a named place A → the stop is named that place's label, and `places.json` gains a place with that label and the map place's `osm`. `test_a_map_letter_on_a_street_learns_nothing` (Review Focus 5): letter A is a street → stop named, no place learned. `test_an_unknown_letter_is_refused`: `letter: "e"` with two map places → 422, nothing written. Bot: the `pa` tap sends `args: { letter: "a" }` and no `name`.
- [ ] **Step 2:** Run both suites → fail.
- [ ] **Step 3:** In `_edit_trip`, for `name_stop` with `letter`: look the letter up with `near_place` on the addressed stop (`Refused(422, NO_CHOICE-style toast)` when absent), set `name` and `place` to its label, and pass its osm id in `_fast` (`{"card": True, "osm": ...}`), the only route a hidden argument reaches a handler. In `edits.py`'s `name_stop`, an `osm` from `_fast` is used when no `ref` gave one. `apply_answer` already learns the place, or skips it for a street.
- [ ] **Step 4:** Run both suites → pass.
- [ ] **Step 5:** Commit `fix(location): a map letter on the card learns the place`.

### Task 3: An open trip is at most pending

**Files:**
- Modify: `apps/vault-server/src/services/location/card.py` (`_trip_state`, its call in `card`)
- Test: `apps/vault-server/tests/test_location_card.py`

- [ ] **Step 1: Test.** `test_an_open_trip_is_never_approved`: an open trip (no `back_at`) whose leg is ✕'d and every stop ✓'d → `card["state"] == "pending"`. The same trip once closed → `"approved"`.
- [ ] **Step 2:** `pytest tests/test_location_card.py -q` → fails.
- [ ] **Step 3:** `_trip_state(deps, rec, cache, name, open_: bool)`; `approved` only when not `open_`. The caller passes `trip.back_at is None`.
- [ ] **Step 4:** → pass.
- [ ] **Step 5:** Commit `fix(location): a trip still out never shows as approved`.

### Task 4: Breadcrumbs, look b

**Files:**
- Modify: `apps/telegram-bot/src/formatters/breadcrumbs.ts` (look b only)
- Delete: `apps/telegram-bot/src/state/crumb-style.ts`
- Modify: `apps/telegram-bot/src/formatters/trip-screens-rich.ts` (`tripPath`; drop `dayCrumb`)
- Modify: `apps/telegram-bot/src/formatters/trip-card-rich.ts` (`tripPath(card)` first)
- Modify: `apps/telegram-bot/src/formatters/block-edit-rich.ts` (path `day / block`; the `← back` button goes)
- Test: `apps/telegram-bot/tests/formatters/breadcrumbs.test.ts` (new), `trip-screens-rich.test.ts`, `trip-card-rich.test.ts`, `block-edit-rich.test.ts`

**Interfaces:**
- Produces: `breadcrumbs(path: Crumb[]): string`, `interface Crumb { label: string; data?: string }`; `tripPath(card: TripCard, opts?: { stop?: number; leaf?: string }): string`.

- [ ] **Step 1: Tests.**
  - `breadcrumbs`: `[{label:"Sun 6 Dec",data:"day:2026-12-06"},{label:"Bike ride",data:"tc:x"},{label:"Sauna"}]` → one `<td><tg-button-row>` holding exactly two buttons labelled `Sun 6 Dec ›` and `Bike ride ›` with those data and no `style`, then `<td><b>Sauna</b></td>`. One step only → no button row. A label `"<Dog & cat> walk around the long park"` → escaped and cut to 17 chars + `…` (Review Focus 4).
  - Screens: the path of each screen in the spec's table (card: `day / trip`; stop: `/ stop`; name / times / split: `/ Name`, `/ Times`, `/ Split`; trip menu `/ Edit`; not right `/ Not right`; leg or gone `/ Leg`, `/ Gone`). An unnamed stop is `Stop 2`; an unnamed trip `Trip`. No screen contains `↑`. The stop step's data is `ed:p<i>` and the trip's `bk`, at the card's version.
  - Block edit: starts with the path `<day> ›` (data `day:<date>`) then `<b><block title></b>`; no `← back` button.
- [ ] **Step 2:** `TELEGRAM_BOT_TOKEN=x AUTHORIZED_USER_ID=1 npx vitest run tests/formatters` → the new and changed tests fail.
- [ ] **Step 3:** Reduce `breadcrumbs` to look b and delete the style switch. Keep `tripPath` from the prototype. In `block-edit-rich.ts`, put `breadcrumbs([{label: longDay(date), data: \`day:${date}\`}, {label: block.title}])` first, where `longDay` is moved from `trip-screens-rich.ts` into `breadcrumbs.ts` and exported; drop the `← back` button.
- [ ] **Step 4:** Same command, then the whole bot suite and `npx tsc --noEmit -p .` → pass.
- [ ] **Step 5:** Commit `feat(bot): breadcrumbs on every trip screen and the block edit screen`.

### Task 5: The question and the home message are card screens

**Files:**
- Modify: `packages/shared-types/src/location.ts` (`LocationNotify.trip_id`, `.stop`)
- Modify: `apps/telegram-bot/src/callbacks/trip-card.ts` (`sendTripScreen`, `screenForStop`, exported `cardScreen`)
- Modify: `apps/telegram-bot/src/conversations/location.ts` (`deliverAsCard`, `deliver`)
- Test: `apps/telegram-bot/tests/conversations/location.test.ts`

**Interfaces:**
- Consumes: Task 1's `trip_id` / `stop`; Task 4's `tripPath` (through the screens).
- Produces: `sendTripScreen(ctx: Context, card: TripCard, screen: TripScreen): Promise<void>`; `screenForStop(card: TripCard, stopId: string | null | undefined): TripScreen`; `deliverAsCard(ctx: Context, item: LocationNotify): Promise<boolean>`.

- [ ] **Step 1: Tests** (in the "trip messages riding back on the response" block, mocking `api.tripCard`, `api.tripMap` and the rich send):
  - a question item with `trip_id` and `stop` and the card on → `tripCard` fetched, one map-led rich message sent whose HTML has the stop screen (`What's this stop?`) and the path, no receipt sent, item acked, the receipt's `open_question` armed;
  - an arrival item → the trip card is sent (its menu `✓ All right`), acked;
  - a question whose stop is not on the card (Review Focus 1) → the card is sent;
  - `tripCard` rejects (Review Focus 2) → the receipt is sent and acked, and the warning log has no coordinates;
  - a notice item (Review Focus 3), and any item with `TRIP_CARD` off → the receipt, `tripCard` not called.
- [ ] **Step 2:** `TELEGRAM_BOT_TOKEN=x AUTHORIZED_USER_ID=1 npx vitest run tests/conversations/location.test.ts` → fail where the prototype differs.
- [ ] **Step 3:** Keep the prototype's code; fix whatever the tests show. The open question is armed after either send, as now.
- [ ] **Step 4:** Whole bot suite and `tsc` → pass.
- [ ] **Step 5:** Commit `feat(bot): the stop question and the home message open on the card, with the map`.

### Task 6: Sandbox commands and parked sandbox fixes

**Files:**
- Modify: `apps/telegram-bot/src/commands/try-trip.ts` (drop `/crumbs`; header comment)
- Modify: `infra/sandbox/sandbox.sh:128` (skip `partial.*`)
- Modify: `docs/sandbox.md:33`, `docs/specs/2026-12-07-trip-card-sandbox-design.md:95` (downloads)
- Test: `apps/vault-server/tests/test_sandbox_script.py`, `apps/telegram-bot/tests/commands/try-trip.test.ts` (new)

- [ ] **Step 1: Tests.** Sandbox: a live map folder holding `israel.osm.pbf` and `partial.israel.osm.pbf` → after `snapshot`, only `israel.osm.pbf` is linked. Bot: with `MAZKIR_SANDBOX` unset, `tryTripCommand` handles no `/try_stop`; with it `"1"` (module re-imported), `/try_stop` sends the stop screen of the newest trip with a stop and calls no ack.
- [ ] **Step 2:** Run both → fail.
- [ ] **Step 3:** In the snapshot loop, skip a basename starting `partial.`. Remove `/crumbs`. Docs: the map is downloaded in the sandbox only when the snapshot has none.
- [ ] **Step 4:** Both → pass.
- [ ] **Step 5:** Commit `fix(sandbox): skip a half-downloaded map; /try_stop and /try_home`.

### Task 7: Docs, full suites, sandbox pass

**Files:** `CLAUDE.md` (the trip card bullet: messages as card screens, breadcrumbs, the `notify[]` item fields in the `POST /locations/points` line, `/try_stop` in the sandbox commands), `docs/sandbox.md` (the two commands), `docs/README.md` (index the spec and plan).

- [ ] **Step 1:** Edit the docs.
- [ ] **Step 2:** `cd apps/vault-server && venv/bin/python -m pytest tests/ -q` and the whole bot suite and `tsc` for the bot, shared-types and webapp → all pass.
- [ ] **Step 3:** Restart the sandbox from this worktree (`down`, wait for port 8001, `up`); `/try_stop` and `/try_home` in the test chat for the owner's phone check.
- [ ] **Step 4:** Commit `docs: trip messages with maps and breadcrumbs`.
