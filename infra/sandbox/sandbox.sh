#!/usr/bin/env bash
# Run a worktree's server and bot against a copy of the live data, with Google off.
# See docs/specs/2026-12-07-trip-card-sandbox-design.md section 3.
set -euo pipefail

LIVE="${MAZKIR_LIVE_ROOT:-$HOME/dev/mazkir}"
SB="${MAZKIR_SANDBOX_ROOT:-$HOME/dev/mazkir-sandbox}"
SECRETS="$HOME/.config/mazkir/sandbox.env"
TOKEN_SEED="$HOME/.config/mazkir/sandbox-bot-token"
PORT="${MAZKIR_SANDBOX_PORT:-8001}"
RUN="$SB/run"
SELF="$(realpath "$0")"

usage() {
  cat <<'USAGE'
usage: sandbox.sh <command>

  snapshot               copy the live data into the sandbox root (resets it)
  env                    print the sandbox environment (never the token)
  check [worktree]       run every guard, exit non-zero if any fails
  up [--no-bot] [worktree]  check, then start the server (port 8001) and the bot
  down                   stop what up started
  refresh                copy the live data again and restart the server on it (the bot keeps running)
  status                 show whether the server and bot are running
  logs [server|bot]      show the last lines of a log
  help, --help           this text
USAGE
}

var_pat() { printf '^[[:space:]]*(export[[:space:]]+)?%s[[:space:]]*=[[:space:]]*' "$1"; }

read_var() { # file name -> value of the first declaration, without sourcing the file
  [ -e "$1" ] || return 0
  local v
  v="$(sed -nE "s/$(var_pat "$2")//p" "$1" | head -n 1)"
  case "$v" in
    \"*) v="${v#\"}"; v="${v%%\"*}";;
    \'*) v="${v#\'}"; v="${v%%\'*}";;
    *) v="${v%%[[:space:]]#*}"; v="${v%"${v##*[![:space:]]}"}";;
  esac
  printf '%s' "$v"
}

declared_lines() { # file name -> every line that declares the variable (sourcing keeps the last)
  [ -f "$1" ] || return 0
  grep -E "^[[:space:]]*(export[[:space:]]+)?$2([^A-Za-z0-9_]|\$)" "$1" || true
}

line_unparseable() { # line name: the line declares the variable but read_var's rules cannot read it
  local raw; raw="$(printf '%s\n' "$1" | sed -nE "s/$(var_pat "$2")//p")"
  if [ -z "$raw" ]; then
    # declared with no readable "=" form, or an empty assignment
    printf '%s\n' "$1" | grep -Eq "$(var_pat "$2")\$" && return 1
    return 0
  fi
  [ -z "$(read_var <(printf '%s\n' "$1") "$2")" ]
}

overlaps() { # two paths: equal, or one inside the other
  local a b; a="$(realpath -m "$1")/"; b="$(realpath -m "$2")/"
  case "$a" in "$b"*) return 0;; esac
  case "$b" in "$a"*) return 0;; esac
  return 1
}

sha() { printf '%s' "$1" | sha256sum | cut -d' ' -f1; }

sandbox_vars() { # NAME=value lines, no secrets
  cat <<VARS
MAZKIR_SANDBOX=1
ENABLE_CALENDAR_SYNC=false
VAULT_PATH=$SB/memory
MAZKIR_SKILLS_DIR=$SB/memory/00-system/skills
MEDIA_PATH=$SB/memory/00-system/media
EVENTS_DATA_PATH=$SB/data/events
LOCATION_DATA_PATH=$SB/data/locations
TIMELINE_DATA_PATH=$SB/data/timeline
LOCATION_MAP_PATH=$SB/data/map
LOCATION_MAP_MAX_AGE_DAYS=100000
LOGS_DIR=$SB/logs
MAZKIR_AUDIT_LOG_PATH=$SB/logs/tool-calls.jsonl
CODING_TASKS_DATA_PATH=$SB/data/coding-tasks
MAZKIR_VAULT_REPO_PATH=$SB/memory
AGENT_SESSIONS_ROOT=$SB/agent-sessions
OTEL_SERVICE_NAME=${1:-vault-server}-sandbox
VARS
}

