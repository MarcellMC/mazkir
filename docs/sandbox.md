# The sandbox

A safe copy of Mazkir for trying out changes to how the bot looks and behaves. It runs your
branch's real code against a copy of your data, with its own test bot. Nothing it does can reach
your live vault, your live data or Google Calendar.

**Rule:** any change to how the bot looks or behaves is tried here, from a worktree, before a PR.
Use the real code. Do not build a throwaway prototype in another language. Never try it on live
data and never in the main checkout.

Design: [`specs/2026-12-07-trip-card-sandbox-design.md`](specs/2026-12-07-trip-card-sandbox-design.md)
(section 3). Plan: [`plans/2026-12-07-trip-card-sandbox.md`](plans/2026-12-07-trip-card-sandbox.md).

## What it is

| Piece | Where |
|---|---|
| Script | `infra/sandbox/sandbox.sh` |
| The copy of your data | `~/dev/mazkir-sandbox/` (`data/`, `memory/`, `logs/`), outside every repo |
| Secrets | `~/.config/mazkir/sandbox.env` (mode 600): the test bot's token and `AUTHORIZED_USER_ID` |
| Server | your worktree's `apps/vault-server`, on port 8001 |
| Bot | your worktree's `apps/telegram-bot`, talking to that server |

The first `up` creates `sandbox.env` from `~/.config/mazkir/sandbox-bot-token` (the token) and the live bot's `.env` (`AUTHORIZED_USER_ID`). See
`infra/sandbox/sandbox.env.example` for the shape.

## What it guarantees

- **No Google at all.** Calendar sync is off, so nothing reads or writes Google. Calendar blocks
  you see come only from the snapshot.
- **Data stays in the copy.** The vault, events, locations, logs and audit log all point into
  `~/dev/mazkir-sandbox/`. The map's finished files are hard-linked, not copied (never the live
  updater's lock, its `.part` files or a `partial.*` download). The map is downloaded there only
  when the snapshot has none.
- **No coding sessions.** The vault repo and session paths point into the copy, and the server
  refuses `propose_coding_session` in the sandbox: a session would branch from the live repos.
- **The trip card is on.** The sandbox bot runs with `TRIP_CARD=on`, whatever the live `.env`
  says (it is on by default everywhere since 2026-12-10). To try the old `/day`, run `TRIP_CARD=off infra/sandbox/sandbox.sh up`.
- **A separate bot.** It uses the test token, so replies and server notices go to the test chat.
- **Guards.** `up` refuses to start, and says why, if the calendar switch is on, the token is the
  live one, any path points into the live data or vault, the worktree is the main checkout, or the port (8001, or `MAZKIR_SANDBOX_PORT`) is busy. `check` runs the same tests. The port check matters when you try two worktrees at once. The
  server checks the same things on start-up (`MAZKIR_SANDBOX=1`), so a wrong `.env` cannot slip
  past the script.
- **Traces are easy to tell apart.** The sandbox sets `OTEL_SERVICE_NAME` to
  `vault-server-sandbox` and `telegram-bot-sandbox`. Filter on those names in Phoenix.

## The loop

1. Make a worktree for your branch and work there.
2. `infra/sandbox/sandbox.sh snapshot` copies the live data into the sandbox. It replaces what was
   there, so it is also how you reset.
3. `infra/sandbox/sandbox.sh up` (run it inside the worktree). It checks the guards, then starts
   the server and the bot.
4. Try it in the test chat. Edit code; both apps reload.
5. `infra/sandbox/sandbox.sh status` and `infra/sandbox/sandbox.sh logs [server|bot]` show what is
   running and the last lines of each log.
6. Commit. Then `infra/sandbox/sandbox.sh down`. It stops only the processes the sandbox started.

**Fresh data with one tap.** In the sandbox, `/day`'s ⟲ button does more than on the live bot:
it copies the live data in again and restarts the sandbox server on it (in the worktree `up` used),
then redraws the day. The bot keeps running, so the chat stays where it was. From a shell it is
`infra/sandbox/sandbox.sh refresh`. It is a `snapshot` like any other: whatever you did in the
sandbox since the last one is replaced.

Other commands: `env` prints the sandbox settings (never the token). `check [worktree]` runs the
guards and exits non-zero if one fails. `--help` lists everything.

## Trip messages without a live location

The sandbox gets no live location, so Mazkir never asks about a stop there. Two sandbox-only
commands in the test chat send the trip messages as they would arrive, from the copied data:

- `/try_stop [YYYY-MM-DD]`: the question at a stop, for the newest trip with a stop from that day
  back a week (an unnamed stop if it has one);
- `/try_home [YYYY-MM-DD]`: the message when you get home, for the same trip.

They exist only when `MAZKIR_SANDBOX=1`, and acknowledge nothing in the outbox. The sandbox bot
lists them in its command menu.

## Things that have bitten us

- **One poller per bot token.** Telegram allows only one process reading a token at a time. Do not
  run the sandbox bot and any other bot on the test token together. To run only the server, use
  `infra/sandbox/sandbox.sh up --no-bot`.
- **Never run `up` against real data from a test or an agent.** Tests of the sandbox scripts use
  stubs and temporary directories. Overrides for that: `MAZKIR_SANDBOX_ROOT`, `MAZKIR_LIVE_ROOT`,
  `MAZKIR_SANDBOX_PORT`, `SANDBOX_PYTHON`.
- **`down` is narrow.** It stops what this sandbox started and nothing else.
- **No Google means a thin calendar.** If a block is not in the snapshot, it will not appear.
- **The map may rebuild once.** If the snapshot was taken before the live server rebuilt the map
  for a newer `INDEX_VERSION`, the sandbox server rebuilds it in its own folder on its first clock
  tick (about a minute and ~1 GB of temporary disk), which replaces only the sandbox's links. The
  live files are untouched. Until it finishes, cards show no map. Run `snapshot` again after the
  live rebuild to skip it.
- **Model calls are real and cost money.** The sandbox agent answers typed messages with the same
  models as live. Other outside services (image generation, Wikimedia) still work too. Only Google
  is cut off.
- **Past conversations come along.** `snapshot` copies all of `memory/`, including saved
  conversations, so the sandbox agent remembers the live chat. Only the tool-call history in
  `logs/` starts empty.
