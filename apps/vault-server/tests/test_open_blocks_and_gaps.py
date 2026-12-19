"""Open blocks, and the answer to a gap question (2026-12-18 … 12-20).

Three conversations, one shape: a block that had begun and not ended was sent
to Google, which needs an end and got the default 30 minutes, and the next
merge read that end back as when the block finished. So "starting Mazkir #dev"
at 23:00 closed itself at 23:30, "01:50 end of Mazkir #dev session" found
nothing open and became a second block, and "Done at 22:00" for an interview
prep opened at 19:30 closed an unrelated row instead.

And a gap question that named its interval ("04:35–14:06 on 2026-12-18 is
unaccounted"), answered "Sleep", was stored from 2026-12-17 04:35: the agent
re-derived the date from "after the night out" and wrote a 33-hour sleep.
"""

from __future__ import annotations

import datetime as dt
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services import approval
from src.services.agent_service import AgentService
from src.services.events_service import EventsService

NOW = dt.datetime(2026, 12, 19, 1, 52)


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setattr(approval, "_local_now", lambda: NOW)
    events = EventsService(events_path=tmp_path / "events")
    vault = MagicMock()
    vault.read_daily_note.return_value = {"content": "# Day\n"}
    calendar = MagicMock()
    calendar.is_initialized = True
    calendar.create_event = AsyncMock(return_value="gcal_1")
    service = AgentService(
        claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=calendar,
        events=events, media_path=tmp_path / "media",
    )
    service._test_events_path = tmp_path / "events"
    return service


def stored(agent, date):
    path = agent._test_events_path / f"{date}.json"
    return json.loads(path.read_text()) if path.exists() else []


class TestIsOpen:
    def test_begun_without_an_end_is_open(self):
        assert approval.is_open({"start_time": "2026-12-18T23:00:00"}, NOW)

    def test_a_reminder_ahead_is_not_open(self):
        assert not approval.is_open({"start_time": "2026-12-19T09:00:00"}, NOW)

    def test_an_ended_block_is_not_open(self):
        assert not approval.is_open(
            {"start_time": "2026-12-18T23:00:00", "end_time": "2026-12-19T01:50:00"}, NOW)

    def test_still_running_stops_after_twelve_hours(self):
        assert approval.still_running({"start_time": "2026-12-18T14:00:00"}, NOW)
        assert not approval.still_running({"start_time": "2026-12-18T13:00:00"}, NOW)

    def test_a_dismissed_block_is_not_still_running(self):
        assert not approval.still_running(
            {"start_time": "2026-12-18T23:00:00", "state": "dismissed"}, NOW)


class TestOpenBlocksStayOutOfGoogle:
    def test_an_open_block_is_not_synced(self, agent):
        result = agent._tool_create_event({
            "name": "Mazkir #dev — memory cards", "date": "2026-12-18",
            "start_time": "23:00",
        })
        assert result["data"]["calendar_sync"] == {
            "ok": False, "attempted": False, "reason": "open"}
        agent.calendar.create_event.assert_not_awaited()
        assert stored(agent, "2026-12-18")[0]["source_ids"] == {}

    def test_a_reminder_is_still_synced(self, agent):
        """The Milpro fix (2026-09-12) stands: a start ahead with no end."""
        result = agent._tool_create_event({
            "name": "Give Matia the Milpro pill", "date": "2027-01-18",
            "start_time": "22:00",
        })
        assert result["data"]["calendar_sync"]["attempted"] is True
        agent.calendar.create_event.assert_awaited_once()

    def test_closing_it_syncs_it(self, agent):
        agent._tool_create_event({
            "name": "Preparing for the job interview", "date": "2026-12-18",
            "start_time": "19:30",
        })
        event_id = stored(agent, "2026-12-18")[0]["id"]

        result = agent._tool_update_event({"event_id": event_id, "end_time": "22:00"})

        assert result["data"]["calendar_sync"]["ok"] is True
        kwargs = agent.calendar.create_event.await_args.kwargs
        assert (kwargs["start_time"], kwargs["end_time"]) == ("19:30", "22:00")


