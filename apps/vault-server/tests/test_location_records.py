"""Trip records: one JSON file per trip (plan Task 4)."""

import datetime as dt

from src.services.location.model import Leg, Trip
from src.services.location.records import TripRecords, new_record
from tests.location_fixtures import TZ, t


def trip(tid="1a2b3c4d", left=None):
    left = left or t(12, 22, 0)
    return Trip(tid, "home", left, "location", legs=[Leg(left, None)])


def test_save_get_and_open_ids(tmp_path):
    recs = TripRecords(tmp_path)
    rec = new_record(trip())
    recs.save(rec)
    assert recs.get("1a2b3c4d")["trip"]["origin"] == "home"
    assert recs.open_ids() == ["1a2b3c4d"]
    rec["closed"] = True
    recs.save(rec)
    assert recs.open_ids() == []
    assert recs.get("ffffffff") is None


def test_a_bad_id_never_builds_a_path(tmp_path):
    assert TripRecords(tmp_path).get("../../etc") is None


def test_on_day_is_by_left_at(tmp_path):
    recs = TripRecords(tmp_path)
    recs.save(new_record(trip("aaaaaaaa", t(12, 9, 0))))
    recs.save(new_record(trip("bbbbbbbb", t(13, 9, 0))))
    assert [r["id"] for r in recs.on_day(dt.date(2026, 11, 13), TZ)] == ["bbbbbbbb"]


def test_safe_error_never_carries_the_message():
    from src.services.location.model import safe_error
    try:
        raise ValueError("bad point 32.0853, 34.7818")
    except ValueError as exc:
        text = safe_error(exc)
    assert text.startswith("ValueError at ") and "32.08" not in text


def test_left_on_lists_only_the_trips_that_left_on_those_dates(tmp_path):
    recs = TripRecords(tmp_path)
    for tid, day in (("aaaaaaaa", 11), ("bbbbbbbb", 12), ("cccccccc", 13)):
        recs.save(new_record(trip(tid, t(day, 22, 0))))
    assert recs.left_on({dt.date(2026, 11, 12), dt.date(2026, 11, 13)}, TZ) == ["bbbbbbbb", "cccccccc"]
    assert recs.left_on({dt.date(2026, 11, 20)}, TZ) == []


def test_left_on_reads_only_files_that_changed(tmp_path, monkeypatch):
    from pathlib import Path

    recs = TripRecords(tmp_path)
    for tid, day in (("aaaaaaaa", 11), ("bbbbbbbb", 12)):
        recs.save(new_record(trip(tid, t(day, 9, 0))))
    recs.left_on({dt.date(2026, 11, 12)}, TZ)
    read, real = [], Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: read.append(self.name) or real(self, *a, **k))
    assert recs.left_on({dt.date(2026, 11, 12)}, TZ) == ["bbbbbbbb"]
    assert read == []                                         # nothing changed: nothing read
    moved = recs.get("aaaaaaaa")
    moved["trip"]["left_at"] = t(12, 8, 0).isoformat()        # an edit moves the trip to the 12th
    recs.save(moved)
    read.clear()
    assert recs.left_on({dt.date(2026, 11, 12)}, TZ) == ["aaaaaaaa", "bbbbbbbb"]
    assert read == ["aaaaaaaa.json"]
    recs.delete("aaaaaaaa")
    assert recs.left_on({dt.date(2026, 11, 12)}, TZ) == ["bbbbbbbb"]
