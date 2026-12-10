# Trip messages with maps, breadcrumbs, and parked fixes

Status: draft for the owner's approval (2026-12-10). The prototype is on branch
`feat/trip-messages-map` and was looked at in the sandbox (`/try_stop`, `/try_home`, `/crumbs`).

## Why

The messages Mazkir sends about a trip are hard to answer without a map. The question at a stop
names a place in words ("by X, in Y"). The message on getting home lists the trip as text. The
trip card (2026-12-07) already draws the same trip with its map and every edit, but you only reach
it from `/day` → ✎. The owner said the location messages "are not very useful without the map".

The owner also wants one way of finding your place on every screen: breadcrumbs, `day / trip / stop`.

## What this pack is

1. The question at a stop is the stop's own screen, with its map.
2. The message when you get home is the trip card, with its map.
3. Breadcrumbs on every trip screen, and on a `/day` block's edit screen.
4. Four small parked fixes.

## Not in this pack

- **What you did at a stop.** The trip-activities design (`2026-12-10-trip-activities-design.md`)
  §1, §2 and §4–§7 stay deferred: the new stop screen keeps today's suggestions (the guesses about
  the place, then the map letters). The owner's call (2026-12-10): "Keep the guesses for now".
- **Legs and how you moved**, and **the new `/day`** (a day map, folding sections, ⌂ as the root).
- **The trip message under an agent reply.** When you fix a trip by talking, the agent's
  `edit_trip` still draws the trip as a receipt under its reply (`turn_receipts.py`). **(My call:**
  it is not a location message, and nobody asked for it to change.)

## 1. The question at a stop is the stop screen

When Mazkir wants to know what a stop was, it sends a new message that is the trip card's stop
screen (`stopScreen`), exactly as `/day` → ✎ → a stop draws it:

- the stop's map first, with the nearby places as lettered pins;
- the breadcrumbs (§3): `Today's day / <trip> / Stop 2`;
- `Stop 2 of 3 · unnamed ○`, its times (`– now` while you are still there), and `Nearby: A … · B …`;
- **What's this stop?**, then the suggestions as buttons: the guesses about the place, then the map
  places not already guessed (as `A · <label>`), two to a row;
- the stop buttons: ✎ Name it, ⏱ Times, ✂ Split, ⇄ Join with previous, 🗑 Remove, Just a pause.

Every tap works as it does on the card: it applies at once and redraws **this** message. The
breadcrumbs take the same message to the trip card or to `/day`.

A **typed answer** still works with no tap: the open question is armed after the send, with the
same words the receipt question armed today.

**"Later" goes away.** The message stays in the chat, and the stop is one tap away from `/day` or
the card. The owner agreed (2026-12-10).

**A stop you are still at.** The map shows the points so far. An open trip's map is never served
from the bot's `file_id` cache (as on the card today), so each tap draws it as it is now.

**What the server sends.** Each `notify[]` item gains `trip_id` (null for a notice) and, for a
question, `stop` (the stop id). The bot fetches the card (`GET /locations/trips/{id}/card`), picks
the stop by id, and draws it. If the stop is no longer on the card (removed or merged meanwhile),
it draws the card instead.

## 2. The message when you get home is the trip card

The home message is the trip card (`tripCardRich`) with the trip's map: the breadcrumbs, the name,
its length and `home … ago`, the tree of stops and legs with their row buttons, and the menu
(✓ All right, ✕ Not right, ✎ Edit trip, ↶ Undo).

A stop still unanswered shows as ○ in the tree, and its ✎ opens the stop screen with its
suggestions. This replaces the arrival receipt's re-asked question **(my call:** the card already
shows every unanswered stop, and a second question would duplicate it**)**.

## 1–2. Both messages

- **Only with the trip card on.** With `TRIP_CARD=off`, both are the receipts of today.
- **When drawing fails** (the card route fails, the trip is gone), the bot sends today's receipt,
  so no question is lost. The item is acknowledged only after one of the two is sent, as now.
