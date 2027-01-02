# Trips are activities, and location is evidence

**Date:** 2026-12-10
**Amends:**
- `2026-12-02-trip-naming-design.md`, items 1–3 and 7;
- `2026-12-07-trip-card-sandbox-design.md` §6, Rulings R33 and R34 in its ledger.

**Status:** approved by the owner on 2026-12-10, except §5 (legs), which is still open. §1, §2, §4 and §7 were tried as a sandbox prototype from 12 to 19 Dec and approved as it looked ("I like how the current prototype looks, let's implement it", 2026-12-19); what that settled is in "Built from the prototype" at the end, which wins where it differs from the sections above.

**Scope now:** only the part of §3 about stops ships with the trip card branch (`feat/trip-card-sandbox`). Everything else is the next version:
- §1, §2 and §4 to §7;
- nested blocks (the third bullet of §3).

§5 starts over from the owner's real multi-leg, multi-purpose trips in his history.

Calls marked **(my call)** were not discussed with the owner. They are listed again at the end so he can check them.

## Why

One evening the owner logged "Sauna" at 21:53–22:23. Mazkir had a trip covering that time, with a stop at the sports club where the sauna is. The two never met:
- the Sauna block stayed beside the trip;
- the trip's stop was named after the place;
- "Join" offered the next trip instead.

The first fix (R33) matched Sauna to the whole trip by name, which made Sauna *be* the trip. The owner's reply showed the actual model:

> Every block is an activity representation. Some of the activities involve movement.
> Location awareness helps Mazkir to infer which activity is ongoing at the particular moment.

So location never makes a kind of block of its own. It tells Mazkir two things:
- **moving or still**, which picks between an activity with movement (dog walk, bike ride, light train) and one in a place (sauna, coffee, groceries);
- **where**, which is a detail of the activity, not its name.

## The model

| Thing | What it is | Its name | Its type (`activity`) |
|---|---|---|---|
| **Trip** (an outing from home and back) | an activity block covering the whole outing | built from the activities inside it (§4) | how you moved, or a movement activity you named ("Dog walk") (§5) |
| **Stop** | an activity in one place | what you did there ("Sauna"); the place is a detail ("Sauna · Sports club") | the same as its name |
| **Leg** (the movement between stops) | an activity with movement | its type ("Bicycle", "Light train") | walking, bicycle, light train, bus, car… |
| **A block of yours inside the trip** that matches no stop | an activity nested in the trip | yours | yours |

Habits tick from the type, never from the trip's name. "Dog walk and groceries" still pays the dog-walk tokens: its trip block has `activity: "Dog walk"`. `tick_if_habit` already matches on `activity` as well as `name`.

## What changes

### 1. A stop is named by what you did, and the place is its detail

A stop's block name is the activity. Its place goes in the block's place fields (`place_id` / `place_text`, which already exist), not in its name.

Display:
- `Sauna · Sports club`
- a stop nobody has named: `? · Sports club`
- with no known place: `? · by <map place>` or `? · in <area>`, using the words the question uses today

Today an answer like "Dog walk" at Dog park Bramble names the trip "Dog walk" and the stop "Dog park Bramble". That keeps working under the new model:
- the trip's type becomes Dog walk;
- the stop is a place on the route (`· Dog park Bramble`) with no block of its own, because what you did there is the trip's own activity **(my call)**.

### 2. The question at a stop: what did you do?

When Mazkir notices you've stopped, it asks what you're doing, not where you are:
- while you're there: "What are you doing at Sports club?";
- when the stop is asked again at home: "What did you do at Sports club?".

**The options** are a few buttons (at most 3), the likeliest first and marked as the default. They come from, in order:
1. **What you've done at this place before.** These are your approved blocks that cover a past stop within the place's radius by half or more, over the last 90 days **(my call on 90)**. For Sports club that gives Sauna, Gym, Functional training, ranked by how often, then by how recently. This reads old data too: your Sauna blocks overlap old stops named "Sports club", so history exists from day one.
2. **The model's guesses** for this stop. The model gets the place's history, the map's kind for the place (a sports centre suggests gym or pool), and your words about the trip (§6).
3. If nothing is good, Mazkir asks with no buttons, as today.

Every question keeps "Just a pause", "✎ Something else" and "Later" as they are.

**The options come from one function**, with the place as input. The context cards feature (later) will give each place a card listing what can be done there, such as sauna, gym, Pilates or pool. That card becomes the first source for this function, with no other change. Cards are out of scope here.

**The default.** If you never answer, a stop whose default comes from your history at that place takes it as a pending name: shown, waiting for ✓, never counted as confirmed history until then. This is the same as trips since 2 Dec. A stop whose only options are the model's guesses stays a question **(my call)**. A stop that took its default is not asked again at home: the card shows it named, and its other options stay on its screen.

