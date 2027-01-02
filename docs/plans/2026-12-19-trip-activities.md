# Trip activities: build from the prototype — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Ship what the owner approved in the sandbox prototype (spec "Built from the prototype"), test-first, on `feat/trip-activities-build`.

**Architecture:**
- **Server:** a new pure-ish module `location/activities.py` gives place labels, options, defaults, names and Rename suggestions; `card.py` adds them to the card; ✓ All right stores what the card showed. Nothing new is stored until ✓.
- **Bot:** the formatters and the `tc:` handler follow the prototype screens.

**Tech Stack:** FastAPI + pytest (server), grammY + vitest (bot), `@mazkir/shared-types`.

**Spec:** `docs/specs/2026-12-10-trip-activities-design.md`, section "Built from the prototype". Reference implementation (throwaway, not to be merged): branch `feat/trip-activities` at 25cf233.

## Global Constraints

- **Position data:** no coordinate reaches a model call, span, log line, the vault, a callback or the card.
- **Proposals** reach Google only on ✓. Map lookups stay local.
- **Tests** never write `data/logs/tool-calls.jsonl`, live data or the vault.
- **Callback data:** `tc:<trip8>:<version>:<op>[:<part>[:<arg>]]`, ≤ 64 bytes; OP `/^[a-z0-9]{1,4}$/`, ARG `/^[-a-z0-9.]{1,12}$/`.
- **Text:** user text goes through `userText`; no "?" stands in for a missing name.

## Review Focus

1. **✓ All right** on a trip whose built name or ★ stop changed between draw and tap: the version check must refuse it, never store a name the user did not see.
2. **A Hebrew place or activity in a label or sentence** keeps the row left-to-right.
3. **The ✎ toggle after another bot message:** the open question is gone, so it must draw unpressed.
4. **Rest were pauses** halfway through (a stale version): it stops and redraws, never pauses a stop that moved.
5. **A trip with no back time** (still out): no length, no built name stored, ✓ refused as today.

---

### Task 1: `activities.py` — labels, options, sentences

**Files:** create `apps/vault-server/src/services/location/activities.py`, `apps/vault-server/tests/test_location_activities.py`.

**Produces:**
- `place_label(deps, rec, stop) -> tuple[str|None, "at"|"by"]`
- `history_here(deps, rec, stop) -> list[str]`
- `stop_options(deps, rec, stop) -> tuple[list[str], bool]`
- `trip_activity(purpose) -> str|None`
- `activity_of(info, place, places, trip_activity) -> str|None`
- `sentence(names) -> str|None`
- `mode_word(rec) -> str|None`
- `KIND_ACTIVITY`, `MOVING`, `AT` (regex)

**Tests** (write first):
- `sentence`: `["Coffee"]`→"Coffee"; `["Coffee","Sauna"]`→"Coffee and Sauna"; three items → "A, B and C"; five → "A, B, C and 2 more"; duplicates by `name_key` once; "Just a pause" dropped; `[]`→None.
- `trip_activity`: user_block / stop_answer name kept; a guess "Dog walk" kept (movement); a guess "Groceries" → None; no name → None.
- `place_label`:
  - stop info `place` → (place, "at");
  - a place of yours by `place_id` → "at";
  - the nearest map place at 30 m → "by";
  - at 10 m → "at";
  - nothing → (None, "at").
- `history_here`:
  - a human block covering half of a past stop 40 m away counts;
  - one 200 m away does not;
  - a proposed / dismissed / trip block does not;
  - past answers "Coffee at Lumen" → "Coffee";
  - a place name answer → nothing;
  - ranking by count, then recency;
  - older than 90 days ignored.
- `stop_options`:
  - history first, then map-kind activities, deduped, at most 3;
  - `has_default` only when history gave one;
  - the trip's own activity and movement names never an option.

### Task 2: the card carries activities

**Files:** modify `apps/vault-server/src/services/location/card.py`, `packages/shared-types/src/location.ts`, `apps/vault-server/tests/test_location_card.py`.

**Consumes:** Task 1.