- **Old messages keep working.** A receipt already in the chat keeps its `trip:` buttons.
- **No coordinates** reach the bot: the card and the map image carry none, as today.

## 3. Breadcrumbs

Every trip screen starts with the path to it. The owner picked look **b** in the sandbox
(2026-12-10):

```
[Sun 6 Dec ›] [Bike ride ›]  **Sauna**
```

- Every step except the last is a pill button whose label ends in ` ›`, all in one button row in
  one table cell. A tap redraws that screen in the same message.
- The last step is where you are, in bold text in the next cell, not a button.
- The paths:

| Screen | Path |
|---|---|
| Trip card | day / trip |
| Stop screen | day / trip / stop |
| Name, times, split | day / trip / stop / Name · Times · Split |
| Trip menu (✎ Edit trip) | day / trip / Edit |
| What's not right | day / trip / Not right |
| A leg or a part that is gone | day / trip / Leg · Gone |
| A `/day` block's edit screen | day / block |

- **Labels.** The day is `Sun 6 Dec`: the calendar day the trip left, which is the `/day` it is drawn
  on (R30). The trip is its name, or `Trip`. A stop is its name, or `Stop <n>`. A block is its
  name. A label over 18 characters is cut to 17 plus `…`.
- **Taps.** The day is `day:<date>`. The trip is the card's `bk`, and the stop its `ed:p<i>`, at the
  card's version, so a stale path is refused like any other stale tap. On the block edit screen
  the day step goes back to `/day` (today's back button).
- The `↑ Trip`, `↑ Stop n` and `↑ <day>` buttons are gone: the breadcrumbs replace them.
- `/day` itself has no breadcrumbs: it is the top.

## 4. Parked fixes

1. **A map letter teaches the place.** Picking a map place (A–E) on the stop or name screen names
   the stop **and** saves that map place as yours, with its OSM id, exactly as tapping a map
   option in today's question does (`pipeline._answer`, `osm=`). The next stop there is known
   without asking. (Ruling R27 of the trip-card build left this out.)
2. **An open trip never shows as approved.** While you are still out, ✕ on the leg you are on and
   ✓ on every stop made the card call the whole trip approved. A trip that is still open is at
   most pending.
3. **The sandbox snapshot skips a half-downloaded map.** `sandbox.sh snapshot` hard-links
   `data/map/*.osm.pbf`, which also matches the updater's `partial.<name>.osm.pbf`. It leaves
   `partial.*` out.
4. **The sandbox doc is right about downloads.** `docs/sandbox.md` says the map is never
   downloaded there. It is, when the snapshot has no map. The doc says so.

## Trying it in the sandbox

The sandbox gets no live location, so nothing in it ever asks about a stop. Two sandbox-only bot
commands stay, so the messages can be looked at **(my call)**:

- `/try_stop [YYYY-MM-DD]` sends the question at a stop for the latest trip with a stop, from that
  day back a week (an unnamed stop if it has one);
- `/try_home [YYYY-MM-DD]` sends the home message for the same trip.

They are registered only when `MAZKIR_SANDBOX=1`. They read and send only; they acknowledge no
outbox item. The prototype's `/crumbs` look switch goes: look b is the only look.

## Left to the builder

- How the bot shares the drawing code between a tap (edit in place) and a new message (send). The
  prototype exports `sendTripScreen`, `screenForStop` and `cardScreen` from `callbacks/trip-card.ts`.
- How the server passes the stop id: the prototype reads it from the outbox key `q:<trip>:<stop>`;
  storing it on the item is cleaner.
- How the map letter reaches the place store (a new edit argument, or the card route looking the
  letter up again).
- Tests, including updating `test_location_outbox.py::test_serve_shape` and the screen tests that
  look for `↑` buttons.

## My calls, for the owner to check

- The trip message under an agent reply stays a receipt.
- The home card replaces the arrival message's re-asked question.
- `/try_stop` and `/try_home` stay in the sandbox.
- A block's edit screen in `/day` gets `day / block`. The owner did not object when it was proposed,
  but did not say yes either.
