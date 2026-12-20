"""sandbox.sh: env, check and snapshot. Never starts a server or a bot."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "infra" / "sandbox" / "sandbox.sh"
SENTINEL = "sentinel-token-123:ABCdef"


@pytest.fixture
def world(tmp_path):
    home = tmp_path / "home"
    live = tmp_path / "live"
    sb = tmp_path / "sandbox"
    (home / ".config" / "mazkir").mkdir(parents=True)
    (live / "apps" / "telegram-bot").mkdir(parents=True)
    (live / "apps" / "vault-server").mkdir(parents=True)
    secrets = home / ".config" / "mazkir" / "sandbox.env"
    secrets.write_text(f"TELEGRAM_BOT_TOKEN={SENTINEL}\nAUTHORIZED_USER_ID=42\n")
    secrets.chmod(0o600)
    # a worktree that borrows the real source and the current interpreter
    wt = tmp_path / "wt"
    (wt / "apps" / "vault-server").mkdir(parents=True)
    for name in ("src", "scripts"):
        (wt / "apps" / "vault-server" / name).symlink_to(REPO / "apps" / "vault-server" / name)
    env = {
        **os.environ,
        "HOME": str(home),
        "MAZKIR_LIVE_ROOT": str(live),
        "MAZKIR_SANDBOX_ROOT": str(sb),
        "SANDBOX_PYTHON": sys.executable,
        "MAZKIR_SANDBOX_PORT": "18999",
    }
    for k in ("TELEGRAM_BOT_TOKEN", "AUTHORIZED_USER_ID", "ENABLE_CALENDAR_SYNC", "MAZKIR_SANDBOX", "TRIP_CARD"):
        env.pop(k, None)
    return {"env": env, "live": live, "sb": sb, "wt": wt, "home": home}


def run(world, *args):
    return subprocess.run(
        [str(SCRIPT), *args], env=world["env"], capture_output=True, text=True, timeout=60
    )


def test_env_points_everything_into_the_sandbox(world):
    out = run(world, "env")
    assert out.returncode == 0
    values = {}
    for line in out.stdout.splitlines():
        if line.startswith("export ") and "=" in line:
            k, v = line[len("export "):].split("=", 1)
            values[k] = v
    sb = str(world["sb"])
    for name in (
        "VAULT_PATH", "MAZKIR_SKILLS_DIR", "MEDIA_PATH", "EVENTS_DATA_PATH",
        "LOCATION_DATA_PATH", "TIMELINE_DATA_PATH", "LOCATION_MAP_PATH", "LOGS_DIR",
        "CODING_TASKS_DATA_PATH", "MAZKIR_AUDIT_LOG_PATH", "MAZKIR_VAULT_REPO_PATH", "AGENT_SESSIONS_ROOT",
    ):
        assert values[name].startswith(sb + "/"), name
    assert values["ENABLE_CALENDAR_SYNC"] == "false"
    assert values["MAZKIR_SANDBOX"] == "1"
    assert values["LOCATION_MAP_MAX_AGE_DAYS"] == "100000"
    assert values["OTEL_SERVICE_NAME"].endswith("-sandbox")
    assert values["TRIP_CARD"] == "on"


def test_env_never_prints_the_token(world):
    out = run(world, "env")
    assert SENTINEL not in out.stdout + out.stderr
    assert "TELEGRAM_BOT_TOKEN=<from sandbox.env>" in out.stdout


def test_help_lists_every_subcommand(world):
    for flag in ("--help", "help"):
        out = run(world, flag)
        assert out.returncode == 0
        for cmd in ("snapshot", "env", "check", "up", "down", "status", "logs", "refresh", "--no-bot"):
            assert cmd in out.stdout


def test_check_passes_for_a_clean_worktree(world):
    out = run(world, "check", str(world["wt"]))
    assert out.returncode == 0, out.stderr


def test_check_refuses_main_checkout(world):
    out = run(world, "check", str(world["live"]))
    assert out.returncode != 0
    assert "main checkout" in out.stderr


def test_check_refuses_live_token(world):
    (world["live"] / "apps" / "telegram-bot" / ".env").write_text(
        f"TELEGRAM_BOT_TOKEN={SENTINEL}\n"
    )
    out = run(world, "check", str(world["wt"]))
    assert out.returncode != 0
    assert "live bot token" in out.stderr
    assert SENTINEL not in out.stdout + out.stderr


def test_snapshot_copies_and_excludes(world):
    live, sb = world["live"], world["sb"]
    files = {
        "memory/.git/x": "g",
        "memory/00-system/media/x": "m",
        "memory/10-daily/d.md": "note",
        "data/map/region-latest.osm.pbf": "pbf",
        "data/map/index.sqlite": "index",
        "data/map/ways.sqlite": "ways",
        "data/map/meta.json": "{}",
        "data/map/.update.lock": "",
        "data/map/index.sqlite.part": "half",
        "data/map/partial.region-latest.osm.pbf": "half a download",
        "data/events/e.json": "[]",
        "data/places.json": "{}",
        "data/logs/tool-calls.jsonl": "live log",
    }
    for rel, body in files.items():
        p = live / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    out = run(world, "snapshot")
    assert out.returncode == 0, out.stderr
    assert not (sb / "memory/.git").exists()
    assert not (sb / "memory/00-system/media/x").exists()
    assert (sb / "memory/10-daily/d.md").read_text() == "note"
    assert (sb / "data/events/e.json").exists() and (sb / "data/places.json").exists()
    for name in ("region-latest.osm.pbf", "index.sqlite", "ways.sqlite", "meta.json"):
        assert os.stat(sb / "data/map" / name).st_ino == os.stat(live / "data/map" / name).st_ino, name
    # never the live updater's lock or its half-written files: the two servers must not share them
    assert sorted(p.name for p in (sb / "data/map").iterdir()) == [
        "index.sqlite", "meta.json", "region-latest.osm.pbf", "ways.sqlite"]
    assert list((sb / "logs").iterdir()) == []
    assert not (sb / "data/logs").exists()


def _wait_for(path, seconds=15):
    import time
    end = time.time() + seconds
    while time.time() < end:
        if path.exists() and path.read_text().endswith("END\n"):
            return path.read_text()
        time.sleep(0.1)
    return path.read_text() if path.exists() else ""


def _stubs(world, tmp_path):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    out_srv, out_bot = tmp_path / "srv.out", tmp_path / "bot.out"
    py = stubs / "stubpy"
    py.write_text(
        '#!/usr/bin/env bash\n'
        f'if [ "$1" = "-m" ]; then\n'
        f'  for k in MAZKIR_SANDBOX VAULT_PATH EVENTS_DATA_PATH ENABLE_CALENDAR_SYNC LOGS_DIR MAZKIR_AUDIT_LOG_PATH; do echo "$k=${{!k:-}}"; done > "{out_srv}"\n'
        f'  echo "PWD=$PWD" >> "{out_srv}"; echo END >> "{out_srv}"\n'
        '  [ -n "${STUB_SERVER_STAYS:-}" ] && exec sleep 30\n'
        '  exit 0\n'
        'fi\n'
        f'exec "{sys.executable}" "$@"\n'
    )
    npx = stubs / "npx"
    npx.write_text(
        '#!/usr/bin/env bash\n'
        f'{{ echo "TOKEN_SHA=$(printf %s "$TELEGRAM_BOT_TOKEN" | sha256sum | cut -d" " -f1)"; '
        f'echo "URL=$VAULT_SERVER_URL"; echo "TRIP_CARD=${{TRIP_CARD:-}}"; echo END; }} > "{out_bot}"\n'
    )
    for f in (py, npx):
        f.chmod(0o755)
    world["env"]["SANDBOX_PYTHON"] = str(py)
    world["env"]["PATH"] = f"{stubs}:{world['env']['PATH']}"
    (world["wt"] / "apps" / "telegram-bot").mkdir(exist_ok=True)
    (world["sb"] / "data").mkdir(parents=True)
    live = world["live"]
    (live / "apps" / "vault-server" / ".env").write_text(
        f"ENABLE_CALENDAR_SYNC=true\nVAULT_PATH={live}/memory\nEVENTS_DATA_PATH={live}/data/events\n"
        f"LOGS_DIR={live}/data/logs\nMAZKIR_AUDIT_LOG_PATH={live}/data/logs/tool-calls.jsonl\n"
        "TELEGRAM_BOT_TOKEN=some-live-token\n"
    )
    (live / "apps" / "telegram-bot" / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=some-live-token\nVAULT_SERVER_URL=http://localhost:8000\nTRIP_CARD=off\n"
    )
    return out_srv, out_bot


def test_up_starts_children_in_the_sandbox_env(world, tmp_path):
    import hashlib
    out_srv, out_bot = _stubs(world, tmp_path)
    try:
        up = run(world, "up", str(world["wt"]))
        assert up.returncode == 0, up.stderr
        srv = dict(l.split("=", 1) for l in _wait_for(out_srv).splitlines() if "=" in l)
        sb = str(world["sb"])
        assert srv["MAZKIR_SANDBOX"] == "1"
        assert srv["ENABLE_CALENDAR_SYNC"] == "false"
        for k in ("VAULT_PATH", "EVENTS_DATA_PATH", "LOGS_DIR", "MAZKIR_AUDIT_LOG_PATH"):
            assert srv[k].startswith(sb + "/"), k
        bot = dict(l.split("=", 1) for l in _wait_for(out_bot).splitlines() if "=" in l)
        assert bot["TOKEN_SHA"] == hashlib.sha256(SENTINEL.encode()).hexdigest()
        assert bot["URL"] == "http://localhost:18999"
        assert bot["TRIP_CARD"] == "on"           # on in the sandbox, whatever the live .env says
    finally:
        run(world, "down")


def test_up_keeps_a_trip_card_value_given_on_the_command_line(world, tmp_path):
    out_srv, out_bot = _stubs(world, tmp_path)
    (world["live"] / "apps" / "telegram-bot" / ".env").write_text("TELEGRAM_BOT_TOKEN=some-live-token\nTRIP_CARD=on\n")
    world["env"]["TRIP_CARD"] = "off"
    try:
        up = run(world, "up", str(world["wt"]))
        assert up.returncode == 0, up.stderr
        bot = dict(l.split("=", 1) for l in _wait_for(out_bot).splitlines() if "=" in l)
        assert bot["TRIP_CARD"] == "off"
    finally:
        run(world, "down")


def test_snapshot_refuses_overlapping_roots(world, tmp_path):
    live = world["live"]
    for sb in (live, live / "inner", tmp_path):  # equal, inside, containing
        world["env"]["MAZKIR_SANDBOX_ROOT"] = str(sb)
        out = run(world, "snapshot")
        assert out.returncode != 0
        assert "overlap" in out.stderr
    assert not (live / "memory").exists()


@pytest.mark.parametrize("line", ['export TELEGRAM_BOT_TOKEN=' + SENTINEL, f'TELEGRAM_BOT_TOKEN = "{SENTINEL}"',
                                  f'TELEGRAM_BOT_TOKEN={SENTINEL}  # live'])
def test_live_token_forms_are_still_caught(world, line):
    (world["live"] / "apps" / "telegram-bot" / ".env").write_text(line + "\n")
    out = run(world, "check", str(world["wt"]))
    assert out.returncode != 0
    assert "live bot token" in out.stderr
    assert SENTINEL not in out.stdout + out.stderr


def test_unparseable_live_token_line_refuses(world):
    (world["live"] / "apps" / "telegram-bot" / ".env").write_text("TELEGRAM_BOT_TOKEN abc\n")
    out = run(world, "check", str(world["wt"]))
    assert out.returncode != 0
    assert "cannot be parsed" in out.stderr


def test_check_does_not_leak_settings_errors(world):
    (world["live"] / "apps" / "vault-server" / ".env").write_text("LOCATION_MAP_MAX_AGE_DAYS=leaky-value-77\n")
    out = run(world, "check", str(world["wt"]))
    assert "leaky-value-77" not in out.stdout + out.stderr


@pytest.mark.parametrize("body", [
    f"TELEGRAM_BOT_TOKEN={SENTINEL}\nTELEGRAM_BOT_TOKEN=another-token\n",     # sourcing keeps the last
    f"TELEGRAM_BOT_TOKEN=another-token\nexport TELEGRAM_BOT_TOKEN={SENTINEL}\n",
], ids=["first-line", "last-line"])
def test_live_token_on_any_declared_line_is_caught(world, body):
    for app in ("telegram-bot", "vault-server"):
        (world["live"] / "apps" / app / ".env").write_text(body)
        out = run(world, "check", str(world["wt"]))
        assert out.returncode != 0, app
        assert "live bot token" in out.stderr
        assert SENTINEL not in out.stdout + out.stderr
        (world["live"] / "apps" / app / ".env").unlink()


def test_an_unparseable_second_token_line_refuses(world):
    (world["live"] / "apps" / "telegram-bot" / ".env").write_text("TELEGRAM_BOT_TOKEN=another-token\nTELEGRAM_BOT_TOKEN abc\n")
    out = run(world, "check", str(world["wt"]))
    assert out.returncode != 0
    assert "cannot be parsed" in out.stderr


def _gone(pid, seconds=5):
    import time
    end = time.time() + seconds
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def test_refresh_restarts_the_server_on_a_fresh_copy(world, tmp_path):
    out_srv, _ = _stubs(world, tmp_path)
    world["env"]["STUB_SERVER_STAYS"] = "1"
    live, sb, wt = world["live"], world["sb"], world["wt"]
    note = live / "memory" / "10-daily" / "d.md"
    note.parent.mkdir(parents=True)
    note.write_text("old")
    assert run(world, "snapshot").returncode == 0
    try:
        assert run(world, "up", "--no-bot", str(wt)).returncode == 0
        assert _wait_for(out_srv)
        first = int((sb / "run" / "server.pid").read_text())
        (sb / "logs" / "telegram-bot.jsonl").write_text("bot log\n")   # the running bot's log
        note.write_text("new")
        st = note.stat()
        os.utime(note, (st.st_atime, st.st_mtime + 10))   # rsync skips a same-size file in the same second
        out_srv.unlink()

        out = run(world, "refresh")

        assert out.returncode == 0, out.stderr
        assert (sb / "memory" / "10-daily" / "d.md").read_text() == "new"
        srv = dict(l.split("=", 1) for l in _wait_for(out_srv).splitlines() if "=" in l)
        assert srv["MAZKIR_SANDBOX"] == "1"
        assert srv["PWD"] == str(wt / "apps" / "vault-server")         # the worktree `up` was given
        assert int((sb / "run" / "server.pid").read_text()) != first
        assert _gone(first)
        assert (sb / "logs" / "telegram-bot.jsonl").read_text() == "bot log\n"
    finally:
        run(world, "down")


def test_refresh_leaves_the_bot_running(world, tmp_path):
    _stubs(world, tmp_path)
    (world["live"] / "memory").mkdir()
    run_dir = world["sb"] / "run"
    run_dir.mkdir(parents=True)
    bot = subprocess.Popen(["sleep", "30"])
    (run_dir / "bot.pid").write_text(str(bot.pid))
    try:
        out = run(world, "refresh")
        assert out.returncode == 0, out.stderr
        assert bot.poll() is None
        assert (run_dir / "bot.pid").read_text() == str(bot.pid)
    finally:
        bot.kill()
        run(world, "down")
