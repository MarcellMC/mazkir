"""What a stop was, from what you did there before (trip activities spec, "Built from the prototype")."""

from __future__ import annotations

import datetime as dt
import json
import re
from types import SimpleNamespace

from src.services.location import activities as act
from src.services.location.model import Leg, Stop, Trip
from src.services.location.records import new_record
from tests.location_fixtures import at, t
from tests.location_pipeline_fixtures import make_deps


def mp(name, kind="cafe", d=10.0):
    return SimpleNamespace(name=name, kind=kind, distance_m=d, group="place", lat=0.0, lng=0.0)


def trip_rec(deps, tid, day, north=300, mins=40, legs=(), purpose=None, back=True):
    left = t(day, 10, 0)
    lat, lng = at(north, 0)
    s = Stop("s1", left + dt.timedelta(minutes=10), left + dt.timedelta(minutes=10 + mins), lat, lng, 5.0, north)
    trip = Trip(tid, "home", left, "location", [s], list(legs), left + dt.timedelta(hours=2) if back else None, "location")
    rec = new_record(trip)
    if purpose:
        rec["purpose"] = purpose
    deps.records.save(rec)
    return rec, s


def your_block(deps, name, start, end, **extra):
    day = start.date().isoformat()
    ev = {"id": f"evt_{name}_{start:%d%H%M}", "name": name, "start_time": start.isoformat(),
          "end_time": end.isoformat(), "source": "manual", **extra}
    deps.events.save_events(day, deps.events.get_events(day) + [ev])


# --- sentence -------------------------------------------------------------------------------------

def test_sentence():
    assert act.sentence(["Coffee"]) == "Coffee"
    assert act.sentence(["Coffee", "Sauna"]) == "Coffee and Sauna"
    assert act.sentence(["Meetings", "lunch", "dinner"]) == "Meetings, lunch and dinner"
    assert act.sentence(["A", "B", "C", "D", "E"]) == "A, B, C and 2 more"


def test_sentence_drops_repeats_and_pauses():
    assert act.sentence(["Coffee", "coffee", "Just a pause", "Sauna"]) == "Coffee and Sauna"
    assert act.sentence([]) is None
    assert act.sentence(["Just a pause"]) is None


# --- the trip's own activity ----------------------------------------------------------------------

def test_trip_activity():
    assert act.trip_activity({"name": "Dog walk", "source": "user_block"}) == "Dog walk"
    assert act.trip_activity({"name": "Errands", "source": "stop_answer"}) == "Errands"
    assert act.trip_activity({"name": "Dog walk", "source": "guess"}) == "Dog walk"
    assert act.trip_activity({"name": "Groceries", "source": "guess"}) is None
    assert act.trip_activity({}) is None
    assert act.trip_activity(None) is None


def test_mode_word():
    rec = new_record(Trip("x", "home", t(13, 10, 0), "location", [], [
        Leg(t(13, 10, 0), t(13, 10, 5), 300, "walk"), Leg(t(13, 10, 9), t(13, 10, 30), 4000, "ride"),
        Leg(t(13, 11, 0), t(13, 11, 5), 300, "walk")], t(13, 12, 0), "location"))
    assert act.mode_word(rec) == "Walk and bicycle"
    assert act.mode_word(new_record(Trip("y", "home", t(13, 10, 0), "location"))) is None


# --- the place ------------------------------------------------------------------------------------

def test_place_you_named_is_at(tmp_path):
    deps, _ = make_deps(tmp_path)
    rec, s = trip_rec(deps, "aa000001", 13)
    rec["stops"]["s1"] = {"place": "Sports club"}
    assert act.place_label(deps, rec, s) == ("Sports club", "at")


def test_place_of_yours_by_id_is_at(tmp_path):
    deps, _ = make_deps(tmp_path)
    rec, s = trip_rec(deps, "aa000002", 13)
    data = json.loads(deps.places_path.read_text())
    data["places"].append({"id": "lumen", "name": "Lumen"})
    deps.places_path.write_text(json.dumps(data))
    s.place_id = "lumen"
    assert act.place_label(deps, rec, s) == ("Lumen", "at")


