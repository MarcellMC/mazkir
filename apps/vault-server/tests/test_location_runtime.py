"""Plan Task 12: the runtime — tracker state, the inbox, the worker and the clock."""

from __future__ import annotations

import datetime as dt
import json

from src.services.fast_lane.places import load_places
from src.services.location.runtime import LocationRuntime
from tests.location_fixtures import Track, t
from tests.location_pipeline_fixtures import make_deps


def points(track, kind="live"):
    return [{"source": "telegram", "kind": kind, "ts": f.ts, "lat": f.lat, "lng": f.lng,
             "accuracy_m": f.accuracy_m, "chat_id": 156175834} for f in track.fixes]


def walk_out():
    return Track(t(13, 9, 0)).stay(10).walk_to(400)


def test_feed_turns_points_into_a_trip_and_serves_the_outbox(tmp_path):
    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(walk_out()):
        rt.feed(p)
    [rec] = deps.records.all()
    assert rec["trip"]["origin"] == "home" and rec["blocks"]["trip"]
    assert json.loads((tmp_path / "loc" / "state.json").read_text())["chat_id"] == 156175834


def test_check_ins_do_not_reach_the_tracker(tmp_path):
    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(walk_out(), kind="check_in"):
        rt.feed(p)
    assert deps.records.all() == [] and rt.tracker.last_fix_ts is None


def test_inbox_survives_a_restart(tmp_path):                         # Review Focus 3
    deps, _ = make_deps(tmp_path)
    crashing = make_deps(tmp_path)[0]
    crashing.run_tool = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("crash"))
    rt = LocationRuntime(tmp_path / "loc", crashing, synchronous=True)
    for p in points(walk_out()):
        rt.feed(p)
    inbox = json.loads((tmp_path / "loc" / "inbox.json").read_text())["events"]
    assert [e["event"]["kind"] for e in inbox] == ["LEFT"]
    LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    assert json.loads((tmp_path / "loc" / "inbox.json").read_text())["events"] == []
    assert deps.records.all()[0]["blocks"]["trip"]


def test_tracker_state_survives_a_restart(tmp_path):
    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(walk_out()):
        rt.feed(p)
    rt2 = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    assert rt2.tracker.trip is not None and rt2.tracker.trip.id == rt.tracker.trip.id


def test_a_stopped_share_sends_no_message(tmp_path):
    """The owner asked not to be told sharing stopped (2026-11-15); the share still ends."""
    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    track = walk_out()
    for p in points(track):
        rt.feed(p)
    later = track.fixes[-1].ts + dt.timedelta(minutes=31)
    assert rt.tick(later) == []
    assert [i["receipt"]["text"] for i in deps.outbox.serve()
            if "sharing stopped" in i["receipt"]["text"].lower()] == []


def test_home_is_found_and_announced(tmp_path):
    deps, _ = make_deps(tmp_path)
    deps.places_path.write_text('{"places": []}')
    from src.services.location_store import append_point
    for day in (10, 11, 12):
        for f in Track(t(day, 1, 0)).stay(240).fixes:
            append_point(tmp_path / "loc", {"source": "telegram", "kind": "live", "ts": f.ts, "lat": f.lat,
                                            "lng": f.lng, "accuracy_m": 8}, "Asia/Jerusalem")
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    rt.tick(t(13, 9, 0))
    assert any(p.id == "home" for p in load_places(deps.places_path))
    assert rt.tracker.home is not None
    assert [i["receipt"]["text"] for i in deps.outbox.serve()] == ["I found home — trips from here will fill your day."]


def test_a_home_that_cannot_be_written_costs_no_events(tmp_path, monkeypatch, caplog):
    """Memory cards step 3: set_home can raise (its card); the tick's events still queue and state saves."""
    import logging

    from src.services.fast_lane import places as places_mod
    from src.services.location_store import append_point

    deps, _ = make_deps(tmp_path)
    deps.places_path.write_text('{"places": []}')
    for day in (10, 11, 12):
        for f in Track(t(day, 1, 0)).stay(240).fixes:
            append_point(tmp_path / "loc", {"source": "telegram", "kind": "live", "ts": f.ts, "lat": f.lat,
                                            "lng": f.lng, "accuracy_m": 8}, "Asia/Jerusalem")
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    track = walk_out()
    for p in points(track):
        rt.feed(p)

    def fails(*a, **k):
        raise RuntimeError("the card store is down")

    monkeypatch.setattr(places_mod, "set_home", fails)
    dispatched = []
    real = rt._dispatch
    monkeypatch.setattr(rt, "_dispatch", lambda seq, ev: (dispatched.append(ev.kind), real(seq, ev)))
    state = tmp_path / "loc" / "state.json"
    before = state.read_text()
    with caplog.at_level(logging.WARNING):
        rt.tick(track.fixes[-1].ts + dt.timedelta(minutes=31))
    assert "SHARE_ENDED" in dispatched
    assert state.read_text() != before                       # the tracker's tick was saved
    assert rt.tracker.home is None and not any(p.id == "home" for p in load_places(deps.places_path))
    [warning] = [r for r in caplog.records if "learning home failed" in r.getMessage()]
    assert "RuntimeError" in warning.getMessage() and "down" not in warning.getMessage()