**Produces:**
- **Part fields:** `activity`, `place`, `place_how`, `default`, `defaulted`.
- **Part states:** `route` added; `kind: "yours"` parts.
- **Card fields:** `built`, `source`, `mode`, `suggested`.
- **Card `name`:** the built name unless source is `answer` or the trip is approved.

**Tests:**
- An asked stop with history here becomes `pending`, `defaulted`, named after the default.
- An asked stop with only map-kind options stays `asked` with those `guesses`.
- `"Coffee at Lumen"` → activity Coffee.
- A stop named the trip's own activity → state `route`, name None.
- A human block half inside the trip → a `yours` part.
- The built name "Coffee and Sauna".
- A typed name (`answer`) is kept.
- An approved trip keeps its stored name.
- No activities → "Walk" from the legs' mode.
- No coordinates anywhere in the card (the existing walk test).
- **Update the existing test `test_unnamed_stop_is_asked`:** stored model guesses are no longer the options.

### Task 3: ✓ All right stores what was shown; Rename suggestions

**Files:**
- modify `card_edit.py` (`_settle` for the trip), `activities.py` (`suggest_names`), `api/routes/locations.py` (`POST /trips/{id}/names`);
- tests in `test_location_card_edit.py` and `test_location_activities.py`.

**Tests:**
- **Approve on a trip with a built name** stores `purpose = {name: built, source: "built"}`, then approves; the trip block is named the built name.
- **Approve on a trip with a ★ stop** names it the default (`stop info name`, `place`).
- **An `answer`-sourced name** is not touched.
- **`suggest_names`:**
  - calls the fake model once per version, and returns the cached answer on the second call;
  - drops the current name;
  - returns [] on a raise;
  - the prompt text holds no digits with a decimal point (no coordinates);
  - the route returns 404 for an unknown trip.

### Task 4: bot formatters

**Files:**
- modify `formatters/stop-label.ts` (`shortDur`, `spanMin`, `stopWord` export), `trip-tree.ts`, `trip-card-rich.ts`, `trip-screens-rich.ts`, `day-rich.ts`;
- create `state/typing.ts`;
- `open-question.ts` gets `peekOpenQuestion`.

**Tests:** in `tests/formatters/*.test.ts`. Update the old-layout assertions to the spec's screens.
- **Durations:** `shortDur` gives 28→"28m", 88→"1h 28m", 120→"2h".
- **Rows:** a row reads `20:38  Sauna <sub>1h 28m</sub>`, an open stop reads `now`, and the closing row is `└ ⌂`.
- **Row buttons:** a stop row has `›` with op `ed`, and a trip row has `〉`.
- **✎ toggle:** pressed only inside `withTyping` with a matching target.
- **Card rows:** `○ Rest were pauses` appears only with 3 or more asked stops.
- **Stop screen:** has nav `‹ Stop`, `Edit ›`, `Stop ›` and the "What did you do there?" heading; a ★ default is primary.
- **Rename screen:** loading state, then the built name and suggestions.
- **Edit trip:** split buttons carry the stop name and time.
- **/day:** rows have no end time, and a nested `yours` block is not drawn twice.

### Task 5: bot callbacks

**Files:** modify `callbacks/trip-card.ts`, `api/client.ts` (`tripNames`); tests in `tests/callbacks/trip-card.test.ts`.

**Tests:**
- **`ty` with arg `t`:** arms the times question, and the screen draws pressed.
- **A second `ty` on the same target:** toasts "Stopped waiting", leaves no open question, and draws unpressed.
- **`rp`:** pauses each asked stop through `tripEdit`, one at a time; on a refusal it stops and redraws.
- **`rn`:** draws loading, then a follow-up draws the suggestions.
- **`se`:** opens the stop Edit screen.
- **`th`:** redraws the card.
- **An answer whose origin is the card:** goes to the next asked stop.
- **`a0` on a ★ stop:** sends `name_stop` with `place`.

### Task 6: sandbox check, docs

- **Sandbox:** run `sandbox.sh up` from this worktree; smoke-render every screen on 28 Nov, 30 Nov, 6 Dec, 8 Dec and 13 Dec (temporary script, deleted after).
- **Docs:** update CLAUDE.md (the trip card bullet; the `/names` route in the endpoint list).
- **Suites:** full bot and server suites green.
