"""Startup guard for the sandbox (MAZKIR_SANDBOX=1).

A sandbox runs the real server on a copy of the data with Google off. If any
setting still reaches the live data or Google, refuse to start. Messages name
the setting only, never its value.
"""
from __future__ import annotations

import os
from pathlib import Path

PATH_SETTINGS = (
    "vault_path",
    "skills_dir",
    "media_path",
    "events_data_path",
    "location_data_path",
    "timeline_data_path",
    "location_map_path",
    "logs_dir",
    "coding_tasks_data_path",
)

AUDIT_ENV = "MAZKIR_AUDIT_LOG_PATH"


def _default_live_root() -> Path:
    return Path(os.environ.get("MAZKIR_LIVE_ROOT", Path.home() / "dev" / "mazkir"))


def _is_live(path, live_dirs: list[Path]) -> bool:
    resolved = Path(path).expanduser().resolve()
    return any(resolved == d or resolved.is_relative_to(d) for d in live_dirs)


def problems(settings, live_root: Path | None = None) -> list[str]:
    root = Path(live_root if live_root is not None else _default_live_root()).expanduser().resolve()
    live_dirs = [root / "data", root / "memory"]
    found: list[str] = []

    if getattr(settings, "enable_calendar_sync", False):
        found.append("ENABLE_CALENDAR_SYNC is on, so the sandbox would write to Google")

    for name in PATH_SETTINGS:
        value = getattr(settings, name, None)
        if value is not None and _is_live(value, live_dirs):
            found.append(f"{name} points into the live data")

    audit = os.environ.get(AUDIT_ENV)
    if not audit:
        found.append(f"{AUDIT_ENV} is not set, so the audit log would go to the live logs")
    elif _is_live(audit, live_dirs):
        found.append(f"{AUDIT_ENV} points into the live data")
    return found


def enforce(settings) -> None:
    if os.environ.get("MAZKIR_SANDBOX") != "1":
        return
    found = problems(settings)
    if found:
        raise RuntimeError("; ".join(found))
