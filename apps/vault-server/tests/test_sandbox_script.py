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