def test_map_place_near_or_at(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    rec, s = trip_rec(deps, "aa000003", 13)
    monkeypatch.setattr(act, "_near", lambda d, stop: [mp("Corner Café", d=30)])
    assert act.place_label(deps, rec, s) == ("Corner Café", "by")
    monkeypatch.setattr(act, "_near", lambda d, stop: [mp("Corner Café", d=10)])
    assert act.place_label(deps, rec, s) == ("Corner Café", "at")
    monkeypatch.setattr(act, "_near", lambda d, stop: [])
    assert act.place_label(deps, rec, s) == (None, "at")


def test_a_pause_spot_is_no_place(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    rec, s = trip_rec(deps, "aa000004", 13)
    rec["stops"]["s1"] = {"place": "Just a pause"}
    monkeypatch.setattr(act, "_near", lambda d, stop: [])
    assert act.place_label(deps, rec, s) == (None, "at")


# --- what you did here before ---------------------------------------------------------------------

def test_your_block_over_a_past_stop_here_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, stop: [])
    deps, clock = make_deps(tmp_path)
    _, old = trip_rec(deps, "bb000001", 6, north=300)
    your_block(deps, "Sauna", old.start + dt.timedelta(minutes=5), old.start + dt.timedelta(minutes=35))
    _, far = trip_rec(deps, "bb000002", 7, north=600)
    your_block(deps, "Gym", far.start, far.end)
    clock["now"] = t(13, 9, 0)
    rec, s = trip_rec(deps, "bb000003", 13, north=340)
    assert act.history_here(deps, rec, s) == ["Sauna"]


def test_proposed_dismissed_and_trip_blocks_do_not_count(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, stop: [])
    deps, _ = make_deps(tmp_path)
    _, old = trip_rec(deps, "bb000011", 6)
    your_block(deps, "Guess", old.start, old.end, proposed=True)
    your_block(deps, "Gone", old.start, old.end, state="dismissed")
    your_block(deps, "Trip part", old.start, old.end, trip={"id": "bb000011", "part": "stop:s1"})
    rec, s = trip_rec(deps, "bb000012", 13)
    assert act.history_here(deps, rec, s) == []


def test_past_answers_name_an_activity(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, stop: [])
    deps, _ = make_deps(tmp_path)
    old, _ = trip_rec(deps, "bb000021", 6)
    old["stops"]["s1"] = {"name": "Coffee at Lumen", "place": "Lumen", "answered": True}
    deps.records.save(old)
    other, _ = trip_rec(deps, "bb000022", 7)
    other["stops"]["s1"] = {"name": "Lumen", "place": "Lumen", "answered": True}     # only the place
    deps.records.save(other)
    rec, s = trip_rec(deps, "bb000023", 13)
    assert act.history_here(deps, rec, s) == ["Coffee"]


def test_ranked_by_count_then_recency(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, stop: [])
    deps, _ = make_deps(tmp_path)
    for i, (day, name) in enumerate([(3, "Gym"), (4, "Sauna"), (5, "Gym"), (8, "Pool")]):
        _, s = trip_rec(deps, f"cc00000{i}", day)
        your_block(deps, name, s.start, s.end)
    rec, s = trip_rec(deps, "cc000009", 13)
    assert act.history_here(deps, rec, s) == ["Gym", "Pool", "Sauna"]


def test_older_than_ninety_days_is_forgotten(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, stop: [])
    deps, clock = make_deps(tmp_path)
    _, s = trip_rec(deps, "dd000001", 6)
    your_block(deps, "Sauna", s.start, s.end)
    clock["now"] = t(6, 9, 0) + dt.timedelta(days=95)
    rec, here = trip_rec(deps, "dd000002", 13)
    assert act.history_here(deps, rec, here) == []


# --- the options ----------------------------------------------------------------------------------

def test_options_history_then_map_kind(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    monkeypatch.setattr(act, "_near", lambda d, stop: [mp("Spa", kind="sauna"), mp("Corner Café", kind="cafe")])
    _, old = trip_rec(deps, "ee000001", 6)
    your_block(deps, "Sauna", old.start, old.end)
    rec, s = trip_rec(deps, "ee000002", 13)
    assert act.stop_options(deps, rec, s) == (["Sauna", "Coffee"], True)


def test_options_from_the_map_only_have_no_default(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    monkeypatch.setattr(act, "_near", lambda d, stop: [mp("Corner Café", kind="cafe"), mp("Bar", kind="bar")])
    rec, s = trip_rec(deps, "ee000011", 13)
    assert act.stop_options(deps, rec, s) == (["Coffee", "Drinks"], False)


def test_at_most_three_options(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    monkeypatch.setattr(act, "_near", lambda d, stop: [mp("R", kind="restaurant"), mp("C", kind="sports_centre")])
    rec, s = trip_rec(deps, "ee000021", 13)
    options, _ = act.stop_options(deps, rec, s)
    assert options == ["Dinner", "Lunch", "Gym"]


def test_the_trips_own_activity_and_movements_are_never_options(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    monkeypatch.setattr(act, "_near", lambda d, stop: [])
    for i, name in enumerate(["Dog walk", "Bike ride", "Coffee"]):
        _, old = trip_rec(deps, f"ff00000{i}", 5 + i)
        your_block(deps, name, old.start, old.end)
    rec, s = trip_rec(deps, "ff000009", 13, purpose={"name": "Dog walk", "source": "user_block"})
    assert act.stop_options(deps, rec, s) == (["Coffee"], True)


# --- Rename's suggestions -------------------------------------------------------------------------

class NamesModel:
    def __init__(self, names=None, error=None):
        self.names, self.error, self.calls = names or [], error, []

    def create_fast_parse(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=json.dumps({"names": self.names}))])


def view_of(rec):
    return {"id": rec["id"], "version": 3, "name": "Coffee", "left": t(13, 10, 0).isoformat(),
            "back": None, "km": 2.1, "mode": "Walk",
            "parts": [{"kind": "stop", "state": "pending", "activity": "Coffee", "place": "Lumen",
                       "start": t(13, 10, 10).isoformat(), "end": t(13, 10, 40).isoformat()}]}


def test_suggestions_one_call_per_version(tmp_path):
    model = NamesModel(["Coffee", "Morning coffee", "Coffee at Lumen", "A fourth"])
    deps, _ = make_deps(tmp_path, model=model)
    rec, _ = trip_rec(deps, "ab000001", 13)
    assert act.suggest_names(deps, view_of(rec), rec) == ["Morning coffee", "Coffee at Lumen", "A fourth"]
    assert act.suggest_names(deps, view_of(rec), deps.records.get("ab000001")) == ["Morning coffee", "Coffee at Lumen", "A fourth"]
    assert len(model.calls) == 1
    assert not re.search(r"\d+\.\d{3,}", model.calls[0]["content"])     # no coordinates reach the model


def test_suggestions_fail_quietly(tmp_path):
    deps, _ = make_deps(tmp_path, model=NamesModel(error=TimeoutError()))
    rec, _ = trip_rec(deps, "ab000002", 13)
    assert act.suggest_names(deps, view_of(rec), rec) == []