def test_tap_on_a_stop_option_answers_it(tmp_path):
    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(Track(t(13, 10, 0)).stay(10).walk_to(700).stay(6)):
        rt.feed(p)
    [rec] = deps.records.all()
    rec["stops"]["s1"]["options"] = [{"name": "Sauna", "destination": "Sauna"}]
    deps.records.save(rec)
    out = rt.tap(rec["id"], "s1", "a0")
    assert out["toast"] == "✓ Sauna" and out["approvals"] == []
    assert deps.records.get(rec["id"])["stops"]["s1"]["name"] == "Sauna"
    typed = rt.tap(rec["id"], "s1", "t")
    assert typed["open_question"].endswith("[trip %s · stop s1]" % rec["id"])


def test_tap_ok_on_a_line_returns_its_approval(tmp_path):
    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(Track(t(13, 7, 40)).stay(10).walk_to(250).walk_to(0).stay(5)):
        rt.feed(p)
    [rec] = deps.records.all()
    rt.render_arrival(rec["id"])
    out = rt.tap(rec["id"], "1", "ok")
    ref = deps.records.get(rec["id"])["blocks"]["trip"]
    assert out["approvals"] == [(ref["date"], ref["event_id"], "approved")]
    assert rt.tap(rec["id"], "all", "no")["approvals"] == [(ref["date"], ref["event_id"], "dismissed")]


def test_not_right_on_your_block_restores_it(tmp_path):                   # I-2
    deps, _ = make_deps(tmp_path)
    deps.events.create_event(date="2026-11-13", name="Dog walk", start_time="2026-11-13T07:50:00")
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(Track(t(13, 7, 40)).stay(10).walk_to(250).walk_to(0).stay(5)):
        rt.feed(p)
    [rec] = deps.records.all()
    assert deps.events.get_events("2026-11-13")[0]["end_time"]          # location filled the end
    rt.render_arrival(rec["id"])
    rt.tap(rec["id"], "all", "no")
    [e] = deps.events.get_events("2026-11-13")
    assert e["end_time"] is None and e.get("end_precision") is None
    assert deps.records.get(rec["id"])["merged"]["trip"]["rejected"] is True


def test_ok_on_your_block_asks_the_route_to_sync_it(tmp_path):            # I-1
    deps, _ = make_deps(tmp_path)
    e = deps.events.create_event(date="2026-11-13", name="Dog walk", start_time="2026-11-13T07:50:00")
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(Track(t(13, 7, 40)).stay(10).walk_to(250).walk_to(0).stay(5)):
        rt.feed(p)
    [rec] = deps.records.all()
    rt.render_arrival(rec["id"])
    out = rt.tap(rec["id"], "1", "ok")
    assert out["syncs"] == [("2026-11-13", e["id"])]
    assert deps.events.get_events("2026-11-13")[0]["end_precision"] == "exact"


def test_ok_on_a_split_block_approves_every_fragment(tmp_path):          # I-6c
    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(Track(t(9, 23, 45)).stay(10).walk_to(500).stay(1).walk_to(0).stay(5)):
        rt.feed(p)
    [rec] = deps.records.all()
    assert len(rec["blocks"]["trip"]["fragments"]) == 2
    rt.render_arrival(rec["id"])
    out = rt.tap(rec["id"], "1", "ok")
    assert sorted(a[0] for a in out["approvals"]) == ["2026-11-09", "2026-11-10"]