### 3. Your blocks meet location on time

A block of yours counts when it is manual or from a photo, not proposed, not dismissed, and not another trip's. Such a block, during a trip, is matched like this:
- **An open block started within 15 minutes of leaving** ("Dog walk", said as you leave) is the trip, as today.
- **Otherwise, best fit wins.**
  - **The trip** qualifies as today: the two overlap by half of the longer one.
  - **A stop** qualifies when at least half of your block lies inside it, and your block covers at least a quarter of the stop. A stop is where you were, so it runs longer than what you did there. That evening the stop was 21:37–22:57 and Sauna 21:53–22:23: a score of only 0.375 against the longer of the two. A ten-minute phone call in an hour-long stop does not qualify.
  - **Scoring:** both are scored by overlap divided by the longer of the two. The stop wins only when it scores higher than the trip.
  - A 102-minute Dog walk the length of the trip, with an 80-minute stop inside it, scores 1.0 against the trip, so it joins the trip.
- **Otherwise, a block lying at least half inside the trip** nests in it. It is drawn under the trip at its time and counts in the trip's name (§4). Nothing asks you to join it.
- Anything else stays beside the trip, as today.

**Joining a stop.** The stop takes your block's name and gets no block of its own: your block is the stop. Its place stays the stop's place. Your times are kept. A stop never reports a time disagreement, because it is expected to run longer than your block. Writing the place into your block is the next version.

A stop you already answered with an activity keeps your answer. The match runs whichever arrives first, your block or the stop. A block you log after the trip is over re-plans every trip it overlaps, through a post-hook on `create_event` and `update_event`. ✕ on the trip restores your block from the record, as today.

**Reverted:**
- R33's name-match merge (`writer._match`'s `named` clause and `_inside_ratio`), commit 3a375e6;
- R34's "⇄ Join with <block>" button (`jb`) and `card.your_blocks`.

`yours_inside` is kept and becomes the source of nested blocks.

### 4. The trip's name is built from its activities

The name lists the activities inside the trip, in time order, written as you'd say it:
- "Coffee and Sauna"
- "Dog walk and groceries"
- "Meetings, lunch and dinner"

**What goes in:**
- named stops, and blocks of yours nested in the trip;
- the trip's own type, only when it is an activity you named ("Dog walk"). A plain way of moving such as Walk or Drive is not included.

**The rules:**
- repeated names appear once;
- after three activities, the name ends "and N more" **(my call)**;
- a trip with no activities is named after how you moved ("Walk", "Bicycle and light train"). This replaces "Trip 3.2 km" **(my call)**.

The name is built by code, with no model call (owner, 2026-12-10). The model only suggests names, on the Rename screen.

**Where the name came from** (`purpose.source`) decides whether it is rebuilt when something changes:

| Source | How | Rebuilt when activities change? |
|---|---|---|
| `built` (new) | Mazkir built it | yes |
| `guess` | the home-time model guess, when nothing is named yet. A guess that is a movement activity ("Dog walk" from history) sets the trip's *type*, still pending ✓, and the name is built around it **(my call)** | yes |
| `picked` (new) | you tapped an option on the Rename screen | yes |
| `typed` (new) | you typed a name on the Rename screen, or told the agent a name | **no** |
| `user_block` | your block was the trip ("Dog walk") | yes. Your block sets the trip's *type*, and the name is built around it |

A ✓ never changes the source.

When the trip's block is a block of yours ("Dog walk", logged as you left), a rebuilt name renames that block. For example, it becomes "Dog walk and groceries" once Groceries is added. That rename is a fill like any other:
- it is held back from Google until ✓;
- it is not pinned (`_fast.inferred`);
- it never touches a name you pinned with ✎.

Your block's own name becomes its `activity` if it has none, so the habit still ticks.

**Rename screen.** The card's trip menu has **Rename**. Tapping it makes one model call, at that moment, for name suggestions (owner, 2026-12-10). The call reads:
- the trip's current activities and types;
- your words about the trip (§6);
- your history.

The screen then shows:
1. the built name, when the current name is not it;
2. up to three of the model's suggestions;
3. ✎ Type it.

If the call fails or is slow, the screen shows the built name and ✎ Type it. The suggestions are kept on the record for that card version, so going back and tapping Rename again makes no second call.

Typing a name sets it for good. The built name stays on the Rename screen as a button, so you can go back to it with one tap.

`stop_answer` (2 Dec) is no longer needed as a source. An activity answered at a stop names the trip's type (§1), and the name is built around it.

### 5. Legs carry the movement type, and you can fix each one

