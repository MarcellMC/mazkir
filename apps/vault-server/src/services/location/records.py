"""One JSON record per trip: what the tracker saw and what Mazkir decided (plan Task 4).

`data/locations/trips/{id}.json`. Local only — a record holds the trip's
stop centres. The shape is fixed by `new_record`; every later step reads and
writes these keys.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.services.location.model import Trip

logger = logging.getLogger(__name__)

TRIP_ID = re.compile(r"^[0-9a-f]{8}$")


def new_record(trip: Trip) -> dict[str, Any]:
    return {"id": trip.id, "trip": trip.to_dict(), "closed": False, "inbox": [],
            "purpose": None, "stops": {}, "trip_question": None,
            "blocks": {}, "merged": {}, "arrival_item": None, "confirmed": False}


def version_of(rec: dict[str, Any]) -> int:
    """The record's edit version; 0 until something bumps it."""
    return int(rec.get("version") or 0)


def next_version(rec: dict[str, Any]) -> None:
    """Bump the version of a record the caller holds under its lock and is about to save.

    The trip card addresses parts by their index at a version (trip card spec
    §4.2), so anything the server does that changes the card bumps it: an
    edit, an answer, a tracker event, a part's block state.
    """
    rec["version"] = version_of(rec) + 1


def bump_version(records: "TripRecords", trip_id: str) -> None:
    """Bump a trip's version under its lock, for a writer that does not hold the record.

    Never raises: the user's action has already happened, and a missed bump
    only means a stale card is redrawn once more. Logged by type only.
    """
    try:
        with records.lock_for(trip_id):
            rec = records.get(trip_id)
            if rec is None:
                return
            next_version(rec)
            records.save(rec)
    except Exception as exc:
        logger.warning("trip version bump failed (%s)", type(exc).__name__)


class TripLock:
    """A re-entrant lock that knows whether the calling thread holds it.

    `threading.RLock` has no public owner check, and the trip-version hook
    needs one: a write made by the thread that holds the trip (the location
    writer, an edit) must not bump the version itself, because the holder
    saves its own copy of the record, with its own bump, on the way out.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._owner: int | None = None
        self._depth = 0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        got = self._lock.acquire(blocking, timeout)
        if got:
            self._owner = threading.get_ident()
            self._depth += 1
        return got

    def release(self) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._owner = None             # cleared before the lock is free, so never stale
        self._lock.release()

    def __enter__(self) -> "TripLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()

    def held_here(self) -> bool:
        return self._owner == threading.get_ident()


class TripRecords:
    def __init__(self, root: Path):
        self.dir = Path(root) / "trips"
        self._lock = threading.RLock()
        self._trip_locks: dict[str, TripLock] = {}

    def held_here(self, trip_id: str) -> bool:
        """Whether the calling thread holds this trip's lock."""
        with self._lock:
            lock = self._trip_locks.get(trip_id)
        return lock is not None and lock.held_here()

    def lock_for(self, trip_id: str) -> TripLock:
        """One lock per trip, held across read → decide → write → save.

        The worker (seconds, through a model call), a button tap and the
        agent's `set_trip_purpose` all rewrite the same record; without it
        the slower one saves a stale copy over the other's answer.
        """
        with self._lock:
            return self._trip_locks.setdefault(trip_id, TripLock())

    def _path(self, trip_id: str) -> Path | None:
        # The id builds a file path, and taps carry it from the bot.
        return self.dir / f"{trip_id}.json" if TRIP_ID.match(trip_id or "") else None

    def get(self, trip_id: str) -> dict[str, Any] | None:
        path = self._path(trip_id)
        if path is None or not path.exists():
            return None
        with self._lock:
            return json.loads(path.read_text(encoding="utf-8"))

    def save(self, rec: dict[str, Any]) -> None:
        path = self._path(rec["id"])
        if path is None:
            raise ValueError(f"not a trip id: {rec['id']!r}")
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
            tmp.replace(path)

    def delete(self, trip_id: str) -> None:
        """Remove a record: only a split's second record, when the split is taken back."""
        path = self._path(trip_id)
        if path is None:
            raise ValueError(f"not a trip id: {trip_id!r}")
        with self._lock:
            path.unlink(missing_ok=True)

    def all(self) -> list[dict[str, Any]]:
        if not self.dir.exists():
            return []
        out = []
        for path in sorted(self.dir.glob("*.json")):
            try:
                out.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return out

    def open_ids(self) -> list[str]:
        return [r["id"] for r in self.all() if not r.get("closed")]

    def on_day(self, day: dt.date, tz: str) -> list[dict[str, Any]]:
        zone = ZoneInfo(tz)
        from src.services.location.edits import trip_of

        return [r for r in self.all() if trip_of(r).left_at.astimezone(zone).date() == day]