cmd_env() {
  sandbox_vars vault-server | sed 's/^/export /'
  echo 'export TELEGRAM_BOT_TOKEN=<from sandbox.env>'
  echo 'export AUTHORIZED_USER_ID=<from sandbox.env>'
  echo "export TRIP_CARD=${TRIP_CARD:-on}"
  echo '# the bot uses OTEL_SERVICE_NAME=telegram-bot-sandbox and VAULT_SERVER_URL=http://localhost:'"$PORT"
  echo '# TRIP_CARD: on in the sandbox bot, whatever the live .env says; TRIP_CARD=off sandbox.sh up wins'
  echo '# LOCATION_INGEST, LOCATION_AWARENESS, FAST_LANE_MODE: as live'
}

apply_env() { # export the overrides (service name as $1) in this shell
  local line
  while IFS= read -r line; do export "$line"; done < <(sandbox_vars "$1")
  export TELEGRAM_BOT_TOKEN; TELEGRAM_BOT_TOKEN="$(read_var "$SECRETS" TELEGRAM_BOT_TOKEN)"
  export AUTHORIZED_USER_ID; AUTHORIZED_USER_ID="$(read_var "$SECRETS" AUTHORIZED_USER_ID)"
}

cmd_snapshot() {
  if overlaps "$SB" "$LIVE"; then
    echo "refusing: the sandbox root and the live root overlap" >&2; exit 1
  fi
  mkdir -p "$SB/data" "$SB/memory"
  local d
  for d in events locations eval/location timeline actions; do
    if [ -d "$LIVE/data/$d" ]; then
      mkdir -p "$SB/data/$d"
      rsync -a --delete "$LIVE/data/$d/" "$SB/data/$d/"
    fi
  done
  [ -f "$LIVE/data/places.json" ] && cp -p "$LIVE/data/places.json" "$SB/data/places.json"
  mkdir -p "$SB/data/coding-tasks"
  rsync -a --delete --delete-excluded --exclude='/.git/' --exclude='/00-system/media/' \
    "$LIVE/memory/" "$SB/memory/"
  mkdir -p "$SB/memory/00-system/media"
  rm -rf "$SB/data/map"
  if [ -d "$LIVE/data/map" ]; then
    # Hard links to the map's finished files only: never the updater's lock or a
    # half-written *.part or partial.* download, which would tie the live server and the sandbox together.
    mkdir -p "$SB/data/map"
    local m
    for m in "$LIVE/data/map"/*.osm.pbf "$LIVE/data/map/index.sqlite" "$LIVE/data/map/ways.sqlite" \
             "$LIVE/data/map/meta.json"; do
      case "$(basename "$m")" in partial.*) continue;; esac   # the updater's download in progress
      [ -f "$m" ] && ln "$m" "$SB/data/map/"
    done
  fi
  if [ "${1:-}" = keep-bot-log ]; then
    # a refresh restarts only the server: the running bot keeps writing its own log
    find "$SB/logs" -mindepth 1 -maxdepth 1 ! -name telegram-bot.jsonl -exec rm -rf {} + 2>/dev/null || true
    mkdir -p "$SB/logs"
  else
    rm -rf "$SB/logs"; mkdir -p "$SB/logs"
  fi
  echo "snapshot done: $SB"
}

seed_secrets() {
  [ -f "$SECRETS" ] && return 0
  if [ ! -f "$TOKEN_SEED" ]; then
    echo "missing $SECRETS and $TOKEN_SEED: put the test bot's token in the second" >&2; exit 1
  fi
  local uid
  uid="$(read_var "$LIVE/apps/telegram-bot/.env" AUTHORIZED_USER_ID)"
  mkdir -p "$(dirname "$SECRETS")"
  install -m 600 /dev/null "$SECRETS"
  { printf 'TELEGRAM_BOT_TOKEN=%s\n' "$(tr -d '[:space:]' < "$TOKEN_SEED")"
    printf 'AUTHORIZED_USER_ID=%s\n' "$uid"; } > "$SECRETS"
  echo "created $SECRETS"
}

port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; }

py_for() { printf '%s' "${SANDBOX_PYTHON:-$1/apps/vault-server/venv/bin/python}"; }

# the settings guard in the env a child would get; prints only its own problem lines
guard_lines() { # worktree
  local wt="$1" py out rc=0
  py="$(py_for "$wt")"
  [ -x "$py" ] && [ -f "$wt/apps/vault-server/scripts/sandbox_check.py" ] || { echo "PROBLEM: the settings guard cannot run (no python or sandbox_check.py)"; return 0; }
  out="$( ( cd "$wt/apps/vault-server"
            set -a
            [ -f "$LIVE/apps/vault-server/.env" ] && . "$LIVE/apps/vault-server/.env" 2>/dev/null
            set +a
            apply_env vault-server
            "$py" scripts/sandbox_check.py 2>/dev/null ) 2>/dev/null )" || rc=$?
  printf '%s\n' "$out" | grep '^PROBLEM: ' || true
  if [ "$rc" -ne 0 ] && ! printf '%s\n' "$out" | grep -q '^PROBLEM: '; then
    echo "PROBLEM: the settings guard failed to run"
  fi
}

cmd_check() {
  local wt; wt="$(realpath -m "${1:-$PWD}")"
  local bad=()
  [ "$wt" = "$(realpath -m "$LIVE")" ] && bad+=("the worktree is the main checkout")
  [ -d "$wt/apps/vault-server" ] || bad+=("no apps/vault-server in the worktree")
  overlaps "$SB" "$LIVE" && bad+=("the sandbox root and the live root overlap")

  local tok; tok="$(read_var "$SECRETS" TELEGRAM_BOT_TOKEN)"
  if [ -z "$tok" ]; then
    bad+=("no test bot token in sandbox.env")
  else
    local h f lt line; h="$(sha "$tok")"
    # Every declaration, not only the first: sourcing keeps the last, and either could be the token.
    for f in "$LIVE/apps/telegram-bot/.env" "$LIVE/apps/vault-server/.env"; do
      while IFS= read -r line; do
        if line_unparseable "$line" TELEGRAM_BOT_TOKEN; then
          bad+=("the live bot token line cannot be parsed, so it cannot be compared"); continue
        fi
        lt="$(read_var <(printf '%s\n' "$line") TELEGRAM_BOT_TOKEN)"
        if [ -n "$lt" ] && [ "$(sha "$lt")" = "$h" ]; then
          bad+=("the sandbox token is the live bot token")
        fi
      done < <(declared_lines "$f" TELEGRAM_BOT_TOKEN)
    done
  fi
  port_busy && bad+=("port $PORT is already in use")

  local line
  while IFS= read -r line; do
    [ -n "$line" ] && bad+=("settings: ${line#PROBLEM: }")
  done < <(guard_lines "$wt")

  if [ "${#bad[@]}" -gt 0 ]; then
    printf 'sandbox refused: %s\n' "${bad[@]}" >&2
    return 1
  fi
  echo "sandbox check ok"
}

# Runs inside the background process, so its functions and env are this script's own.
cmd_child() { # server|bot worktree
  local kind="$1" wt="$2" f cli_trip_card="${TRIP_CARD-}"
  if [ "$kind" = server ]; then f="$LIVE/apps/vault-server/.env"; else f="$LIVE/apps/telegram-bot/.env"; fi
  set -a; [ -f "$f" ] && . "$f"; set +a
  apply_env "$([ "$kind" = server ] && echo vault-server || echo telegram-bot)"
  [ "${MAZKIR_SANDBOX:-}" = 1 ] || { echo "refusing: MAZKIR_SANDBOX is not 1" >&2; exit 1; }
  case "$(realpath -m "${VAULT_PATH:-/}")/" in "$(realpath -m "$SB")"/*) ;; *) echo "refusing: VAULT_PATH is outside the sandbox" >&2; exit 1;; esac
  [ "$TELEGRAM_BOT_TOKEN" = "$(read_var "$SECRETS" TELEGRAM_BOT_TOKEN)" ] || { echo "refusing: not the sandbox token" >&2; exit 1; }
  if [ "$kind" = server ]; then
    local py; py="$(py_for "$wt")"
    cd "$wt/apps/vault-server"
    "$py" scripts/sandbox_check.py > /dev/null 2>&1 || { echo "refusing: the settings guard failed" >&2; exit 1; }
    exec "$py" -m uvicorn src.main:app --reload --port "$PORT"
  else
    export VAULT_SERVER_URL="http://localhost:$PORT"
    # The sandbox is where the trip card is tried: on unless `up` was called with TRIP_CARD set.
    export TRIP_CARD="${cli_trip_card:-on}"
    cd "$wt/apps/telegram-bot"
    exec npx tsx watch src/index.ts
  fi
}

start_bg() { # name, worktree
  mkdir -p "$RUN"
  setsid "$SELF" _child "$1" "$2" > "$RUN/$1.log" 2>&1 < /dev/null &
  echo $! > "$RUN/$1.pid"
  printf '%s\n' "$2" > "$RUN/$1.wt"
}

cmd_up() {
  local nobot=0 wt=""
  while [ $# -gt 0 ]; do
    case "$1" in --no-bot) nobot=1;; *) wt="$1";; esac; shift
  done
  wt="$(realpath -m "${wt:-$PWD}")"
  seed_secrets
  cmd_check "$wt"
  [ -d "$SB/data" ] || { echo "no snapshot at $SB: run snapshot first" >&2; exit 1; }
  mkdir -p "$RUN" "$SB/logs"
  start_bg server "$wt"
  echo "server started (log: $RUN/server.log)"
  if [ "$nobot" -eq 0 ]; then
    start_bg bot "$wt"
    echo "bot started (log: $RUN/bot.log)"
  fi
}

stop_one() { # server|bot
  local pid
  if [ -f "$RUN/$1.pid" ]; then
    pid="$(cat "$RUN/$1.pid")"
    kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
    rm -f "$RUN/$1.pid"
    echo "$1 stopped"
  fi
}

cmd_down() {
  stop_one bot
  stop_one server
}

# The test bot's refresh button runs this: stop the server, copy the live data again, and start
# the server on it in the worktree `up` used. The bot is left alone, so the chat stays open.
cmd_refresh() {
  local wt i
  wt="$(cat "$RUN/server.wt" 2>/dev/null || true)"
  # a server started before `up` recorded its worktree: the one this script lives in
  [ -n "$wt" ] || wt="$(realpath -m "$(dirname "$SELF")/../..")"
  stop_one server
  for i in $(seq 1 50); do port_busy || break; sleep 0.2; done
  cmd_snapshot keep-bot-log
  cmd_check "$wt"
  mkdir -p "$RUN" "$SB/logs"
  start_bg server "$wt"
  echo "server restarted on the fresh copy (log: $RUN/server.log)"
}

cmd_status() {
  local n pid
  for n in server bot; do
    if [ -f "$RUN/$n.pid" ] && kill -0 "$(cat "$RUN/$n.pid")" 2>/dev/null; then
      echo "$n: running (pid $(cat "$RUN/$n.pid"))"
    else
      echo "$n: stopped"
    fi
  done
}

cmd_logs() {
  local n="${1:-server}"
  tail -n 50 "$RUN/$n.log"
}

case "${1:-help}" in
  snapshot) cmd_snapshot;;
  env) cmd_env;;
  check) shift; cmd_check "$@";;
  up) shift; cmd_up "$@";;
  down) cmd_down;;
  refresh) cmd_refresh;;
  status) cmd_status;;
  logs) shift; cmd_logs "$@";;
  _child) shift; cmd_child "$@";;
  help|--help|-h) usage;;
  *) usage >&2; exit 2;;
esac
