"""Parallel calendar reads must never share one HTTP transport.

On 2026-12-03 the agent called `list_events` for 8 dates, `parallel_executor`
ran them in 8 threads, and all of them read Google through the one
`httplib2.Http` `CalendarService` kept for the whole process. httplib2 holds
one connection per host, so the threads shared one `SSLSocket`; neither
httplib2 nor OpenSSL allows that, and the worker died with SIGSEGV inside
`SSL_read_ex`. A segfault cannot be caught, and uvicorn's reload supervisor
does not restart a dead worker, so the server stayed down for two days.

The fake transport here stands in for that socket: it raises if a second
thread enters `request()` while one is already inside, which is the
condition the real one turns into memory corruption. The calls go through
the real `_execute_tool_batch` → `parallel_executor` → `day_assembly` →
`get_todays_events_with_status` path, so any shared transport on the way
is caught.
"""

import asyncio
import json
import threading
import time
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import httplib2
import pytest
from google.oauth2.credentials import Credentials

from src.services.agent_service import AgentService
from src.services.calendar_service import CalendarService
from src.services.events_service import EventsService

DATES = [f"2026-12-0{d}" for d in range(1, 9)]


class _OneThreadAtATimeHttp:
    """An `httplib2.Http` stand-in that refuses concurrent use."""

    instances: list["_OneThreadAtATimeHttp"] = []

    def __init__(self, *args, timeout=None, **kwargs):
        self.timeout = timeout
        self._in_use = False
        self._flag_lock = threading.Lock()
        _OneThreadAtATimeHttp.instances.append(self)

    def request(self, uri, method="GET", body=None, headers=None, **kwargs):
        with self._flag_lock:
            if self._in_use:
                raise RuntimeError("one Http used by two threads at once")
            self._in_use = True
        try:
            time.sleep(0.05)
            if "/calendarList" in uri:
                payload = {"items": [{"id": "mazkir-cal", "summary": "Mazkir"}]}
            else:
                day = parse_qs(urlparse(uri).query)["timeMin"][0][:10]
                payload = {"items": [{
                    "id": f"ev-{day}",
                    "summary": "Dog walk",
                    "start": {"dateTime": f"{day}T08:00:00+02:00"},
                    "end": {"dateTime": f"{day}T08:30:00+02:00"},
                }]}
            return httplib2.Response({"status": "200"}), json.dumps(payload).encode()
        finally:
            with self._flag_lock:
                self._in_use = False


@pytest.fixture
def calendar(monkeypatch):
    _OneThreadAtATimeHttp.instances.clear()
    monkeypatch.setattr(httplib2, "Http", _OneThreadAtATimeHttp)
    cs = CalendarService(credentials_path="/nonexistent", token_path="/nonexistent")
    monkeypatch.setattr(cs, "_get_credentials", lambda: Credentials(token="t"))
    assert asyncio.run(cs.initialize())
    return cs


@pytest.fixture
def agent(mock_services, calendar, tmp_path, monkeypatch):
    import src.main as main

    vault = MagicMock()
    vault.vault_path = tmp_path / "vault"
    vault.list_active_habits.return_value = []
    vault.read_daily_note.return_value = {"content": ""}
    monkeypatch.setattr(main, "get_vault", lambda: vault)
    monkeypatch.setattr(main, "get_calendar", lambda: calendar)
    monkeypatch.setattr(main, "get_timeline", lambda: None)

    services = dict(mock_services)
    services["calendar"] = calendar
    services["events"] = EventsService(tmp_path / "events")
    return AgentService(**services)


def test_eight_parallel_list_events_each_get_the_calendar(agent):
    calls = [
        {"name": "list_events", "id": f"t{i}", "input": {"date": d}}
        for i, d in enumerate(DATES)
    ]
    gate_info = {c["id"]: (1.0, "test") for c in calls}

    results = agent._execute_tool_batch(calls, gate_info)

    assert len(results) == 8
    for call, _conf, _reason, result in results:
        assert result["ok"], result
        data = result["data"]
        assert not data.get("degraded"), f"{call['input']['date']} fell back: {data}"
        names = [e["name"] for e in data["events"]]
        assert "Dog walk" in names, f"{call['input']['date']} lost the calendar: {names}"


def test_the_transport_times_out_in_seconds_not_minutes(agent):
    agent._execute_tool_batch(
        [{"name": "list_events", "id": "t0", "input": {"date": DATES[0]}}],
        {"t0": (1.0, "test")},
    )
    assert _OneThreadAtATimeHttp.instances
    assert all(h.timeout <= 60 for h in _OneThreadAtATimeHttp.instances)
