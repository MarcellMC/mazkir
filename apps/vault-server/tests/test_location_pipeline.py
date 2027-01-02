"""Plan Task 12: each tracker event, end to end through the real parts."""

from __future__ import annotations

import json
import re

from src.services.fast_lane.places import load_places, nearest
from src.services.location.pipeline import apply_answer, handle_event
from src.services.location.tracker import Tracker
from tests.location_fixtures import HOME, Track, at, feed_all, t
from tests.location_pipeline_fixtures import FakeModel, guess, make_deps, seed_dog_walk_labels


def events_for(track, places=()):
    tr = Tracker(HOME, list(places), new_id=lambda: "1a2b3c4d")
    return feed_all(tr, track.fixes)


def run(deps, clock, events):
    for ev in events:
        clock["now"] = ev.ts
        handle_event(ev, deps)
    return deps.records.get("1a2b3c4d")


def _say(deps, text, hour=7, minute=45):
    day = deps.conversations_dir / "2026-11-13"
    day.mkdir(parents=True, exist_ok=True)
    (day / "156175834.md").write_text(f"---\ntype: conversation\n---\n\n### {hour:02d}:{minute:02d} [user]\n{text}\n")


def loop_without_stops():
    return Track(t(13, 7, 40)).stay(10).walk_to(250).walk_to(0).stay(5)


def loop_with_a_stop():
    return Track(t(13, 10, 0)).stay(10).walk_to(700).stay(6).walk_to(0).stay(5)


def test_routine_loop_is_named_from_the_guess_and_waits_for_you(tmp_path):
    # 2026-12-02: "don't approve automatically", not "don't name".
    model = FakeModel({"trip": [guess("x", history_id="h1")]})
    deps, clock = make_deps(tmp_path, model)
    seed_dog_walk_labels(deps.labels_dir)
    rec = run(deps, clock, events_for(loop_without_stops()))
    assert rec["purpose"]["name"] == "Dog walk" and rec["purpose"]["source"] == "guess"
    assert rec["closed"] is True and not rec.get("confirmed")
    assert rec["trip_question"]["options"] == []          # nothing else to offer
    block = deps.events.get_events("2026-11-13")[0]
    assert block["name"] == "Dog walk" and block["proposed"] is True
    assert [i["kind"] for i in deps.outbox.serve()] == ["arrival"]


def test_the_other_guesses_stay_as_buttons(tmp_path):
    model = FakeModel({"trip": [guess("Dog walk", cites=["c1"]), guess("Errand", "plausible", cites=["c1"])]})
    deps, clock = make_deps(tmp_path, model)
    _say(deps, "going out")
    rec = run(deps, clock, events_for(loop_without_stops()))
    assert rec["purpose"]["name"] == "Dog walk"
    assert [o["name"] for o in rec["trip_question"]["options"]] == ["Errand"]


def test_no_guess_still_asks(tmp_path):
    deps, clock = make_deps(tmp_path, FakeModel({"trip": []}))
    rec = run(deps, clock, events_for(loop_without_stops()))
    assert rec["purpose"] is None and rec["trip_question"] is not None


def test_unknown_stop_asks_once(tmp_path):
    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_with_a_stop())
    stopped = [e for e in evs if e.kind == "STOPPED"]
    run(deps, clock, evs[:2])
    run(deps, clock, stopped)                     # a redelivered event
    served = deps.outbox.serve()
    assert [i["kind"] for i in served] == ["question"]
    assert (served[0]["trip_id"], served[0]["stop"]) == ("1a2b3c4d", "s1")    # the bot draws that stop
    rec = deps.records.get("1a2b3c4d")
    assert rec["stops"]["s1"]["status"] == "asked" and rec["stops"]["s1"]["asked_at"]


def test_a_stop_gets_no_history_purpose_without_a_destination(tmp_path):
    model = FakeModel({"stop": [guess("x", history_id="h1")]})
    deps, clock = make_deps(tmp_path, model)
    seed_dog_walk_labels(deps.labels_dir)
    rec = run(deps, clock, events_for(loop_with_a_stop())[:2])
    assert rec["stops"]["s1"]["status"] == "asked"


def test_stop_already_left_is_not_asked(tmp_path):
    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_with_a_stop())
    for ev in evs:
        # handled long after it happened (an inbox replay): too late to ask
        clock["now"] = ev.ts + (t(13, 12, 0) - t(13, 10, 0)) if ev.kind == "STOPPED" else ev.ts
        handle_event(ev, deps)
    rec = deps.records.get("1a2b3c4d")
    # Never asked live, but not dropped either: the same question waits at home (spec §5).
    assert rec["stops"]["s1"]["status"] == "later"
    assert rec["stops"]["s1"]["asked_at"] is None
    served = deps.outbox.serve()
    assert [i["kind"] for i in served] == ["arrival"]
    asks = [line for line in served[0]["receipt"]["lines"] if line["glyph"] == "○"
            and any(":s1:" in json.dumps(b) for b in line["buttons"])]
    assert len(asks) == 1


