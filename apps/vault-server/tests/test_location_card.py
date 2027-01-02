"""The coordinate-free trip card and the day list (trip card spec §4.1), on synthetic trips."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routes import locations as route
from src.auth import verify_api_key
from src.services.location import activities as act
from src.services.location import card as card_mod
from src.services.location.card import card, day_cards
from src.services.location.model import Leg, Stop, Trip
from src.services.location.records import new_record
from tests.location_fixtures import TZ, at, t
from tests.location_pipeline_fixtures import make_deps

TID = "ab12cd34"


def build(deps, *, back=True, left=None, stops=2):
    left = left or t(13, 10, 0)
    ss = []
    for i in range(stops):
        lat, lng = at(300 * (i + 1), 0)
        s0 = left + dt.timedelta(minutes=10 + 20 * i)
        ss.append(Stop(f"s{i + 1}", s0, s0 + dt.timedelta(minutes=8), lat, lng, 5.0, 300.0 * (i + 1)))
    trip = Trip(TID, "home", left, "location", ss, [], left + dt.timedelta(hours=1) if back else None, "location")
    trip.distance_m = 1840.0
    rec = new_record(trip)
    deps.records.save(rec)
    return rec


def block(deps, rec, part, name, start, end, state=None, day="2026-11-13"):
    ev = {"name": name, "start_time": start.isoformat(), "end_time": end.isoformat(), "source": "location",
          "proposed": True}
    if state:
        ev["state"] = state
    events = deps.events.get_events(day)
    ev["id"] = f"evt_{len(events)}x"
    deps.events.save_events(day, events + [ev])
    rec["blocks"][part] = {"date": day, "event_id": ev["id"]}


def walk(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)
    else:
        yield node


def test_card_shape_has_no_coordinates(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    monkeypatch.setattr(card_mod, "near_places", lambda d, s: [("A", "Cafe", *at(310, 20))])
    out = card(rec, deps)
    for item in walk(out):
        assert item not in {"lat", "lng", "lon", "centre", "points"}
        if isinstance(item, float):
            assert round(item, 2) == item
    assert out["parts"][0]["places"] == [{"letter": "A", "label": "Cafe", "distance_m": 20}]


def test_states_follow_blocks(tmp_path):
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    for sid in ("s1", "s2"):
        rec["stops"][sid] = {"status": "named", "name": f"Spot {sid}", "place": None}
    rec["purpose"] = {"name": "Errand"}
    s = {x.id: x for x in __import__("src.services.location.edits", fromlist=["trip_of"]).trip_of(rec).stops}
    block(deps, rec, "stop:s1", "Spot s1", s["s1"].start, s["s1"].end, state="approved")
    block(deps, rec, "stop:s2", "Spot s2", s["s2"].start, s["s2"].end)
    block(deps, rec, "trip", "Errand", t(13, 10, 0), t(13, 11, 0))
    out = card(rec, deps)
    assert [p["state"] for p in out["parts"]] == ["approved", "pending"]
    assert out["state"] == "pending"
    rec["blocks"].pop("stop:s2")
    assert card(rec, deps)["parts"][1]["state"] == "pending"      # named, no block
    block(deps, rec, "trip", "Errand", t(13, 10, 0), t(13, 11, 0), state="approved")
    assert card(rec, deps)["state"] == "approved"


def test_a_stop_that_is_your_block_takes_your_blocks_state(tmp_path):     # 6 Dec Sauna
    deps, _ = make_deps(tmp_path)
    rec = build(deps, stops=1)
    rec["stops"]["s1"] = {"status": "named", "name": "Sauna", "place": "Country Club", "answered": True,
                          "from_block": "evt_0x"}
    rec["purpose"] = {"name": "Sauna"}
    s1 = __import__("src.services.location.edits", fromlist=["trip_of"]).trip_of(rec).stops[0]
    block(deps, rec, "stop:s1", "Sauna", s1.start, s1.end, state="approved")      # your block, approved
    rec["merged"]["stop:s1"] = rec["blocks"].pop("stop:s1")
    block(deps, rec, "trip", "Sauna", t(13, 10, 0), t(13, 11, 0))
    out = card(rec, deps)
    assert (out["parts"][0]["name"], out["parts"][0]["state"]) == ("Sauna", "approved")
    rec["merged"]["stop:s1"]["filled"] = {"end_time": None}                       # location filled, not yet ✓
    assert card(rec, deps)["parts"][0]["state"] == "pending"
    rec["merged"]["stop:s1"]["rejected"] = rec["merged"]["stop:s1"]["confirmed"] = True   # ✕
    assert card(rec, deps)["parts"][0]["state"] == "dismissed"
    rec["blocks"]["trip"]["gone"] = True
    deps.events.save_events("2026-11-13", [dict(e, state="dismissed") if e["name"] == "Sauna" and e["source"] == "location"
                                           else e for e in deps.events.get_events("2026-11-13")])
    assert card(rec, deps)["state"] == "dismissed"


def test_unnamed_stop_is_asked(tmp_path):
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    rec["stops"]["s1"] = {"status": "asked", "name": None, "place": None,
                          "options": [{"name": "Cafe"}, {"name": "Shop"}]}
    out = card(rec, deps)
    assert out["state"] == "asked" and out["name"] is None
    # The model's place guesses are no longer the options: what you did is (trip activities, 2026-12-19).
    assert out["parts"][0]["state"] == "asked" and out["parts"][0]["guesses"] == []


def test_paused_stop(tmp_path):
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    rec["stops"]["s1"] = {"status": "unnamed", "name": None, "place": None, "answered": True}
    assert card(rec, deps)["parts"][0]["state"] == "pause"


def test_dismissed_stop_kept_and_marked(tmp_path):
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    rec["stops"]["s1"] = {"status": "named", "name": "Cafe", "place": None}
    block(deps, rec, "stop:s1", "Cafe", t(13, 10, 10), t(13, 10, 18), state="dismissed")
    p = card(rec, deps)["parts"][0]
    assert p["state"] == "dismissed" and p["name"] == "Cafe"


def test_an_open_trip_is_never_approved(tmp_path):
    """While you are out, ✕ on the leg you are on and ✓ on every stop is not the trip approved."""
    from src.services.location.edits import trip_of

    deps, _ = make_deps(tmp_path)
    for back in (False, True):
        rec = build(deps, back=back)
        rec["purpose"] = {"name": "Errand"}
        for st in trip_of(rec).stops:
            rec["stops"][st.id] = {"status": "named", "name": f"Spot {st.id}", "place": None}
            block(deps, rec, f"stop:{st.id}", f"Spot {st.id}", st.start, st.end, state="approved")
        block(deps, rec, "leg:s2-home", "Walk", t(13, 10, 40), t(13, 10, 50), state="dismissed")
        assert card(rec, deps)["state"] == ("approved" if back else "pending")


def test_open_trip_has_null_back(tmp_path):
    deps, _ = make_deps(tmp_path)
    out = card(build(deps, back=False), deps)
    assert out["back"] is None and out["open"] is True
    assert out["left"].endswith("+02:00") or "+" in out["left"]
    assert card(build(deps), deps)["open"] is False


def test_places_lettered_and_rounded(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    s1 = rec["trip"]["stops"][0]
    pins = [("A", "One", s1["lat"] + 0.0004, s1["lng"]), ("B", "Two", s1["lat"], s1["lng"] + 0.0007)]
    monkeypatch.setattr(card_mod, "near_places", lambda d, s: pins if s.id == "s1" else [])
    out = card(rec, deps)["parts"][0]["places"]
    assert [p["letter"] for p in out] == ["A", "B"]
    assert all(p["distance_m"] % 10 == 0 for p in out) and out[0]["distance_m"] == 40


def test_version_reported_and_undo(tmp_path):
    deps, clock = make_deps(tmp_path)
    rec = build(deps)
    assert card(rec, deps)["version"] == 0 and card(rec, deps)["can_undo"] is False
    from src.services.location import card_undo

    rec["version"] = 4
    deps.records.save(rec)
    card_undo.push(card_undo.snapshot(rec, deps, "name_stop"), deps)   # an edit that changed nothing yet
    rec = deps.records.get(rec["id"])
    out = card(rec, deps)
    assert out["version"] == 4 and out["can_undo"] is True
    rec["undo"][-1]["at"] = (clock["now"] - dt.timedelta(hours=30)).isoformat()
    assert card(rec, deps)["can_undo"] is False


def test_day_list_uses_logical_day(tmp_path):
    deps, _ = make_deps(tmp_path)
    build(deps, left=t(14, 2, 0))
    assert [c["id"] for c in day_cards(deps, dt.date(2026, 11, 13))] == [TID]
    assert day_cards(deps, dt.date(2026, 11, 14)) == []


def test_day_list_skips_a_trip_joined_into_another(tmp_path):
    # A joined-away trip is part of the trip it joined: listing it would let
    # "Join with next trip" pick it (always refused) and /day draw it twice.
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    rec["joined_into"] = "99999999"
    deps.records.save(rec)
    assert day_cards(deps, dt.date(2026, 11, 13)) == []


@pytest.fixture
def client(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    build(deps)
    monkeypatch.setattr(route.settings, "location_awareness", "on")
    monkeypatch.setattr(route, "_runtime", lambda: SimpleNamespace(deps=deps))
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[verify_api_key] = lambda: None
    return TestClient(app)


def test_routes(client, monkeypatch):
    assert client.get(f"/locations/trips/{TID}/card").json()["id"] == TID
    assert client.get("/locations/trips/00000000/card").status_code == 404
    assert [c["id"] for c in client.get("/locations/trips?date=2026-11-13").json()["trips"]] == [TID]
    assert client.get("/locations/trips?date=../x").status_code == 422
    monkeypatch.setattr(route, "_runtime", lambda: None)
    assert client.get(f"/locations/trips/{TID}/card").status_code == 404
    assert client.get("/locations/trips?date=2026-11-13").status_code == 404


def test_places_for_every_stop_but_dismissed(tmp_path, monkeypatch):
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    rec["stops"]["s1"] = {"status": "named", "name": "Cafe", "place": None}
    rec["stops"]["s2"] = {"status": "named", "name": "Shop", "place": None}
    block(deps, rec, "stop:s2", "Shop", t(13, 10, 30), t(13, 10, 38), state="approved")
    monkeypatch.setattr(card_mod, "near_places", lambda d, s: [("A", "One", *at(310, 20))])
    p1, p2 = card(rec, deps)["parts"]
    assert p1["state"] == "pending" and p2["state"] == "approved"
    assert [(x["letter"], x["label"]) for x in p1["places"]] == [(x["letter"], x["label"]) for x in p2["places"]] and p1["places"][0]["letter"] == "A"
    block(deps, rec, "stop:s1", "Cafe", t(13, 10, 10), t(13, 10, 18), state="dismissed")
    assert card(rec, deps)["parts"][0]["places"] == []


def test_naive_leg_time_is_read_in_the_vault_zone(tmp_path):
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    naive = dt.datetime(2026, 11, 13, 10, 5)
    block(deps, rec, "leg:home-s1", "Walk", naive, naive + dt.timedelta(minutes=5))
    parts = card(rec, deps)["parts"]
    assert [p["id"] for p in parts] == ["leg:home-s1", "s1", "s2"]
    assert all(dt.datetime.fromisoformat(p["start"]).tzinfo for p in parts)



def test_dismissed_trip_block_makes_the_trip_dismissed(tmp_path):
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    block(deps, rec, "trip", "Walk", t(13, 10, 0), t(13, 11, 0), state="dismissed")
    assert card(rec, deps)["state"] == "dismissed"


def test_open_flag_on_parts(tmp_path):
    deps, _ = make_deps(tmp_path)
    rec = build(deps, back=False)
    assert all(p["open"] is False for p in card(rec, deps)["parts"])
    left = t(13, 10, 0)
    lat, lng = at(300, 0)
    trip = Trip("ee11ff22", "home", left, "location",
                [Stop("s1", left + dt.timedelta(minutes=10), None, lat, lng, 5.0, 300.0)], [], None, "location")
    rec2 = new_record(trip)
    deps.records.save(rec2)
    assert card(rec2, deps)["parts"][0]["open"] is True


# --- trip activities (spec "Built from the prototype", 2026-12-19) ----------------------------------

def mp(name, kind="cafe", d=10.0):
    return SimpleNamespace(name=name, kind=kind, distance_m=d, group="place", lat=0.0, lng=0.0)


def mine(deps, name, start, end, **extra):
    day = start.date().isoformat()
    ev = {"id": f"evt_{name.replace(' ', '')}_{start:%d%H%M}", "name": name, "start_time": start.isoformat(),
          "end_time": end.isoformat(), "source": "manual", **extra}
    deps.events.save_events(day, deps.events.get_events(day) + [ev])
    return ev


def past_stop_with(deps, name, day=6):
    """An earlier trip with a stop where s1 is now, covered by a block of yours."""
    lat, lng = at(300, 0)
    s0 = t(day, 10, 10)
    trip = Trip(f"0dd0000{day}", "home", t(day, 10, 0), "location",
                [Stop("s1", s0, s0 + dt.timedelta(minutes=30), lat, lng, 5.0, 300.0)], [], t(day, 11, 0), "location")
    deps.records.save(new_record(trip))
    mine(deps, name, s0, s0 + dt.timedelta(minutes=30))


def test_a_stop_you_did_something_at_before_takes_it_as_a_pending_name(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, s: [])
    deps, _ = make_deps(tmp_path)
    past_stop_with(deps, "Sauna")
    p = card(build(deps), deps)["parts"][0]
    assert (p["state"], p["defaulted"], p["name"], p["activity"], p["default"]) == ("pending", True, "Sauna", "Sauna", "Sauna")
    assert p["guesses"][0] == "Sauna"


def test_a_stop_with_only_map_options_keeps_asking(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, s: [mp("Corner Café", d=30)])
    deps, _ = make_deps(tmp_path)
    p = card(build(deps), deps)["parts"][0]
    assert (p["state"], p["defaulted"], p["guesses"], p["default"]) == ("asked", False, ["Coffee"], None)
    assert (p["place"], p["place_how"]) == ("Corner Café", "by")


def test_an_answer_names_the_activity_and_its_place(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, s: [])
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    rec["stops"]["s1"] = {"status": "named", "name": "Coffee at Lumen", "place": "Lumen", "answered": True}
    p = card(rec, deps)["parts"][0]
    assert (p["activity"], p["place"], p["place_how"]) == ("Coffee", "Lumen", "at")


def test_a_stop_named_for_the_trips_own_activity_is_on_its_route(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, s: [])
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    rec["purpose"] = {"name": "Dog walk", "source": "user_block"}
    rec["stops"]["s1"] = {"status": "named", "name": "Dog walk", "place": "Dog park", "answered": True}
    p = card(rec, deps)["parts"][0]
    assert (p["state"], p["name"], p["activity"], p["place"]) == ("route", None, None, "Dog park")


def test_a_block_of_yours_inside_the_trip_nests_in_it(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, s: [])
    deps, _ = make_deps(tmp_path)
    rec = build(deps)
    mine(deps, "Phone call", t(13, 10, 45), t(13, 10, 55))
    mine(deps, "Elsewhere", t(13, 14, 0), t(13, 15, 0))
    out = card(rec, deps)
    yours = [p for p in out["parts"] if p["kind"] == "yours"]
    assert [(p["name"], p["state"]) for p in yours] == [("Phone call", "approved")]
    assert [p["kind"] for p in out["parts"]] == ["stop", "stop", "yours"]
    assert out["name"] == "Phone call"


def named(rec):
    rec["stops"]["s1"] = {"status": "named", "name": "Coffee at Lumen", "place": "Lumen", "answered": True}
    rec["stops"]["s2"] = {"status": "named", "name": "Sauna", "place": "Sports club", "answered": True}
    return rec


def test_the_trip_is_named_from_its_activities(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, s: [])
    deps, _ = make_deps(tmp_path)
    out = card(named(build(deps)), deps)
    assert (out["name"], out["built"], out["state"]) == ("Coffee and Sauna", "Coffee and Sauna", "pending")


def test_a_name_you_gave_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, s: [])
    deps, _ = make_deps(tmp_path)
    rec = named(build(deps))
    rec["purpose"] = {"name": "Night out", "destination": None, "source": "answer"}
    out = card(rec, deps)
    assert (out["name"], out["built"], out["source"]) == ("Night out", "Coffee and Sauna", "answer")


def test_an_approved_trip_keeps_its_name(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, s: [])
    deps, _ = make_deps(tmp_path)
    rec = named(build(deps))
    rec["purpose"] = {"name": "Errands", "destination": None, "source": "guess"}
    block(deps, rec, "trip", "Errands", t(13, 10, 0), t(13, 11, 0), state="approved")
    out = card(rec, deps)
    assert (out["state"], out["name"]) == ("approved", "Errands")


def test_a_trip_with_no_activities_is_named_after_how_it_moved(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "_near", lambda d, s: [])
    deps, _ = make_deps(tmp_path)
    rec = build(deps, stops=0)
    rec["trip"]["legs"] = [Leg(t(13, 10, 0), t(13, 11, 0), 1840.0, "walk").to_dict()]
    out = card(rec, deps)
    assert (out["name"], out["mode"], out["state"]) == ("Walk", "Walk", "pending")


def test_names_route(client):
    assert client.post("/locations/trips/00000000/names").status_code == 404
    out = client.post(f"/locations/trips/{TID}/names").json()
    assert out["id"] == TID and out["suggested"] == []
