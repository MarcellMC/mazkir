"""The fast lane writes a block's `card` link, not a `project` (memory cards, task 5)."""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from src.services.cards.index import CardIndex
from src.services.fast_lane.actions import PlanInputs, plan_turn
from src.services.fast_lane.contract import Clause, ParseResult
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
