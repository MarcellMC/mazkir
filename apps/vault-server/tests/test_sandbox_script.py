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
    for k in ("TELEGRAM_BOT_TOKEN", "AUTHORIZED_USER_ID", "ENABLE_CALENDAR_SYNC", "MAZKIR_SANDBOX"):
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
        "CODING_TASKS_DATA_PATH", "MAZKIR_AUDIT_LOG_PATH",
    ):
        assert values[name].startswith(sb + "/"), name
    assert values["ENABLE_CALENDAR_SYNC"] == "false"
    assert values["MAZKIR_SANDBOX"] == "1"
    assert values["LOCATION_MAP_MAX_AGE_DAYS"] == "100000"
    assert values["OTEL_SERVICE_NAME"].endswith("-sandbox")


def test_env_never_prints_the_token(world):
    out = run(world, "env")
    assert SENTINEL not in out.stdout + out.stderr
    assert "TELEGRAM_BOT_TOKEN=<from sandbox.env>" in out.stdout


def test_help_lists_every_subcommand(world):
    for flag in ("--help", "help"):
        out = run(world, flag)
        assert out.returncode == 0
        for cmd in ("snapshot", "env", "check", "up", "down", "status", "logs", "--no-bot"):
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
        "data/map/f": "map",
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
    assert os.stat(sb / "data/map/f").st_ino == os.stat(live / "data/map/f").st_ino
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
        f'  echo END >> "{out_srv}"; exit 0\n'
        'fi\n'
        f'exec "{sys.executable}" "$@"\n'
    )
    npx = stubs / "npx"
    npx.write_text(
        '#!/usr/bin/env bash\n'
        f'{{ echo "TOKEN_SHA=$(printf %s "$TELEGRAM_BOT_TOKEN" | sha256sum | cut -d" " -f1)"; '
        f'echo "URL=$VAULT_SERVER_URL"; echo END; }} > "{out_bot}"\n'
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
        "TELEGRAM_BOT_TOKEN=some-live-token\nVAULT_SERVER_URL=http://localhost:8000\n"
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
