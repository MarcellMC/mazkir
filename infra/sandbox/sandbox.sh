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

usage() {
  cat <<'USAGE'
usage: sandbox.sh <command>

  snapshot               copy the live data into the sandbox root (resets it)
  env                    print the sandbox environment (never the token)
  check [worktree]       run every guard, exit non-zero if any fails
  up [--no-bot] [worktree]  check, then start the server (port 8001) and the bot
  down                   stop what up started
  status                 show whether the server and bot are running
  logs [server|bot]      show the last lines of a log
  help, --help           this text
USAGE
}

read_var() { # file name -> value, without sourcing the file
  [ -f "$1" ] || return 0
  local v
  v="$(sed -n "s/^$2=//p" "$1" | head -n 1)"
  v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
  printf '%s' "$v"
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
OTEL_SERVICE_NAME=${1:-vault-server}-sandbox
VARS
}

cmd_env() {
  sandbox_vars vault-server | sed 's/^/export /'
  echo 'export TELEGRAM_BOT_TOKEN=<from sandbox.env>'
  echo 'export AUTHORIZED_USER_ID=<from sandbox.env>'
  echo '# the bot uses OTEL_SERVICE_NAME=telegram-bot-sandbox and VAULT_SERVER_URL=http://localhost:'"$PORT"
  echo '# LOCATION_INGEST, LOCATION_AWARENESS, FAST_LANE_MODE: as live'
}

apply_env() { # export the overrides (service name as $1) in this shell
  local line
  while IFS= read -r line; do export "$line"; done < <(sandbox_vars "$1")
  export TELEGRAM_BOT_TOKEN; TELEGRAM_BOT_TOKEN="$(read_var "$SECRETS" TELEGRAM_BOT_TOKEN)"
  export AUTHORIZED_USER_ID; AUTHORIZED_USER_ID="$(read_var "$SECRETS" AUTHORIZED_USER_ID)"
}

cmd_snapshot() {
  case "$(realpath -m "$SB")/" in
    "$(realpath -m "$LIVE")"/data/*|"$(realpath -m "$LIVE")"/memory/*)
      echo "refusing: the sandbox root is inside the live data" >&2; exit 1;;
  esac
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
  [ -d "$LIVE/data/map" ] && cp -al "$LIVE/data/map" "$SB/data/map"
  rm -rf "$SB/logs"; mkdir -p "$SB/logs"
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

cmd_check() {
  local wt; wt="$(realpath -m "${1:-$PWD}")"
  local bad=()
  [ "$wt" = "$(realpath -m "$LIVE")" ] && bad+=("the worktree is the main checkout")
  [ -d "$wt/apps/vault-server" ] || bad+=("no apps/vault-server in the worktree")

  local tok; tok="$(read_var "$SECRETS" TELEGRAM_BOT_TOKEN)"
  if [ -z "$tok" ]; then
    bad+=("no test bot token in sandbox.env")
  else
    local h; h="$(sha "$tok")"
    local f
    for f in "$LIVE/apps/telegram-bot/.env" "$LIVE/apps/vault-server/.env"; do
      local lt; lt="$(read_var "$f" TELEGRAM_BOT_TOKEN)"
      if [ -n "$lt" ] && [ "$(sha "$lt")" = "$h" ]; then
        bad+=("the sandbox token is the live bot token"); break
      fi
    done
  fi
  port_busy && bad+=("port $PORT is already in use")

  local py="${SANDBOX_PYTHON:-$wt/apps/vault-server/venv/bin/python}"
  if [ -x "$py" ] && [ -f "$wt/apps/vault-server/scripts/sandbox_check.py" ]; then
    local out
    out="$( ( cd "$wt/apps/vault-server"
              set -a
              [ -f "$LIVE/apps/vault-server/.env" ] && . "$LIVE/apps/vault-server/.env"
              set +a
              apply_env vault-server
              "$py" scripts/sandbox_check.py ) 2>&1 )" || bad+=("settings: $out")
  else
    bad+=("cannot run the settings guard (no venv python or sandbox_check.py)")
  fi

  if [ "${#bad[@]}" -gt 0 ]; then
    printf 'sandbox refused: %s\n' "${bad[@]}" >&2
    return 1
  fi
  echo "sandbox check ok"
}

start_bg() { # name, dir, then command...
  local name="$1" dir="$2"; shift 2
  mkdir -p "$RUN"
  setsid "$@" > "$RUN/$name.log" 2>&1 < /dev/null &
  echo $! > "$RUN/$name.pid"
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

  local srv_env bot_env
  srv_env="$LIVE/apps/vault-server/.env"; bot_env="$LIVE/apps/telegram-bot/.env"
  start_bg server "$wt" bash -c '
    cd "$1/apps/vault-server"
    set -a; [ -f "$2" ] && . "$2"; set +a
    eval "$(declare -f read_var sandbox_vars apply_env)"
    SB="$3"; SECRETS="$4"; apply_env vault-server
    exec venv/bin/python -m uvicorn src.main:app --reload --port "$5"
  ' _ "$wt" "$srv_env" "$SB" "$SECRETS" "$PORT"
  echo "server started (log: $RUN/server.log)"
  if [ "$nobot" -eq 0 ]; then
    start_bg bot "$wt" bash -c '
      cd "$1/apps/telegram-bot"
      set -a; [ -f "$2" ] && . "$2"; set +a
      eval "$(declare -f read_var sandbox_vars apply_env)"
      SB="$3"; SECRETS="$4"; apply_env telegram-bot
      export VAULT_SERVER_URL="http://localhost:$5"
      exec npx tsx watch src/index.ts
    ' _ "$wt" "$bot_env" "$SB" "$SECRETS" "$PORT"
    echo "bot started (log: $RUN/bot.log)"
  fi
}

cmd_down() {
  local n pid
  for n in bot server; do
    if [ -f "$RUN/$n.pid" ]; then
      pid="$(cat "$RUN/$n.pid")"
      kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
      rm -f "$RUN/$n.pid"
      echo "$n stopped"
    fi
  done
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
  status) cmd_status;;
  logs) shift; cmd_logs "$@";;
  help|--help|-h) usage;;
  *) usage >&2; exit 2;;
esac
