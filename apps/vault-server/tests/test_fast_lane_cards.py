"""The fast lane writes a block's `card` link, not a `project` (memory cards, task 5)."""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from src.services.cards.index import CardIndex
from src.services.fast_lane.actions import PlanInputs, plan_turn
from src.services.fast_lane.contract import Clause, ParseResult
from src.services.fast_lane.matching import match_record, same_activity
from src.services.fast_lane.time_resolver import ClauseResolution, Placement, logical_date
from src.services.vault_service import VaultService

TZ = ZoneInfo("Asia/Jerusalem")
NOW = dt.datetime(2026, 12, 16, 12, 0, tzinfo=TZ)


@pytest.fixture
def index(tmp_path):
    (tmp_path / "AGENTS.md").write_text("# agents")
    vault = VaultService(tmp_path, "Asia/Jerusalem")
    vault.write_file("20-cards/activities/Work with Dani.md", {
        "type": "card", "category": "activity", "name": "Work with Dani",
        "status": "active", "aliases": ["Dani sessions"]}, "")
    vault.write_file("20-cards/activities/Work with Avi.md", {
        "type": "card", "category": "activity", "name": "Work with Avi", "status": "active"}, "")
    return CardIndex(vault.vault_path)


def plan_one(name, project, cards):
    start, end = dt.datetime(2026, 12, 16, 10, 0, tzinfo=TZ), dt.datetime(2026, 12, 16, 11, 0, tzinfo=TZ)
    c = Clause(op="log_block", intent="record", stated=True, evidence="words", name=name, project=project)
    res = ClauseResolution("fact", Placement(start, end, "exact", "exact", logical_date(start, 5)))
    [line] = plan_turn(ParseResult((c,), None), [res], PlanInputs(now=NOW, message_id=7, cards=cards))
    return line.steps[0]


def test_fast_lane_block_gets_card_from_project_or_name(index):
    by_project = plan_one("Coding", "Dani sessions", index)
    assert by_project.params["_fast"]["fields"]["card"] == "[[Work with Dani]]"
    assert "project" not in by_project.params["_fast"]["fields"]

    by_name = plan_one("Work with Dani", None, index)
    assert by_name.params["_fast"]["fields"]["card"] == "[[Work with Dani]]"


def test_project_wins_over_name_when_both_resolve(index):
    step = plan_one("Dani sessions", "Work with Dani", index)
    assert step.params["_fast"]["fields"]["card"] == "[[Work with Dani]]"


def test_unknown_name_gets_no_card(index):
    step = plan_one("Dog walk", "Mazkir", index)
    fields = step.params["_fast"]["fields"]
    assert fields["card"] is None and "project" not in fields
    # the words still travel as a wikilink in the daily note, as before
    assert step.params["wikilinks"] == ["Mazkir"]


def test_no_card_index_means_no_card():
    step = plan_one("Work with Dani", "Work with Dani", None)
    assert step.params["_fast"]["fields"]["card"] is None


def test_a_fast_turn_writes_the_card_link_to_the_ledger(tmp_path, vault_service, index):
    from tests.test_fast_lane_turn import SETTINGS, ctx, parse_to, setup
    from src.services.fast_lane.contract import TimeWords
    from src.services.fast_lane.turn import run_fast_turn

    deps, events, _ = setup(tmp_path, vault_service)
    deps.cards = index
    c = Clause("log_block", "record", True, "Coding 18:00-19:00", "Coding", project="Dani sessions",
               time=TimeWords(start="18:00", end="19:00"))
    run_fast_turn(ctx("Coding 18:00-19:00"), deps, SETTINGS, message_id=5, parse=parse_to(c))
    [block] = events.get_events("2026-01-10")
    assert block["card"] == "[[Work with Dani]]" and "project" not in block


# --- matching by card (task 6) ------------------------------------------------

def untimed_plan(name="LCD setup", card="[[Work with Dani]]", date="2026-12-16", **extra):
    """A booked day for a job: a pending plan with no time yet."""
    return {"id": "p1", "date": date, "name": name, "card": card, "proposed": True, "intent": "plan",
            "source": "manual", "start_time": None, "end_time": None, **extra}


def test_names_differ_but_card_same_counts_as_same_activity(index):
    block = {"id": "a", "name": "LCD setup", "card": "[[Dani sessions]]",   # linked by an alias
             "start_time": "2026-12-16T10:00:00", "end_time": "2026-12-16T11:00:00"}
    assert same_activity("Work with Dani", (), block, "[[Work with Dani]]", cards=index)
    assert not same_activity("Work with Dani", (), block)                   # no card: names alone, as before
    assert not same_activity("Work with Dani", (), block, "[[Work with Dani]]")   # no index: nothing resolves
    assert not same_activity("Work with Avi", (), block, "[[Work with Avi]]", cards=index)
    assert not same_activity("Work with Dani", (), {**block, "card": "[[Nobody]]"}, "[[Work with Dani]]",
                             cards=index)


def test_fast_lane_record_confirms_untimed_plan_by_card(index):
    # "Finished at Dani's job at 04:00": an end, after midnight, for a job booked the day before.
    end = dt.datetime(2026, 12, 17, 4, 0, tzinfo=TZ)
    plan = untimed_plan()
    m = match_record("Work with Dani", (), None, end, [plan], TZ, card="[[Work with Dani]]", cards=index)
    assert m.kind == "confirm" and m.block is plan
    assert match_record("Work with Dani", (), None, end, [plan], TZ).kind == "create"    # no card: as before


