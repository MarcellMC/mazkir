"""The your-block post-hook: a block of yours re-plans the trips it overlaps (trip activities spec §3)."""

from __future__ import annotations

import datetime as dt

import pytest

from src.services.events_service import EventsService
from src.services.hooks.your_block import your_block_hook
from src.services.location import runtime as runtime_mod


class FakeRuntime:
    def __init__(self):
        self.calls = []

    def your_block_written(self, start, end):
        self.calls.append((start, end))
        return []


@pytest.fixture
def rt(monkeypatch):
    fake = FakeRuntime()
    monkeypatch.setattr(runtime_mod, "_runtime", fake, raising=False)
    monkeypatch.setattr(runtime_mod, "get_runtime", lambda: fake)
    return fake


def _write(events, **fields):
    e = events.create_event(date="2026-12-06", name="Sauna", start_time="2026-12-06T21:53:00",
                            end_time="2026-12-06T22:23:00")
    if fields:
        events.update_event(date="2026-12-06", event_id=e["id"], updates=fields)
    return {"ok": True, "data": {"event_id": e["id"], "date": "2026-12-06"}}


def test_your_block_re_plans_the_trips_it_overlaps(tmp_path, rt):
    events = EventsService(events_path=tmp_path / "events")
    your_block_hook({"date": "2026-12-06"}, _write(events), {"events": events})
    [(start, end)] = rt.calls
    assert start.tzinfo is not None and (end - start) == dt.timedelta(minutes=30)


@pytest.mark.parametrize("params", [{"_fast": {"inferred": True}}, {"_fast": {"fields": {"trip": {"id": "x"}}}}])
def test_the_trip_writers_own_writes_are_skipped(tmp_path, rt, params):
    events = EventsService(events_path=tmp_path / "events")
    your_block_hook(params, _write(events), {"events": events})
    assert rt.calls == []


@pytest.mark.parametrize("fields", [{"proposed": True}, {"source": "location"}, {"end_time": None}])
def test_only_your_finished_blocks_count(tmp_path, rt, fields):
    events = EventsService(events_path=tmp_path / "events")
    your_block_hook({}, _write(events, **fields), {"events": events})
    assert rt.calls == []


def test_a_failed_write_or_a_crash_does_nothing(tmp_path, rt):
    events = EventsService(events_path=tmp_path / "events")
    your_block_hook({}, {"ok": False}, {"events": events})
    rt.your_block_written = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
    your_block_hook({}, _write(events), {"events": events})          # never raises
