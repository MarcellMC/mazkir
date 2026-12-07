"""Rendered map images under data/locations/maps/, one per trip view (trip card spec §5.4).

The name carries the trip's record version and a fingerprint of what was drawn, so an edit or a
new point renders again. The fingerprint is derived from positions: it lives only in the file name.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Callable

_lock = threading.Lock()
STALE_TMP_S = 3600


def cached(root: Path, trip_id: str, version: int, view: str, stop: str | None, theme: str,
           make: Callable[[], bytes], *, fp: str = "0") -> bytes:
    """The image for this trip version and content, rendered once.

    Writing it deletes the trip's other files for the same view, stop and theme, whatever their
    version or fingerprint, and any temp file left behind for over an hour.
    """
    root = Path(root)
    key = f"{view}-{stop or 'all'}-{theme}"
    path = root / f"{trip_id}-{version}-{fp}-{key}.png"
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
        for old in root.glob(f"{trip_id}-*-*-{key}.png"):
            if old != path:
                old.unlink(missing_ok=True)
        now = time.time()
        for leftover in root.glob(f".{trip_id}-*.tmp"):
            try:
                if now - leftover.stat().st_mtime > STALE_TMP_S:
                    leftover.unlink(missing_ok=True)
            except OSError:
                pass
    return data
