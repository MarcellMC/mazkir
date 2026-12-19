"""A sleep logged across midnight, end to end (2026-12-18).

Reported as "you said it was logged at 04:35, but in /day I see 00:00". The
cause of that report was a wrong date on the start (the agent stored a Sleep
from 2026-12-17 04:35 to 12-18 14:06; see `test_open_blocks_and_gaps.py`).
These tests pin what made a split block hard to read even when it is right:
a cross-midnight span is stored as one row per calendar day (Ship 4), so a
night's sleep is 23:00–23:59 under the first date and 00:00–04:35 under the
second, and

  * `create_event` returned no timestamp at all, so the reply quoted the times
    the call *meant* to write rather than the ones stored, and never mentioned
    the split;
  * `/day` reads one date's file, so the second row arrived with nothing
    saying it was a continuation;
  * a bare `HH:MM:SS` start was anchored to no date, and the day a row is
    filed under is sliced off the front of its start — so it really did go
    somewhere the day could not read it back.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from src.api.routes.daily import _with_continuations
from src.services.agent_service import AgentService
from src.services.events_service import EventsService


@pytest.fixture
def agent(tmp_path):
    events = EventsService(events_path=tmp_path / "events")
    vault = MagicMock()
    vault.read_daily_note.return_value = {"content": "# Day\n"}
    service = AgentService(
        claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=None,
        events=events, media_path=tmp_path / "media",
    )
    service._test_events_path = tmp_path / "events"
    return service


def stored(agent, date):
    path = agent._test_events_path / f"{date}.json"
    return json.loads(path.read_text()) if path.exists() else []


class TestSleepAcrossMidnight:
    def test_both_halves_are_stored_with_the_times_they_were_given(self, agent):
        result = agent._tool_create_event({
            "name": "Sleep", "date": "2026-12-17",
            "start_time": "23:00", "end_time": "04:35",
        })
        assert result["ok"] is True

        first = stored(agent, "2026-12-17")
        second = stored(agent, "2026-12-18")
        assert [e["start_time"] for e in first] == ["2026-12-17T23:00:00"]
        assert [e["end_time"] for e in first] == ["2026-12-17T23:59:59"]
        assert [e["start_time"] for e in second] == ["2026-12-18T00:00:00"]
        assert [e["end_time"] for e in second] == ["2026-12-18T04:35:00"]
        # The two halves are one block to the user, which is what makes the
        # 00:00 explicable rather than wrong.
        assert first[0]["logical_id"] == second[0]["logical_id"]

    def test_the_result_says_what_was_stored_and_that_it_split(self, agent):
        """The agent reported "04:35" from its own intent because the result
        named no time. It now carries the span as stored, plus a row per day,
        so the reply can say where each half went."""
        data = agent._tool_create_event({
            "name": "Sleep", "date": "2026-12-17",
            "start_time": "23:00", "end_time": "04:35",
        })["data"]

        assert data["start_time"] == "2026-12-17T23:00:00"
        assert data["end_time"] == "2026-12-18T04:35:00"
        assert data["split_across_days"] is True
        assert [(d["date"], d["start_time"], d["end_time"]) for d in data["days"]] == [
            ("2026-12-17", "2026-12-17T23:00:00", "2026-12-17T23:59:59"),
            ("2026-12-18", "2026-12-18T00:00:00", "2026-12-18T04:35:00"),
        ]
        # `fragments` keeps its list-of-ids shape: the habit hook takes the
        # last one to tick, and the location writer turns them into refs.
        assert data["fragments"] == [d["event_id"] for d in data["days"]]

    def test_a_block_within_one_day_reports_its_times_and_no_split(self, agent):
        data = agent._tool_create_event({
            "name": "Gym", "date": "2026-12-18",
            "start_time": "07:00", "duration_minutes": 60,
        })["data"]

        assert data["start_time"] == "2026-12-18T07:00:00"
        assert data["end_time"] == "2026-12-18T08:00:00"
        assert "split_across_days" not in data
        assert "days" not in data

    def test_the_tool_description_tells_the_agent_to_report_the_split(self, agent):
        """The times in the result are only half of it: an unreported split
        is how a correct record became a bug report."""
        description = agent.tools["create_event"]["schema"]["description"]
        assert "split_across_days" in description

    def test_the_schedule_line_is_written_once_on_the_day_it_started(self, agent):
        """One utterance, one line. The note belongs to the day the span
        began, which is what `date` means for a cross-midnight block."""
        agent._tool_create_event({
            "name": "Sleep", "date": "2026-12-17",
            "start_time": "23:00", "end_time": "04:35",
        })
        written = [c.args[0] for c in agent.vault.write_daily_note.call_args_list]
        assert written == ["2026-12-17"]


class TestAnUnanchoredTimeNeverReachesStorage:
    def test_a_bare_hhmmss_start_is_filed_under_the_real_date(self, agent):
        """`04:35:00` used to be stored verbatim, which put the row in
        `data/events/04:35:00.json` — written, and unreadable by every day."""
        result = agent._tool_create_event({
            "name": "Sleep", "date": "2026-12-18", "start_time": "04:35:00",
        })
        assert result["ok"] is True

        files = sorted(p.name for p in (agent._test_events_path).glob("*.json"))
        assert files == ["2026-12-18.json"]
        assert stored(agent, "2026-12-18")[0]["start_time"] == "2026-12-18T04:35:00"

    def test_a_time_that_cannot_be_read_is_refused_not_crashed(self, agent):
        """It used to raise `Invalid isoformat string` out of the tool, which
        the agent cannot act on — and, arriving alone, to be stored as given."""
        result = agent._tool_create_event({
            "name": "Sleep", "date": "2026-12-18", "start_time": "04:35 AM",
        })
        assert result["ok"] is False
        assert result["error"]["code"] == "SCHEMA_INVALID"
        assert list((agent._test_events_path).glob("*.json")) == []


class TestContinuationMarker:
    """`/day` reads one date's file, so the later half has to be told where it
    began — otherwise 00:00 is indistinguishable from a block that really
    started at midnight."""

    def test_the_later_half_carries_the_time_it_began(self):
        previous = [{"id": "a", "logical_id": "n1", "start_time": "2026-12-17T23:00:00"}]
        today = [{"id": "b", "logical_id": "n1", "start_time": "2026-12-18T00:00:00"}]

        assert _with_continuations(today, previous)[0]["_continues_from"] == "23:00"

    def test_an_unrelated_block_is_untouched(self):
        previous = [{"id": "a", "logical_id": "n1", "start_time": "2026-12-17T23:00:00"}]
        today = [{"id": "c", "logical_id": "n2", "start_time": "2026-12-18T09:00:00"}]

        assert "_continues_from" not in _with_continuations(today, previous)[0]

    def test_an_ongoing_block_already_says_so(self):
        """`_with_ongoing` draws yesterday's open block from 00:00 too, and
        marks it `ongoing` — two explanations of the same row would be one
        too many."""
        previous = [{"id": "a", "logical_id": "n1", "start_time": "2026-12-17T23:00:00"}]
        today = [{"id": "a", "logical_id": "n1", "start_time": "2026-12-18T00:00:00",
                  "_ongoing": True}]

        assert "_continues_from" not in _with_continuations(today, previous)[0]

    def test_a_day_with_nothing_split_is_returned_as_is(self):
        today = [{"id": "c", "start_time": "2026-12-18T09:00:00"}]
        assert _with_continuations(today, []) is today
