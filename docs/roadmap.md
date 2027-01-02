---
title: Mazkir - Personal AI Assistant Roadmap
created: 2026-01-06
updated: 2027-01-02
version: 3.0
status: active
tags: [project, roadmap, mazkir]
---

# Mazkir - Personal AI Assistant
## Project Roadmap

**Vision:** Natural language interface for personal productivity - manage tasks, habits, goals, and notes through conversational AI.

**Entry Point:** See `CLAUDE.md` for project overview and quick start.

---

## Current Architecture

```
User (Telegram)
     │
     ├──► telegram-bot        TypeScript + grammY (Bot API)
     │        │  HTTP
     │        ▼
     │    vault-server         FastAPI backend (port 8000)
     │        │
     │        ├──► Obsidian vault    ~/pkm/ (markdown + YAML frontmatter)
     │        ├──► Claude API        Agent loop + tool-use + memory system
     │        ├──► Google Calendar   OAuth2, habit/task scheduling
     │        ├──► Google Takeout    Location history timeline
     │        └──► OpenStreetMap     Local copy, names places at stops
     │
     └──► telegram-web-app    React + Vite + Tailwind (Mini App)
              │  HTTP
              ▼
          vault-server
```

**Monorepo:** Turborepo at `~/dev/mazkir/` with 1 Python backend + 1 TypeScript bot + 1 React webapp + shared types package.

---

## In Progress

*As of 2027-01-02.*