def test_an_untimed_plan_of_another_card_is_not_confirmed(index):
    end = dt.datetime(2026, 12, 17, 4, 0, tzinfo=TZ)
    plan = untimed_plan(card="[[Work with Avi]]")
    assert match_record("Work with Dani", (), None, end, [plan], TZ, card="[[Work with Dani]]",
                        cards=index).kind == "create"


def test_an_untimed_plan_after_the_record_is_not_confirmed(index):
    end = dt.datetime(2026, 12, 17, 4, 0, tzinfo=TZ)
    plan = untimed_plan(date="2026-12-18")
    assert match_record("Work with Dani", (), None, end, [plan], TZ, card="[[Work with Dani]]",
                        cards=index).kind == "create"


def test_a_confirmed_untimed_plan_is_left_alone(index):
    end = dt.datetime(2026, 12, 17, 4, 0, tzinfo=TZ)
    plan = untimed_plan(state="approved", proposed=None, intent="record")
    assert match_record("Work with Dani", (), None, end, [plan], TZ, card="[[Work with Dani]]",
                        cards=index).kind == "create"


def test_the_planner_passes_the_clause_card_to_matching(index):
    end = dt.datetime(2026, 12, 17, 4, 0, tzinfo=TZ)
    c = Clause(op="log_block", intent="record", stated=True, evidence="Finished at Dani's job at 04:00",
               name="Work with Dani")
    res = ClauseResolution("fact", Placement(None, end, None, "exact", dt.date(2026, 12, 16)))
    inputs = PlanInputs(now=dt.datetime(2026, 12, 17, 4, 5, tzinfo=TZ), message_id=8, cards=index,
                        candidates=[untimed_plan()])
    [line] = plan_turn(ParseResult((c,), None), [res], inputs)
    [step] = line.steps
    assert step.tool == "update_event" and step.params["event_id"] == "p1"
    assert step.params["_fast"]["state"] == "approved" and step.params["end_time"].startswith("2026-12-17T04:00")


def test_a_night_job_end_confirms_the_plan_of_its_logical_day(index):
    # Booked 17:25–04:05 nights on the 16th and the 17th; "finished at 04:00" on the 17th ends the 16th's.
    end = dt.datetime(2026, 12, 17, 4, 0, tzinfo=TZ)
    first = {**untimed_plan(), "id": "p16"}
    second = {**untimed_plan(date="2026-12-17"), "id": "p17"}
    m = match_record("Work with Dani", (), None, end, [second, first], TZ, card="[[Work with Dani]]",
                     cards=index, logical_date=dt.date(2026, 12, 16))
    assert m.kind == "confirm" and m.block is first
    # Through the planner, which hands over the placement's logical date.
    c = Clause(op="log_block", intent="record", stated=True, evidence="Finished at Dani's job at 04:00",
               name="Work with Dani")
    res = ClauseResolution("fact", Placement(None, end, None, "exact", dt.date(2026, 12, 16)))
    inputs = PlanInputs(now=dt.datetime(2026, 12, 17, 4, 5, tzinfo=TZ), message_id=9, cards=index,
                        candidates=[second, first])
    [line] = plan_turn(ParseResult((c,), None), [res], inputs)
    assert line.steps[0].params["event_id"] == "p16"


def test_with_a_logical_day_a_plan_on_another_day_is_not_confirmed(index):
    end = dt.datetime(2026, 12, 17, 4, 0, tzinfo=TZ)
    plan = untimed_plan(date="2026-12-15")
    assert match_record("Work with Dani", (), None, end, [plan], TZ, card="[[Work with Dani]]", cards=index,
                        logical_date=dt.date(2026, 12, 16)).kind == "create"


def test_a_plan_with_a_time_gives_the_booked_day_its_time(index):
    # "Dani's job 17:25" on a day already booked for it: the booking gets the time, no second block.
    start = dt.datetime(2026, 12, 16, 17, 25, tzinfo=TZ)
    plan = untimed_plan()
    m = match_record("Work with Dani", (), start, None, [plan], TZ, intent="plan", card="[[Work with Dani]]",
                     cards=index, logical_date=dt.date(2026, 12, 16))
    assert m.kind == "move" and m.block is plan
    assert match_record("Work with Dani", (), start, None, [plan], TZ, intent="plan").kind == "create"

    c = Clause(op="log_block", intent="plan", stated=True, evidence="Dani's job 17:25", name="Work with Dani")
    res = ClauseResolution("plan", Placement(start, None, "exact", None, dt.date(2026, 12, 16)))
    inputs = PlanInputs(now=dt.datetime(2026, 12, 15, 20, 0, tzinfo=TZ), message_id=10, cards=index,
                        candidates=[plan])
    [line] = plan_turn(ParseResult((c,), None), [res], inputs)
    [step] = line.steps
    assert step.tool == "update_event" and step.params["event_id"] == "p1"
    assert step.params["start_time"].startswith("2026-12-16T17:25") and "end_time" not in step.params
    assert step.params["_fast"]["state"] == "approved" and step.params["_fast"]["defer_calendar_sync"] is True


def test_a_plan_on_another_day_leaves_the_booking_alone(index):
    start = dt.datetime(2026, 12, 18, 17, 25, tzinfo=TZ)
    assert match_record("Work with Dani", (), start, None, [untimed_plan()], TZ, intent="plan",
                        card="[[Work with Dani]]", cards=index,
                        logical_date=dt.date(2026, 12, 18)).kind == "create"