def test_no_daily_cap(tmp_path):
    deps, clock = make_deps(tmp_path)
    asked = 0
    for i in range(10):
        tr = Tracker(HOME, [], new_id=lambda i=i: f"{i:08x}")
        for ev in feed_all(tr, Track(t(13, 7 + i, 0)).stay(10).walk_to(700).stay(6).walk_to(0).stay(5).fixes):
            clock["now"] = ev.ts
            handle_event(ev, deps)
            if ev.kind == "STOPPED":              # the question is live until the stop is left
                asked += [x["kind"] for x in deps.outbox.serve()].count("question")
    assert asked == 10
    assert sum(1 for r in deps.records.all() if r["stops"]["s1"]["asked_at"]) == 10


def test_unanswered_stop_becomes_later_on_leaving(tmp_path):
    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_with_a_stop())
    left = next(i for i, e in enumerate(evs) if e.kind == "LEFT_STOP")
    run(deps, clock, evs[:left])
    assert deps.records.get("1a2b3c4d")["stops"]["s1"]["status"] == "asked"
    run(deps, clock, evs[left:])
    rec = deps.records.get("1a2b3c4d")
    assert rec["stops"]["s1"]["status"] == "later"
    arrival = next(i for i in deps.outbox.serve() if i["kind"] == "arrival")
    assert any(line["glyph"] == "○" for line in arrival["receipt"]["lines"])


def test_open_stop_at_back_home_becomes_later(tmp_path):
    deps, clock = make_deps(tmp_path)
    evs = [e for e in events_for(loop_with_a_stop()) if e.kind != "LEFT_STOP"]
    rec = run(deps, clock, evs)
    assert rec["stops"]["s1"]["status"] == "later"


def test_trip_named_by_mid_trip_answer_is_not_asked_again(tmp_path):
    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_without_stops())
    run(deps, clock, evs[:1])
    apply_answer("1a2b3c4d", None, "Dog walk", None, deps)
    rec = run(deps, clock, evs[1:])
    assert rec["purpose"]["name"] == "Dog walk" and not rec["trip_question"]


def test_model_failure_means_ask(tmp_path):
    deps, clock = make_deps(tmp_path, FakeModel(error=TimeoutError("slow")))
    rec = run(deps, clock, events_for(loop_with_a_stop())[:2])
    assert rec["stops"]["s1"]["status"] == "asked"


def test_pause_answer_makes_a_pause_spot_and_no_block(tmp_path):
    deps, clock = make_deps(tmp_path)
    run(deps, clock, events_for(loop_with_a_stop()))
    apply_answer("1a2b3c4d", "s1", None, None, deps, pause=True)
    rec = deps.records.get("1a2b3c4d")
    assert rec["stops"]["s1"]["status"] == "unnamed"
    centre = rec["trip"]["stops"][0]
    assert nearest(centre["lat"], centre["lng"], load_places(deps.places_path)).kind == "pause"
    assert all(p != "stop:s1" for p in rec["blocks"])


def test_a_stop_answer_names_it_and_learns_the_place(tmp_path):
    deps, clock = make_deps(tmp_path)
    run(deps, clock, events_for(loop_with_a_stop()))
    apply_answer("1a2b3c4d", "s1", "Sauna", "Sauna on Main Street", deps)
    rec = deps.records.get("1a2b3c4d")
    # What you did there names the stop; where is its detail (trip activities, 2026-12-19).
    assert (rec.get("purpose") or {}).get("source") != "stop_answer"
    assert rec["stops"]["s1"]["status"] == "named" and rec["stops"]["s1"]["name"] == "Sauna"
    assert rec["stops"]["s1"]["place"] == "Sauna on Main Street"
    assert "stop:s1" in rec["blocks"]
    assert any(p.name == "Sauna on Main Street" and p.lat for p in load_places(deps.places_path))


def test_a_stop_answer_without_a_place_names_only_the_stop(tmp_path):
    deps, clock = make_deps(tmp_path)
    run(deps, clock, events_for(loop_with_a_stop()))
    apply_answer("1a2b3c4d", "s1", "Band practice", None, deps)
    rec = deps.records.get("1a2b3c4d")
    # Naming a stop does not confirm why the trip happened (final review I-10).
    assert rec["stops"]["s1"]["name"] == "Band practice" and rec["confirmed"] is False
    assert (rec["purpose"] or {}).get("source") != "stop_answer"


