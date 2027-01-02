# Trips named by their best guess, drawn as one trip

**Date:** 2026-12-02 · **Amends:** `2026-11-24-location-trip-repair-design.md` §4 ("every trip asks") · **Approved in chat by the owner.**

## Why

From 26 Nov to 2 Dec every dog walk came home unnamed and asked "what was it?", even when
"Dog walk" was the only guess. A walk with a stop at the dog park showed three asks: a live
question at the stop, the trip question at home, and two lines to approve (the trip and
the stop). The 24 Nov rule was meant to be "never approve automatically" but was
written as "never name automatically". The owner's correction: *it should've been "don't
approve automatically", which is already true.*

## What changes

1. **The trip takes its best guess as its name.** It uses a strong guess, else a plausible one, else history
   scoring ≥ 0.75. It is stored as `purpose.source: "guess"`. The block is still a proposal: it stays
   off Google until ✓, and a guess is never confirmed history until ✓. The other guesses stay
   as buttons ("or was it…"). Only a trip with no guess at all asks "what was it?".
2. **What you did names the trip; where names the stop.** An answer at a stop with an
   activity and a place ("Dog walk" at Dog park Bramble) names the trip "Dog walk"
   (`source: "stop_answer"`) and the stop "Dog park Bramble", unless you already named the
   trip yourself.
3. **One trip, stops inside it.** A guessed name never splits a trip into legs; only your
   own words about the trip do.
4. **The arrival message is the trip on one line.** The line carries its name, its times and its length in km
   (always km, even 0.1 km). ✓ approves the whole trip and ✎ edits its block. The stops, legs and any
   unanswered stop are drawn under it (`depth: 1`); an open one carries ✎ only. A footer
   holds ✕ Not right.
5. **`/day` draws the same structure.** A trip's other blocks sit indented right after the trip's own
   block (`DailyBlock.trip`). ✓ or ✕ on the trip block settles its still-pending parts.
6. **A plan takes the times location saw.** A block written more than 5 minutes before it
   began counts as a plan. It is detected by `created_at`, which `create_event` now stamps, or by `intent: "plan"`.
   When location completes such a block, its times are replaced, held for ✓ like any other fill.
   Before this, pottery class planned for 10:00–14:00 stayed that way while it ran 10:52–15:01.
   Times you stated after the fact are still reported, never overwritten.
7. **Fewer bad buttons at a stop.** History is context for the model, never a button
   ("Dog walk" was offered at 4 am, 22 km from home). A guess naming a place of yours that
   lies beyond its radius + 50 m is dropped. A guess citing an address keeps its purpose
   without the address.

## Also fixed in the same change

- When a conversation is summarized, the messages it keeps keep their own times. Before,
  all of them were re-stamped with the time of the summary.
- The time-management skill (vault) gained three rules:
  - act only on what this message asks;
  - check `list_events` before saying something is right;
  - never promise to learn.

## Not covered

- A trip whose stop is a plan under a different name ("Stage construction work with Robin"
  vs the planned "Work with Robin (stage deconstruction)") is still not merged with it.
- Messages sent seconds apart are still handled one by one.