Each leg's type is guessed from speed, as the tracker does today (`leg.mode`):
- walk → **Walk**;
- ride → **Bicycle**;
- vehicle → **Drive**.

Mazkir cannot tell a car from a bus or a train. You fix that **(my call on the words)**.

The trip's type:
- an activity you named for the whole trip (Dog walk), if any;
- otherwise the legs' type, when all legs share one;
- otherwise none. A trip with mixed types has no `activity`, and its legs tick their own habits.

**Leg blocks.** A leg gets a block of its own only when the trip mixes types: "Bicycle 08:10–08:25 · Light train 08:30–08:55 · Walk 08:55–09:05". A trip with one type puts it on the trip's line and draws no leg blocks. That keeps a dog walk with one dog-park stop at one line plus the place **(my call)**. This replaces both of today's layouts, `_activity` and `_travel`: there is always one trip block, plus stop blocks, plus leg blocks only when the types are mixed.

**Fixing a type on the card.**
- A leg's screen, which today offers only ↑, gets type buttons: Walk, Bicycle, Light train, Bus, Drive, ✎ Type it.
- The trip menu gets **Type**, for the whole trip's type, with the same buttons plus your movement habits (Dog walk).
- A type you set is yours and is kept when the trip is rebuilt. It lives in the edits overlay, like other card edits, and undo takes it back.

### 6. Your words about the trip shape the guesses

No Describe button. You tell Mazkir in chat, during the trip or after: "work trip, meetings in a few places, then dinner". The agent acts on it:
- if you gave a name, it names the trip (`typed`);
- in every case it attaches your words to the trip.

**What happens to your words:**
- They are kept on the trip record as context. They are never shown on the card and never become the name.
- They are given to the guess model as context lines it can cite, for this trip's stop questions and its home-time guess.
- Stops not yet answered get new guesses right away, and their questions and the card are redrawn.

This needs a way for the agent to attach words to a trip: a new `edit_trip` op, `add_context`. The builder may shape it differently.

### 7. Display

**Card:**

```
[map]
Coffee and Sauna · 21:30–22:45 · 4.1 km · Drive
  Coffee · Café      21:40–21:50
  Sauna · Sports club     21:53–22:23
```

A trip with mixed types lists its legs between the stops, each with its type. The trip menu becomes:
- **Rename**, **Type**;
- Split, Join with next trip, Theme;
- ✓ All right and ✕ Not right, as today.

The one-message navigation and the removal of 🏠 (commit 62646d3) stay.

**/day** draws the same tree: the trip's row, then its stops, nested blocks and any leg blocks, indented under it in time order (`DailyBlock.trip`). ✓ or ✕ on the trip settles its parts, as today.

## Not in this change

- **Context cards** for places. §2's one-function rule is the hook for them.
- **Telling bus from train from car.** The map stores transit stops for this, and they are not used yet.
- **A change of movement with no stop between**, such as cycling straight onto the train. It stays one leg with one type. You can fix the type, but you cannot split a leg on the card **(my call)**.
- **Old trips.** Nothing is migrated. A trip's blocks are re-planned under the new rules only when something on it changes. Approved blocks are never renamed by a re-plan.
- **Two activities at one stop** (gym, then sauna). These use the stop split that already exists, and each half gets its own name.

## Left to the builder

- **Where the new source values and the leg types are stored.** They must survive `trip_of`'s overlay and undo's snapshot keys (`card_undo.KEYS`).
- **Turning names into a sentence.** This covers case ("Coffee and Sauna" against "Dog walk and groceries": names are kept as written), and how a nested block of yours that later joins a stop is counted once.
- **Batching re-guesses.** After §6, one model call per stop or one for the trip.
- **The exact wording of questions and buttons**, within §2 and §5.
- **Constraints that still hold:**
  - no coordinate reaches a model, a span, a log line, the vault or a callback;
  - proposals stay off Google until ✓;
  - map lookups stay local;
  - the work is tried in the sandbox with `TRIP_CARD` on;
  - it stays on branch `feat/trip-card-sandbox`.

## My calls, for the owner to check

1. A stop answered with the trip's own activity ("Dog walk" at the dog park) is a place on the route with no block (§1).
2. Place history looks back 90 days (§2).
3. Only a default from your own history at the place becomes a pending name. A model-only guess keeps asking (§2).
4. Best fit wins between a stop and the trip (§3).
5. A name with more than three activities ends "and N more". A trip with no activities is named after how you moved (§4).
6. Names are built by code, not by the model (§4).
7. Leg type words: Walk / Bicycle / Drive, guessed from speed (§5).
8. Leg blocks exist only when a trip mixes types (§5).
9. No splitting a leg on the card (Not in this change).

## Built from the prototype (2026-12-19)

