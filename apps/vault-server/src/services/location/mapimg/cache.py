"""Rendered map images, kept per trip version under data/locations/maps/ (trip card spec §5.4)."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Callable

_lock = threading.Lock()


def _version_in(name: str, trip_id: str) -> int | None:
    prefix = f"{trip_id}-"
    if not (name.startswith(prefix) and name.endswith(".png")):
        return None
    head = name[len(prefix):].split("-", 1)[0]
    return int(head) if head.isdigit() else None


def cached(root: Path, trip_id: str, version: int, view: str, stop: str | None, theme: str,
           make: Callable[[], bytes]) -> bytes:
    """The image for this trip version, rendered once; older versions of the trip's files are deleted."""
    root = Path(root)
    path = root / f"{trip_id}-{version}-{view}-{stop or 'all'}-{theme}.png"
    try:
        return path.read_bytes()
    except FileNotFoundError:
        pass
    data = make()
    with _lock:
        root.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        for old in root.glob(f"{trip_id}-*.png"):
            v = _version_in(old.name, trip_id)
            if v is not None and v < version:
                old.unlink(missing_ok=True)
    return data
