"""Post-hook: an edit to a block of a location trip bumps the trip's version (trip card spec §4.2).

The trip card addresses a part by its index at a version (ruling R17), and a
leg part is ordered by its block's start time. So `update_event` moving a
leg, or `delete_event` removing one, shifts the parts after it: without a
bump, a card drawn before would edit the wrong stop. The agent and the fast
lane both reach those tools through `_execute_tool`, so one hook covers both.

A write made by a thread that holds the trip's lock (the location writer
inside `_handle_on`, an `apply_edit`) is skipped: the holder bumps on its own
final save, and a save from here would be overwritten by the holder's copy.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _trip_id(output: dict) -> str | None:
    data = output.get("data") or {}
    trip = (data.get("event") or {}).get("trip") or data.get("trip")
    return trip.get("id") if isinstance(trip, dict) else None


def trip_version_hook(params: dict, output: dict, ctx) -> None:
    """Never raises: the write has happened, and a missed bump only redraws a card once more."""
    try:
        if not isinstance(output, dict) or not output.get("ok"):
            return
        trip_id = _trip_id(output)
        if not trip_id:
            return
        from src.services.location import records as records_mod
        from src.services.location.runtime import get_runtime

        rt = get_runtime()
        if rt is None:
            return
        records = rt.deps.records
        held_here = getattr(records, "held_here", None)
        if held_here is not None and held_here(trip_id):
            return
        records_mod.bump_version(records, trip_id)
    except Exception as exc:
        logger.warning("trip version hook failed (%s)", type(exc).__name__)
