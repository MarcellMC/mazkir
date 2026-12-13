"""Where the user is now, for the agent: home unless a trip is in progress (2026-12-13).

On 12 Dec the agent told the owner it could not see his location while his live share
was feeding an open trip: nothing in its prompt said so, and it never called get_trip.
"""

from __future__ import annotations

import datetime as dt
import json
import re

from src.services.location.handles import Handles
from src.services.location.now import context_line, where_now
from src.services.location.runtime import LocationRuntime
from src.services.location.view import get_trip
from tests.location_fixtures import Track, t
from tests.location_pipeline_fixtures import make_deps

CHAT = 156175834


def points(track):
    return [{"source": "telegram", "kind": "live", "ts": f.ts, "lat": f.lat, "lng": f.lng,
             "accuracy_m": f.accuracy_m, "chat_id": CHAT} for f in track.fixes]


def runtime(tmp_path, track=None):
    deps, clock = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(track) if track else []:
        rt.feed(p)
    if track:
        clock["now"] = track.fixes[-1].ts + dt.timedelta(seconds=30)
    return rt, clock


def handles(tmp_path):
    return Handles(tmp_path / "handles.json")


def assert_clean(result) -> None:
    text = json.dumps(result, ensure_ascii=False)
    assert not re.search(r"\d+\.\d{4,}", text), text
    assert '"lat"' not in text and '"lng"' not in text


def round_trip():
    return Track(t(13, 9, 0)).stay(10).walk_to(400).stay(10).walk_to(0).stay(10)


def test_no_trip_in_progress_is_home(tmp_path):
    rt, _ = runtime(tmp_path, round_trip())
    [rec] = rt.deps.records.all()
    assert rec["trip"]["back_at"]
    now = where_now(rt, CHAT)
    assert now["where"] == "home"
    assert now["since"].startswith("2026-11-13T09:")
    assert now["trip_id"] is None
    assert_clean(now)


def test_home_with_no_trips_at_all(tmp_path):
    rt, _ = runtime(tmp_path)
    now = where_now(rt, CHAT)
    assert now == {"where": "home", "since": None, "trip_id": None, "last_point": None}
    assert context_line(rt, CHAT) == "Location (live share): the user is at home."


def test_home_line_says_since_when(tmp_path):
    rt, _ = runtime(tmp_path, round_trip())
    line = context_line(rt, CHAT)
    assert line.startswith("Location (live share): the user is at home since 09:")
    assert "not on a trip" in line


def test_at_a_stop_on_a_trip(tmp_path):
    rt, _ = runtime(tmp_path, Track(t(13, 9, 0)).stay(10).walk_to(400).stay(12))
    trip = rt.tracker.trip
    now = where_now(rt, CHAT)
    assert now["where"] == "trip" and now["trip_id"] == trip.id
    assert now["left"].startswith("2026-11-13T09:1")
    assert now["at_stop"]["id"] == "s1" and now["at_stop"]["since"].startswith("2026-11-13T09:")
    assert "moving" not in now
    assert_clean(now)
    line = context_line(rt, CHAT)
    assert f"out on trip {trip.id}" in line and "left home 09:1" in line
    assert "at stop s1 since 09:" in line and "get_trip" in line


def test_moving_on_a_trip(tmp_path):
    rt, _ = runtime(tmp_path, Track(t(13, 9, 0)).stay(10).walk_to(600))
    now = where_now(rt, CHAT)
    assert now["where"] == "trip" and "at_stop" not in now
    assert now["moving"]["since"].startswith("2026-11-13T09:1")
    assert now["moving"]["near"]                       # words, never a position
    assert_clean(now)
    assert "moving since 09:1" in context_line(rt, CHAT)


def test_a_stale_share_on_a_trip_says_when_it_was_last_seen(tmp_path):
    rt, clock = runtime(tmp_path, Track(t(13, 9, 0)).stay(10).walk_to(400).stay(12))
    clock["now"] = clock["now"] + dt.timedelta(minutes=40)
    line = context_line(rt, CHAT)
    assert "live location last seen 09:" in line


def test_get_trip_carries_now(tmp_path):
    rt, _ = runtime(tmp_path, Track(t(13, 9, 0)).stay(10).walk_to(400).stay(12))
    out = get_trip(rt.deps, handles(tmp_path), CHAT, now=where_now(rt, CHAT))
    assert out["now"]["where"] == "trip"
    assert_clean(out)
