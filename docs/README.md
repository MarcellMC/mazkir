# Docs

Index of what lives where under `docs/`. Start at the repo root
[`CLAUDE.md`](../CLAUDE.md) for the live architecture reference; this folder
holds the design/planning history and reference material behind it.

- **`specs/`** — design docs (the "why" and "what", decided before code),
  named `YYYY-MM-DD-<topic>-design.md`. A doc that is both a design and a plan
  lives here too.
- **`plans/`** — implementation plans (the "how", task-by-task), named
  `YYYY-MM-DD-<topic>.md`.
- **`research/<topic>/`** — investigation reports and supporting notes on a
  question, not tied to a single ship (e.g. "should we adopt X").
- **`archive/`** — retired docs, kept for reference only.
- **`roadmap.md`** — the project roadmap.
- **`observability.md`**, **`technical-decisions-presentation.html`** — standalone reference docs.

There is one folder per *kind* of doc, not one per author: hand-written specs
and plans and ones written by the `superpowers` skills sit side by side in
`specs/` and `plans/`. Those skills default to `docs/superpowers/{specs,plans}/`
and the repo `CLAUDE.md` overrides that, so a file appearing under
`docs/superpowers/` means the override was missed — move it.

## Key docs

- [`roadmap.md`](roadmap.md) — project roadmap
- [`observability.md`](observability.md) — structured logs, Loki/Grafana, Phoenix tracing
- [`specs/2026-08-21-time-management-phase2-capture-design.md`](specs/2026-08-21-time-management-phase2-capture-design.md) — the parent design behind the Ship 2–5 and Fast Lane work
- [`specs/2026-09-27-fast-lane-design.md`](specs/2026-09-27-fast-lane-design.md) — the current arc
- [`specs/2026-11-10-location-trips-design.md`](specs/2026-11-10-location-trips-design.md) — location awareness: trips, stops, asking, filling the day (plan: [`plans/2026-11-10-location-trips.md`](plans/2026-11-10-location-trips.md))
- [`specs/2026-11-24-location-trip-repair-design.md`](specs/2026-11-24-location-trip-repair-design.md) — trips you can fix: every trip asks, trip tools for the agent, photos and locations looked up on the map (plan: [`plans/2026-11-24-location-trip-repair.md`](plans/2026-11-24-location-trip-repair.md))
- [`specs/2026-12-02-trip-naming-design.md`](specs/2026-12-02-trip-naming-design.md) — trips named by their best guess (pending), drawn as one trip with stops under it; plans take the times location saw
- [`sandbox.md`](sandbox.md) — the UI sandbox: try bot changes on a copy of the data, with a test bot and no Google
- [`specs/2026-12-07-trip-card-sandbox-design.md`](specs/2026-12-07-trip-card-sandbox-design.md) — trip card, map images and a UI sandbox (plan: [`plans/2026-12-07-trip-card-sandbox.md`](plans/2026-12-07-trip-card-sandbox.md))
- [`specs/2026-12-10-trip-messages-map-design.md`](specs/2026-12-10-trip-messages-map-design.md) — the stop question and the home message as card screens with maps, breadcrumbs, parked fixes (plan: [`plans/2026-12-10-trip-messages-map.md`](plans/2026-12-10-trip-messages-map.md))
- [`specs/2026-12-16-memory-cards-design.md`](specs/2026-12-16-memory-cards-design.md) — memory cards: one card per person, place, group or activity in `20-cards/`; habits and tasks as labels; built in four steps (plans: [`step 1`](plans/2026-12-16-memory-cards-step1.md), [`step 4`](plans/2026-12-16-memory-cards-step4.md))
- [`plans/2027-01-02-coding-handoff-project.md`](plans/2027-01-02-coding-handoff-project.md) — future update, not built: coding hand-off to the Claude project, so a thread can investigate with the real files and logs
- [`research/jev-message-routing/report.md`](research/jev-message-routing/report.md) — whether TypeSafe AI's Jev fits Mazkir's message router
- [`research/cross-midnight/report.md`](research/cross-midnight/report.md) — how apps and agents handle things that cross midnight, and an audit of Mazkir's own day rules

## Finding a doc

- Both folders sort chronologically by filename, so the newest design or plan
  is the last entry.
- Looking for the design behind a shipped feature named in `CLAUDE.md`? Check
  `specs/`.
- Looking for how something was built step-by-step? Check `plans/` — usually
  the same date prefix and topic slug as the spec, minus `-design`.
- Looking for background research behind a decision, not a design itself?
  Check `research/<topic>/`.