def _trip_with_second_block(tmp_path, approved):
    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(Track(t(13, 7, 40)).stay(10).walk_to(250).walk_to(0).stay(5)):
        rt.feed(p)
    [rec] = deps.records.all()
    extra = deps.events.create_event(date="2026-11-13", name="Cafe", start_time="2026-11-13T08:00:00",
                                     end_time="2026-11-13T08:10:00")
    deps.events.update_event(date="2026-11-13", event_id=extra["id"], updates={
        "proposed": True, **({"state": "approved"} if approved else {})})
    rec["blocks"]["stop:s1"] = {"date": "2026-11-13", "event_id": extra["id"]}
    rec["arrival_lines"] = ["trip", "stop:s1"]
    deps.records.save(rec)
    return deps, rt, rec, extra


def test_not_right_all_skips_approved_blocks(tmp_path):
    deps, rt, rec, extra = _trip_with_second_block(tmp_path, approved=True)
    ref = deps.records.get(rec["id"])["blocks"]["trip"]
    out = rt.tap(rec["id"], "all", "no")
    assert out["approvals"] == [(ref["date"], ref["event_id"], "dismissed")]
    assert out["toast"] == "Dismissed the rest — kept what you ✓'d."


def test_not_right_all_with_nothing_approved_dismisses_everything(tmp_path):
    deps, rt, rec, extra = _trip_with_second_block(tmp_path, approved=False)
    out = rt.tap(rec["id"], "all", "no")
    assert len(out["approvals"]) == 2 and extra["id"] in [a[1] for a in out["approvals"]]
    assert out["toast"] == "Dismissed"


def test_runtime_has_a_handle_table_under_its_root(tmp_path):
    from src.services.location.handles import Handles
    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    assert isinstance(rt.handles, Handles)
    rt.handles.anchor(1, "photo:a.jpg", 32.0, 34.0)
    assert (tmp_path / "loc" / "handles.json").exists()


def test_a_block_you_log_after_the_trip_finds_its_stop(tmp_path):              # 6 Dec Sauna, logged later
    from src.services.location.edits import trip_of
    from src.services.location.records import version_of
    from tests.location_fixtures import ZONE

    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for p in points(Track(t(13, 10, 0)).stay(10).walk_to(700).stay(6).walk_to(0).stay(5)):
        rt.feed(p)
    [rec] = deps.records.all()
    assert rec["closed"] and rec["stops"]["s1"]["name"] is None
    s1, version = trip_of(rec).stops[0], version_of(rec)
    local = lambda ts: ts.astimezone(ZONE).strftime("%Y-%m-%dT%H:%M:%S")
    start, end = s1.start + dt.timedelta(minutes=1), s1.start + dt.timedelta(minutes=5)
    deps.events.create_event(date="2026-11-13", name="Coffee", start_time=local(start), end_time=local(end))
    assert rt.your_block_written(start, end) == [rec["id"]]
    rec = deps.records.get(rec["id"])
    assert rec["stops"]["s1"]["name"] == "Coffee" and "stop:s1" in rec["merged"]
    assert version_of(rec) > version
    assert rt.your_block_written(start, end) == []                # nothing new: no rewrite, no bump
    assert rt.your_block_written(t(14, 10, 0), t(14, 11, 0)) == []  # no trip then


def test_a_block_looks_only_at_its_days_trips_and_the_night_before(tmp_path, monkeypatch):
    from src.services.location.model import Leg, Trip
    from src.services.location.records import new_record

    deps, _ = make_deps(tmp_path)
    rt = LocationRuntime(tmp_path / "loc", deps, synchronous=True)
    for tid, left, back in (("aaaaaaaa", t(11, 10, 0), t(11, 11, 0)),       # two days before: never opened
                            ("bbbbbbbb", t(12, 23, 0), t(13, 1, 0)),        # the night before, into the 13th
                            ("cccccccc", t(13, 0, 30), t(13, 0, 50))):      # the 13th
        rec = new_record(Trip(tid, "home", left, "location", legs=[Leg(left, back)], back_at=back))
        rec["closed"] = True
        deps.records.save(rec)
    opened = []
    real_get = deps.records.get
    monkeypatch.setattr(deps.records, "get", lambda tid: opened.append(tid) or real_get(tid))
    monkeypatch.setattr(deps.records, "all", lambda: (_ for _ in ()).throw(AssertionError("read every trip")))
    rt.your_block_written(t(13, 0, 20), t(13, 0, 40))
    assert sorted(opened) == ["bbbbbbbb", "cccccccc"]