The owner tried §1, §2, §4 and §7 in the sandbox (branch `feat/trip-activities`, kept local; revert point `proto/trip-activities-v1`) and approved them as they looked. This section records what that settled. Where it differs from the sections above, this section wins. §5 (legs) and §6 (your words) are still not built.

### Server

- **A stop's label is what you did, then where.** `Sauna · Sports club`. The place is "at" a place you know or named, or a map place within 20 m. Otherwise it is "near" the nearest map place. A stop nobody named stays "5 min stop near Corner Café" (2026-12-14).
- **An activity answered at a stop names the stop**, its place a detail (`Sauna` at Sports club). Only a movement ("Dog walk" at the dog park) still names the trip's type, as on 2 Dec.
- **A stop answered with the trip's own activity** is a place on the route (state `route`, label `· Dog park Bramble`). It has no answer buttons, only ›.
- **The options at a stop** (at most 3) come from:
  1. what you did at this place before: your own blocks covering a past stop within 75 m by half, then past answers that name an activity, over 90 days, ranked by count, then recency;
  2. the usual activity for the map kind of the two nearest map places (a fixed table: a café suggests Coffee, a sauna Sauna). This is code, not a model call.

  The model's place guesses from the arrival question are no longer buttons. Asking that model for activities instead is the next step.
- **The default.** The first option is a default only when it comes from your history at this place. A stop still asking with a default shows it as a pending name marked ★ (`defaulted`), until you ✓ it or pick another.
- **A block of yours lying at least half inside the trip**, matched to nothing else, is drawn nested in the trip (`kind: "yours"`, no buttons). It counts in the trip's name. /day does not draw it a second time.
- **The trip's name is built** from its activities when the card is drawn (§4's sentence rules: the trip's movement activity first, then the stops' and nested blocks' activities in time order). A trip with no activities is named after how it moved: Walk, Bicycle, Drive. It is not built for a name you gave (source `answer`: typed, picked on Rename, or told to the agent), nor when a block of yours is the trip (`user_block`: your words win, as since 2 Dec; this replaces §4's `user_block` row). It is also not built once the trip is approved. **Picking a Rename suggestion keeps it**, like a typed name: this replaces §4's `picked` row.
- **✓ writes what you see.** Until ✓, the stored names stay as they were, so the agent's `get_trip` and the blocks keep the stored names. ✓ All right first stores the built name (source `built`) and names each ★ stop after its default, then approves. Proposals still reach Google only on ✓.
- **Rename suggestions:** `POST /locations/trips/{id}/names`. It makes one model call per card version, cached on the record. The call sees activities, times, place names and past trip names, never a position. The suggestions come back as `suggested` on the card.

### Bot

- **Lengths, not end times.**
  - Every trip, stop and /day row is start time, name, then the length in small text (`1h 28m`).
  - A stop still going says `now`.
  - An unnamed stop's label already says its length.
  - The trip's last row is `└ ⌂ 23:10`, without the word "home".
- **Row buttons:** › opens a stop, 〉 opens a trip, and ✎ never opens anything.
- **✎ is one toggle on every trip screen.**
  - Pressed, it reads "✎ Typing…" (primary), and the screen says what Mazkir is waiting for: the name, the times, or where the split is.
  - Pressed again, it stops.
  - It stays pressed only while that question is still the chat's open question.
- **The card:**
  - the map, with `[⟲] [◐]` under it, then the crumbs;
  - the heading: the name, the date, then the length, km, the way it moved and ⌂;
  - for a trip with no name: "What was this trip?" with up to three guesses and ✎;
  - the tree;
  - the bottom rows: `[✓ All right] [✕ Not right] [○ Rest were pauses]`, then `[✎] [Rename ›] [Edit ›] [↶]`.
  - "Rest were pauses" appears only when three or more stops still ask. It pauses each of them, and ↶ takes them back one at a time.
- **Rename** draws at once with "Looking for suggestions…". The suggestions come into the same message when the model answers. Then it shows the built name, the suggestions and ✎.
- **Edit trip** is structure only:
  - "Split at a stop" buttons, each with the stop's name and time;
  - `[⇄ Join with next trip]`;
  - `[✕ Not a trip]`.
- **Not right** offers `[The name ›]`, `[It's two trips ›]` and `[✕ Not a trip at all]`.
- **The stop screen:**
  - one heading line: glyph, label, time and length;
  - "What did you do there?" ("…are you doing…" while there);
  - the options, `[✓ Right]` for a pending name, `[Just a pause]` and ✎, together;
  - the "Not X?" map places;
  - `[‹ Stop n] [Edit ›] [Stop n ›]`.
- **The stop's Edit screen** holds Times, Split, Join with previous and Remove.
- **Answering a stop you opened from the card** opens the next stop still asking, or the card when none is left.