- [ ] **Tags: one list, used the same way everywhere.** Draft [PR #59](https://github.com/MarcellMC/mazkir/pull/59), on its third sandbox test run. Then the deploy: a vault patch and a one-off tag cleanup. (spec and plan are on the PR's branch, `feat/tags`)
- [ ] **Single menu.** The spec, the plan and a first slice are written on a local branch, `feat/menu-singleton`, and wait for a sandbox test. Receipts with undo follow in their own pull request.
- [ ] **How Mazkir reads a message: the fast lane, or something simpler (undecided).** The fast lane is merged but off by default, and its [last measurements](specs/2026-09-27-fast-lane-design.md) miss its own targets. The alternative is one agent with no router, on a newer model. A small paid comparison would settle it and is not approved yet.
- [ ] **Coding hand-off to the Claude project.** One tap in Telegram opens a thread that investigates with the real files and logs. A plan only, in [PR #61](https://github.com/MarcellMC/mazkir/pull/61); nothing is built or scheduled.

### Known bugs

- [ ] `/goals` is empty since 1 January 2027: `list_active_goals` reads only the current year's folder.
- [ ] A habit streak grows by one on every completed day, even after missed days.
- [ ] The agent can read Google's recurring habit entry as today's tick (seen 2026-11-14).

---

## Next

- [ ] **Voice messages.** Send Mazkir a voice message in Telegram and it works like a typed one: it can log time, add tasks, answer questions and answer a question Mazkir asked.
  - Today the bot does not handle voice messages at all.
  - The voice message becomes text first, then takes the same path as a typed message, so every existing feature works with it.
  - The reply shows what Mazkir heard, so a misheard word is easy to spot and correct.
  - To decide in the design: which speech-to-text to use (on this computer or a paid service), which languages it must handle, and whether the recording is kept.
- [ ] **Trips** (proposed, not approved yet):
  - suggest what you did at a stop, not only which place it was;
  - stop asking about a stop that lies inside a block already logged.

---

## Later

**Trips and location**
- [ ] Trip legs and ways of moving (needs a design)
- [ ] The owner's own words shape Mazkir's guesses about a trip
- [ ] Transit rides: waiting at a stop, ride legs, line candidates; needs real bus rides in the data first
- [ ] Location reminders: "you're passing a pharmacy" against open todos
- [ ] Addresses for people's homes, so a stop at a friend's is named silently

**Time management**
- [ ] The new `/day` (look chosen, no spec yet)
- [ ] Weekly readout: where the time went, counted by tags
- [ ] Edit several blocks in one message, with a preview to accept
- [ ] Notice things worth logging that were only mentioned in passing
- [ ] Conflict detection with existing calendar events

**Memory and data**
- [ ] Google Keep import, mapped onto the tag list (its own plan, after tags)
- [ ] Goals linked to the cards that serve them; goal milestones
- [ ] Payment tracking
- [ ] Backup and history for `data/` (time blocks, trips, places)

**Ideas**
- [ ] Streak visualizations and progress charts in the Mini App
- [ ] Health metrics integration

---

## Shipped

Newest first. Each line links to its design or pull request.

### December 2026
- [x] Two fixes: `/tasks` keeps its width; retiring a habit or task card cancels its calendar event ([PR #58](https://github.com/MarcellMC/mazkir/pull/58), merged 2027-01-02)
- [x] **Memory cards**: one card per person, place, group and activity, with tasks, places and habits moved onto cards, and a new `/tasks` ([spec](specs/2026-12-16-memory-cards-design.md))
- [x] **Trips are activities**: trip screens with maps, edited by tap ([spec](specs/2026-12-10-trip-activities-design.md))
- [x] Trip messages with maps, and breadcrumbs ([spec](specs/2026-12-10-trip-messages-map-design.md))
- [x] **Trip card and the UI sandbox** ([spec](specs/2026-12-07-trip-card-sandbox-design.md), [guide](sandbox.md))
- [x] Trips named by their best guess ([spec](specs/2026-12-02-trip-naming-design.md))
- [x] The agent knows where the owner is; parallel calendar reads no longer crash the server

### October and November 2026
- [x] Trips that can be fixed by talking ([spec](specs/2026-11-24-location-trip-repair-design.md))
- [x] Local OpenStreetMap copy that names what is at a stop ([spec](specs/2026-11-14-location-map-design.md))
- [x] **Location awareness**: trips, questions at stops, proposed blocks ([spec](specs/2026-11-10-location-trips-design.md))
- [x] Streamed replies by default
- [x] Fast lane merged, not switched on ([spec](specs/2026-09-27-fast-lane-design.md))

### August and September 2026
- [x] **Time capture, ships 1 to 5**: visible todos, the browsable `/day`, the agent's memory of its own actions, logging by talking, and inferred blocks to approve ([parent design](specs/2026-08-21-time-management-phase2-capture-design.md))
- [x] Coding sessions started from Telegram ([spec](specs/2026-08-08-agent-sessions-design.md))

### March to July 2026
- [x] Rich Telegram messages, skills, prompt caching, tracing, parallel tools and calendar sync on every write
- [x] Mini App day and week feed ([spec](specs/2026-06-20-time-management-webapp-design.md)) and asset playground
- [x] Notes: capture, search and links by talking
- [x] Photos with time and place, and persisted events
- [x] Telegram bot rewrite in TypeScript; agent loop and three-tier memory

### January and February 2026
- [x] Vault schemas and templates; tasks, habits and goals by command and by talking; streaks and tokens
- [x] Google Calendar integration
- [x] Monorepo with a separate backend

---

## Tech Stack

- **Bot**: grammY (Telegram Bot API) — TypeScript
- **Backend**: FastAPI + uvicorn — Python 3.14+
- **AI**: Claude API (Anthropic SDK) — agent loop with tool-use
- **Data**: Obsidian vault (markdown + YAML frontmatter)
- **Calendar**: Google Calendar API (OAuth2)
- **Web**: React + Vite + Tailwind (Telegram Mini App)
- **Shared Types**: `@mazkir/shared-types` (TypeScript interfaces)
- **Build**: Turborepo monorepo

---

## Key Decisions

### Decision 1: Telegram as Primary Interface
**Rationale:** Mobile-first, always available, NL input natural in chat context

### Decision 2: Obsidian as Data Layer
**Rationale:** Plain markdown, offline-first, full ownership, powerful linking

### Decision 3: Claude for Understanding Messages
**Rationale:** Flexible NL understanding, can handle ambiguity, easy to extend

### Decision 4: Monorepo with Separate Backend
**Rationale:** Clean separation of concerns, vault-server owns all business logic, telegram client is a thin UI layer. Enables future clients (web, CLI) without duplicating logic.

### Decision 5: Google Calendar for Time Management
**Rationale:** Already in use, good mobile app, integrates with other tools

---

## Version History

| Version | Date | Changes |
|---------|------|---------|
| 3.0 | 2027-01-02 | Rewritten around current work: in progress, next, later, shipped; voice messages added |
| 2.4 | 2026-03-03 | Telegram bot rewrite (TypeScript/grammY), shared types package, Mini App |
| 2.3 | 2026-02-28 | Monorepo migration complete, vault-server + thin telegram client |
| 2.2 | 2026-02-26 | Google Calendar integration with OAuth2, recurring events, auto-sync |
| 2.1 | 2026-02-05 | NL CRUD complete |
| 2.0 | 2026-02-05 | Major update: templates, streak tracking, token system |
| 1.0 | 2026-01-06 | Initial roadmap |

---

## Quick Links

- **Project Entry:** `~/dev/mazkir/CLAUDE.md`
- **Vault Server:** `~/dev/mazkir/apps/vault-server/`
- **Telegram Bot:** `~/dev/mazkir/apps/telegram-bot/`
- **Telegram Mini App:** `~/dev/mazkir/apps/telegram-web-app/`
- **Vault Schemas:** `~/pkm/AGENTS.md`