def test_a_stop_answer_never_overrides_your_trip_answer(tmp_path):
    deps, clock = make_deps(tmp_path)
    run(deps, clock, events_for(loop_with_a_stop()))
    apply_answer("1a2b3c4d", None, "Errands", None, deps)
    apply_answer("1a2b3c4d", "s1", "Coffee", "Café Lumen", deps)
    rec = deps.records.get("1a2b3c4d")
    assert rec["purpose"]["name"] == "Errands" and rec["stops"]["s1"]["name"] == "Coffee"


def test_a_trip_answer_sets_the_purpose(tmp_path):
    deps, clock = make_deps(tmp_path)
    run(deps, clock, events_for(loop_without_stops()))
    rec = deps.records.get("1a2b3c4d")
    assert rec["trip_question"] and rec["purpose"] is None
    apply_answer("1a2b3c4d", None, "Run", None, deps)
    rec = deps.records.get("1a2b3c4d")
    assert rec["purpose"]["name"] == "Run" and rec["purpose"]["source"] == "answer"
    assert deps.events.get_events("2026-11-13")[0]["name"] == "Run"


def test_your_block_names_the_trip(tmp_path):
    deps, clock = make_deps(tmp_path)
    deps.events.create_event(date="2026-11-13", name="Dog walk", start_time="2026-11-13T07:50:00")
    rec = run(deps, clock, events_for(loop_without_stops()))
    assert rec["purpose"] == {"name": "Dog walk", "destination": None, "source": "user_block"}
    assert rec["trip_question"] is None


def test_decision_log_has_no_coordinates(tmp_path):
    logs: list[dict] = []
    deps, clock = make_deps(tmp_path, logs=logs)
    run(deps, clock, events_for(loop_with_a_stop()))
    assert logs and {l["event"] for l in logs} >= {"LEFT", "STOPPED", "BACK_HOME"}
    text = json.dumps(logs)
    assert not re.search(r"\b3[24]\.\d{3}", text)
    lat, lng = at(700)
    assert f"{lat:.4f}" not in text


# --- final review fixes --------------------------------------------------------

def test_an_answer_during_a_slow_guess_is_kept(tmp_path):                 # I-3
    import threading
    import time

    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_with_a_stop())
    run(deps, clock, evs[:2])                      # LEFT, STOPPED (asked)
    left_stop = next(e for e in evs if e.kind == "LEFT_STOP")
    release = threading.Event()

    class Slow:
        def create_fast_parse(self, **kw):
            release.wait(2)
            return FakeModel().create_fast_parse(**kw)

    deps.claude = Slow()
    worker = threading.Thread(target=handle_event, args=(left_stop, deps))
    worker.start()
    time.sleep(0.05)                               # the worker holds the trip, mid-guess
    answer = threading.Thread(target=apply_answer, args=("1a2b3c4d", "s1", "Café", None, deps))
    answer.start()
    time.sleep(0.05)
    release.set()
    worker.join(3)
    answer.join(3)
    rec = deps.records.get("1a2b3c4d")
    assert rec["stops"]["s1"]["status"] == "named" and rec["stops"]["s1"]["name"] == "Café"
    assert [e["name"] for e in deps.events.get_events("2026-11-13")].count("Café") == 1


def test_a_question_already_queued_is_not_queued_again(tmp_path):        # I-4, Review Focus 3
    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_with_a_stop())
    run(deps, clock, evs[:1])
    real_save = deps.records.save
    stopped = evs[1]
    deps.records.save = lambda rec: (_ for _ in ()).throw(RuntimeError("crash"))
    try:
        handle_event(stopped, deps)                # the question is queued, then the process dies
    except RuntimeError:
        pass
    deps.records.save = real_save
    handle_event(stopped, deps)                    # the inbox replays it
    assert [i["kind"] for i in deps.outbox.serve()] == ["question"]


def test_blocks_written_before_a_crash_are_adopted_not_duplicated(tmp_path):   # I-4
    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_without_stops())
    run(deps, clock, evs[:1])
    rec = deps.records.get("1a2b3c4d")
    rec["blocks"] = {}                             # the record never learned of its block
    deps.records.save(rec)
    run(deps, clock, evs[1:])
    assert len(deps.events.get_events("2026-11-13")) == 1


def test_an_older_event_never_rewinds_the_record(tmp_path):              # I-4 (stale inbox replay)
    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_with_a_stop())
    run(deps, clock, evs)
    before = deps.records.get("1a2b3c4d")
    handle_event(evs[1], deps)                     # STOPPED again, long after BACK_HOME
    after = deps.records.get("1a2b3c4d")
    assert after["trip"] == before["trip"] and after["closed"] is True