class TestListEventsShowsWhatIsStillGoingOn:
    def test_yesterdays_open_block_is_listed_today(self, agent):
        agent._tool_create_event({
            "name": "Mazkir #dev — memory cards", "date": "2026-12-18",
            "start_time": "23:00",
        })
        rows = agent._tool_list_events({"date": "2026-12-19"})["data"]["events"]

        carried = [r for r in rows if r["name"] == "Mazkir #dev — memory cards"]
        assert len(carried) == 1
        assert carried[0]["date"] == "2026-12-18"
        assert carried[0]["ongoing"] is True
        assert carried[0]["end_time"] is None

    def test_an_open_block_today_is_marked_ongoing(self, agent):
        agent._tool_create_event({"name": "Reading", "date": "2026-12-19", "start_time": "01:30"})
        rows = agent._tool_list_events({"date": "2026-12-19"})["data"]["events"]
        assert [r.get("ongoing") for r in rows if r["name"] == "Reading"] == [True]

    def test_an_old_open_block_is_not_carried(self, agent):
        """Older than twelve hours it is a forgotten end, not something going on."""
        agent._tool_create_event({"name": "Errand", "date": "2026-12-18", "start_time": "10:00"})
        rows = agent._tool_list_events({"date": "2026-12-19"})["data"]["events"]
        assert not [r for r in rows if r["name"] == "Errand"]


class TestTheResultSaysHowLong:
    def test_the_wrong_date_shows_up_as_a_length(self, agent):
        """The actual 2026-12-18 call: the reply said "~9.5 hours"."""
        result = agent._tool_create_event({
            "name": "Sleep", "date": "2026-12-17",
            "start_time": "2026-12-17T04:35", "end_time": "2026-12-18T14:06",
        })
        assert result["data"]["duration_minutes"] == 2011

    def test_a_night_across_midnight(self, agent):
        result = agent._tool_create_event({
            "name": "Sleep", "date": "2026-12-17", "start_time": "23:00", "end_time": "04:35",
        })
        assert result["data"]["duration_minutes"] == 335

    def test_an_open_block_has_no_length(self, agent):
        result = agent._tool_create_event({"name": "Reading", "date": "2026-12-19", "start_time": "01:30"})
        assert "duration_minutes" not in result["data"]


class TestUpdateEventRefusesAnUnreadableTime:
    def test_null_as_a_string_is_refused_and_nothing_changes(self, agent):
        """2026-12-20: end_time "null" was stored as "2026-12-19Tnull:00"."""
        agent._tool_create_event({
            "name": "Work", "date": "2026-12-18",
            "start_time": "10:00", "end_time": "11:00",
        })
        event_id = stored(agent, "2026-12-18")[0]["id"]

        result = agent._tool_update_event({"event_id": event_id, "end_time": "null"})

        assert result["ok"] is False
        assert result["error"]["code"] == "SCHEMA_INVALID"
        assert stored(agent, "2026-12-18")[0]["end_time"] == "2026-12-18T11:00:00"


class TestTheGapRidesWithTheAnswer:
    def test_the_interval_is_given_as_timestamps(self, agent):
        content = agent._build_user_content("Sleep", reply_to={
            "text": "04:35–14:06 on 2026-12-18 is unaccounted — what was it?",
            "from": "assistant",
            "gap": {"start": "2026-12-18T04:35:00", "end": "2026-12-18T14:06:00"},
        })
        assert "start_time=2026-12-18T04:35:00 end_time=2026-12-18T14:06:00" in content
        assert content.endswith("Sleep")

    def test_no_gap_no_line(self, agent):
        content = agent._build_user_content("Sleep", reply_to={
            "text": "Anything else?", "from": "assistant", "gap": None,
        })
        assert "unaccounted interval" not in content

    def test_the_request_model_accepts_it(self):
        from src.api.routes.message import MessageRequest
        body = MessageRequest.model_validate({
            "text": "Sleep",
            "reply_to": {"text": "…", "from": "assistant",
                         "gap": {"start": "2026-12-18T04:35:00", "end": "2026-12-18T14:06:00"}},
        })
        assert body.reply_to.gap.start == "2026-12-18T04:35:00"


class TestApprovingAnOpenProposal:
    def test_it_waits_for_its_end(self, monkeypatch):
        import asyncio
        import src.main as main
        from src.api.routes.events import _settle_proposal

        monkeypatch.setattr(approval, "_local_now", lambda: NOW)
        calendar = MagicMock()
        calendar.is_initialized = True
        calendar.create_event = AsyncMock(return_value="gcal_1")
        monkeypatch.setattr(main, "get_calendar", lambda: calendar)
        monkeypatch.setattr(main, "get_vault", lambda: MagicMock())

        sync = asyncio.run(_settle_proposal(
            {"id": "e1", "name": "Work", "start_time": "2026-12-18T23:00:00",
             "source": "manual", "proposed": True}, "2026-12-18"))

        assert sync == {"ok": False, "attempted": False, "reason": "open"}
        calendar.create_event.assert_not_awaited()