def test_a_pause_spot_learned_today_is_not_asked_about_again(tmp_path):  # I-5
    from src.services.fast_lane.places import add_pause_spot
    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_with_a_stop())          # the tracker knew no places
    stop = evs[1].trip.stops[0]
    add_pause_spot(deps.places_path, stop.lat, stop.lng, 10)
    model = deps.claude
    rec = run(deps, clock, evs[:2])
    assert rec["stops"]["s1"]["status"] == "unnamed" and model.calls == []
    assert deps.outbox.serve() == []


def test_leaving_a_stop_withdraws_its_unsent_question(tmp_path):         # I-8
    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_with_a_stop())
    run(deps, clock, evs[:3])                     # LEFT, STOPPED (asked), LEFT_STOP — no point carried it
    assert [i["kind"] for i in deps.outbox.serve()] == []


def test_a_stop_answer_does_not_confirm_a_guessed_purpose(tmp_path):     # I-10
    deps, clock = make_deps(tmp_path)
    run(deps, clock, events_for(loop_with_a_stop()))
    rec = deps.records.get("1a2b3c4d")
    rec["purpose"] = {"name": "Run", "destination": None, "source": "guess"}
    deps.records.save(rec)
    apply_answer("1a2b3c4d", "s1", None, None, deps, pause=True)
    assert deps.records.get("1a2b3c4d")["confirmed"] is False
    apply_answer("1a2b3c4d", None, "Dog walk", None, deps)
    assert deps.records.get("1a2b3c4d")["confirmed"] is True


def test_the_span_never_carries_an_error_message(tmp_path, monkeypatch):   # promoted minor
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from src.services.location import pipeline as pipeline_mod

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(pipeline_mod, "get_tracer", lambda: provider.get_tracer("t"))
    deps, clock = make_deps(tmp_path)
    deps.run_tool = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bad point 32.0853, 34.7818"))
    import pytest
    with pytest.raises(RuntimeError):
        handle_event(events_for(loop_with_a_stop())[0], deps)
    text = repr([(s.status.description, [e.attributes for e in s.events]) for s in exporter.get_finished_spans()])
    assert "32.08" not in text and "RuntimeError" in text


def test_your_block_at_a_stop_names_it_and_it_is_not_asked_again(tmp_path):   # 6 Dec Sauna
    import datetime as dt
    from src.services.location.edits import trip_of
    from tests.location_fixtures import ZONE

    deps, clock = make_deps(tmp_path)
    evs = events_for(loop_with_a_stop())
    rec = run(deps, clock, evs[:2])                       # LEFT, STOPPED: the stop is asked about
    s = trip_of(rec).stops[0]
    local = lambda ts: ts.astimezone(ZONE).strftime("%Y-%m-%dT%H:%M:%S")
    deps.events.create_event(date="2026-11-13", name="Coffee", start_time=local(s.start + dt.timedelta(minutes=1)),
                             end_time=local(s.start + dt.timedelta(minutes=5)))
    rec = run(deps, clock, evs[2:])                       # left the stop, then home
    info = rec["stops"]["s1"]
    assert (info["name"], info["status"]) == ("Coffee", "named") and "stop:s1" in rec["merged"]
    assert "stop:s1" not in rec["blocks"]


def test_guess_context_includes_place_card_lines(tmp_path):
    import dataclasses
    from src.services.cards.index import CardIndex
    from src.services.location.model import Stop, Trip
    from src.services.location.pipeline import _guess
    from src.services.vault_service import VaultService
    from tests.location_fixtures import TZ

    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# agents")
    v = VaultService(root, TZ)
    base = {"type": "card", "status": "active"}
    v.write_file("20-cards/places/Sports club.md", {**base, "category": "place", "name": "Sports club",
                                                    "place_id": "sports-club"}, "# Sports club\n")
    v.write_file("20-cards/activities/Sauna.md", {**base, "category": "activity", "name": "Sauna",
                                                  "place": "[[Sports club]]"}, "")
    model = FakeModel({"stop": []})
    deps, _ = make_deps(tmp_path, model)
    deps = dataclasses.replace(deps, cards=CardIndex(root))
    s1 = Stop("s1", t(13, 10, 0), t(13, 10, 20), 32.0, 34.0, 5.0, 900.0, place_id="home")
    s2 = Stop("s2", t(13, 10, 40), None, 32.0, 34.0, 5.0, 900.0, place_id="sports-club")
    trip = Trip("tid", "home", t(13, 9, 50), "location", stops=[s1, s2])
    _guess("stop", trip, s2, deps, [])
    content = model.calls[0]["content"]
    assert "[card] Sports club; usually here: Sauna" in content
    assert content.count("[card]") == 1                       # home left out, no duplicate
