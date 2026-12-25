"""Tests for the /events route — source-availability tracking.

`_merge_from_sources` reports which upstream systems actually answered, so
`refresh_events` can tell "the calendar has nothing today" apart from "the
calendar failed to answer" — only the former means an unmatched persisted
event was genuinely deleted upstream.

Availability must be a positive signal from the source, not merely the
absence of an exception: `get_todays_events` swallows `HttpError` and
returns `[]` either way, `timeline.get_day` returns `[]`/empty when
`data/timeline/` doesn't exist, and `read_daily_note` catches
`FileNotFoundError` internally and returns an empty note. Each of those
looks identical to "the source answered and has nothing" unless gated on
something more than "the call didn't raise" — which is exactly the
condition that caused the Ship 2 data-loss bug (an expired OAuth token
looked identical to an empty calendar, and `refresh_events` deleted every
persisted calendar event for the day).
"""
import asyncio
import datetime as dt
from unittest.mock import MagicMock, patch

from src.api.routes import events as events_route


class TestMergeFromSourcesAvailability:
    def _run(self, calendar=None, vault=None, timeline=None):
        # Imported here, not at module level: importing `src.main` at
        # collection time (before any test executes) runs its module-level
        # `instrument_fastapi(app)` early and poisons the global OTel
        # tracer-provider state for the whole session — it made
        # test_agent_service.py's TestTracingSpans fail even though that
        # test runs first, because pytest imports every test module during
        # collection before executing any of them.
        import src.main  # noqa: F401 — break circular import (main imports routes)

        if vault is None:
            vault = MagicMock()
            vault.list_active_habits.return_value = []
            vault.read_daily_note.return_value = {"metadata": {}, "content": ""}
            vault.vault_path = MagicMock()
            vault.vault_path.exists.return_value = True

        with patch("src.main.get_vault", return_value=vault), \
                patch("src.main.get_calendar", return_value=calendar), \
                patch("src.main.get_timeline", return_value=timeline):
            _, available = asyncio.run(
                events_route._merge_from_sources(dt.date(2026, 8, 30))
            )
        return available

    # --- calendar ---

    def test_absent_calendar_is_not_available(self):
        assert "calendar" not in self._run(calendar=None)

    def test_uninitialized_calendar_is_not_available(self):
        calendar = MagicMock()
        calendar.is_initialized = False
        assert "calendar" not in self._run(calendar=calendar)

    def test_initialized_calendar_that_answers_is_available(self):
        calendar = MagicMock()
        calendar.is_initialized = True

        async def _events(**kwargs):
            return [], True

        calendar.get_todays_events_with_status = _events
        assert "calendar" in self._run(calendar=calendar)

    def test_calendar_that_fails_is_not_available(self):
        """The Critical this fix round exists for: get_todays_events itself
        swallows HttpError and returns [] regardless, so a failing calendar
        must be told apart via the ok flag, not by whether the call raised."""
        calendar = MagicMock()
        calendar.is_initialized = True

        async def _events(**kwargs):
            return [], False  # e.g. a 401/403/429 the calendar service swallowed

        calendar.get_todays_events_with_status = _events
        assert "calendar" not in self._run(calendar=calendar)

    # --- timeline ---

    def test_timeline_with_no_data_path_is_not_available(self):
        """timeline.get_day returns an empty structure, not an exception,
        when data/timeline/ doesn't exist — indistinguishable from a
        genuinely empty day unless gated on the path existing."""
        timeline = MagicMock()
        timeline.get_day.return_value = {"visits": [], "activities": []}
        timeline.data_path = MagicMock()
        timeline.data_path.exists.return_value = False
        assert "timeline" not in self._run(timeline=timeline)

    def test_timeline_with_a_data_path_is_available(self):
        timeline = MagicMock()
        timeline.get_day.return_value = {"visits": [], "activities": []}
        timeline.data_path = MagicMock()
        timeline.data_path.exists.return_value = True
        assert "timeline" in self._run(timeline=timeline)

    # --- daily note ---

    def test_missing_vault_directory_makes_daily_note_unavailable(self):
        """read_daily_note catches FileNotFoundError internally and returns
        an empty note either way, so the call succeeding says nothing about
        whether a note exists — gate on the vault directory resolving
        instead, which is the real "did this source answer" question. A
        missing note for `date` is legitimate information; a missing vault
        is not."""
        vault = MagicMock()
        vault.list_active_habits.return_value = []
        vault.read_daily_note.return_value = {"metadata": {}, "content": ""}
        vault.vault_path = MagicMock()
        vault.vault_path.exists.return_value = False
        assert "daily-note" not in self._run(vault=vault)

    def test_resolving_vault_directory_makes_daily_note_available(self):
        vault = MagicMock()
        vault.list_active_habits.return_value = []
        vault.read_daily_note.return_value = {"metadata": {}, "content": ""}
        vault.vault_path = MagicMock()
        vault.vault_path.exists.return_value = True
        assert "daily-note" in self._run(vault=vault)

    # --- habits ---
    #
    # `list_active_habits` calls `list_files("20-habits")`, which returns []
    # for a missing directory rather than raising — so "it didn't raise"
    # marks a renamed or missing habits directory as available, and every
    # persisted habit-derived event for the day looks deleted upstream.
    # These use a real tmp_path rather than a MagicMock vault_path, because
    # `MagicMock() / "20-habits"` yields another MagicMock whose `.exists()`
    # is truthy — the gate would pass without testing anything.

    def _real_vault(self, vault_path, habits=None, raises=False):
        vault = MagicMock()
        if raises:
            vault.list_active_habits.side_effect = OSError("vault unreadable")
        else:
            vault.list_active_habits.return_value = habits or []
        vault.read_daily_note.return_value = {"metadata": {}, "content": ""}
        vault.vault_path = vault_path
        vault.habit_book = None   # as VaultService has it until a habit book is attached
        return vault

    def test_missing_habits_directory_makes_habit_source_unavailable(self, tmp_path):
        assert "habit" not in self._run(vault=self._real_vault(tmp_path))

    def test_present_habits_directory_makes_habit_source_available(self, tmp_path):
        (tmp_path / "20-habits").mkdir()
        assert "habit" in self._run(vault=self._real_vault(tmp_path))

    def test_an_empty_habits_directory_is_still_available(self, tmp_path):
        """A vault with no habit files is real information — nothing is
        scheduled today — unlike a directory that isn't there at all."""
        (tmp_path / "20-habits").mkdir()
        assert "habit" in self._run(vault=self._real_vault(tmp_path, habits=[]))

    def test_a_vault_that_raises_makes_habit_source_unavailable(self, tmp_path):
        (tmp_path / "20-habits").mkdir()
        assert "habit" not in self._run(vault=self._real_vault(tmp_path, raises=True))


class TestCancelEvent:
    """POST /events/{date}/{id}/cancel — the edit view's other deferred button.

    Delete's softer sibling (design §6.3): Google keeps a restorable entry at
    `status: "cancelled"`, and since `events().list()` is called without
    `showDeleted` it drops out of the merge and stops being re-suggested."""

    def _install(self, monkeypatch, events, calendar=None):
        import src.main as main
        import src.api.routes.events as events_route

        class FakeEvents:
            # The real service's lock (routes take it around reconcile + save).
            lock = __import__('threading').RLock()

            def __init__(self):
                self.saved = {}

            def reconcile(self, date, fresh, available=None):
                return [dict(e) for e in events]

            def save_events(self, date, evts):
                self.saved[date] = evts

        fake = FakeEvents()
        monkeypatch.setattr(main, "get_events", lambda: fake)
        monkeypatch.setattr(main, "get_calendar", lambda: calendar)

        async def no_sources(date):
            return [], set()

        monkeypatch.setattr(events_route, "_merge_from_sources", no_sources)
        return fake

    @staticmethod
    def _calendar(cancelled=True):
        class FakeCalendar:
            is_initialized = True

            def __init__(self):
                self.cancelled = []

            async def cancel_event(self, event_id):
                self.cancelled.append(event_id)
                return cancelled

        return FakeCalendar()

    def _cancel(self, path):
        from fastapi.testclient import TestClient
        from src.main import app
        return TestClient(app).post(path)

    _SYNCED = {
        "id": "e1", "name": "Dentist", "source": "manual",
        "source_ids": {"calendar_id": "g1"},
    }

    def test_cancels_in_google_and_stops_suggesting_the_block(self, monkeypatch):
        calendar = self._calendar()
        fake = self._install(monkeypatch, [dict(self._SYNCED)], calendar=calendar)

        r = self._cancel("/events/2026-09-15/e1/cancel")

        assert r.status_code == 200, r.text
        assert calendar.cancelled == ["g1"]
        # Dismissed, not deleted: the block stays as the record that it was
        # planned, and /day omits dismissed blocks.
        assert fake.saved["2026-09-15"][0]["state"] == "dismissed"

    def test_a_block_with_no_google_entry_is_refused(self, monkeypatch):
        calendar = self._calendar()
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Reading", "source": "manual", "source_ids": {}},
        ], calendar=calendar)

        r = self._cancel("/events/2026-09-15/e1/cancel")

        assert r.status_code == 409
        assert calendar.cancelled == []
        assert fake.saved == {}

    def test_an_event_in_another_calendar_is_refused(self, monkeypatch):
        calendar = self._calendar()
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Standup", "source": "calendar", "calendar": "Work",
             "source_ids": {"calendar_id": "g1"}},
        ], calendar=calendar)

        r = self._cancel("/events/2026-09-15/e1/cancel")

        assert r.status_code == 409
        assert calendar.cancelled == []
        assert fake.saved == {}

    def test_nothing_changes_when_google_refuses(self, monkeypatch):
        calendar = self._calendar(cancelled=False)
        fake = self._install(monkeypatch, [dict(self._SYNCED)], calendar=calendar)

        r = self._cancel("/events/2026-09-15/e1/cancel")

        assert r.status_code == 502
        assert fake.saved == {}

    def test_nothing_changes_when_google_is_unreachable(self, monkeypatch):
        fake = self._install(monkeypatch, [dict(self._SYNCED)], calendar=None)

        r = self._cancel("/events/2026-09-15/e1/cancel")

        assert r.status_code == 503
        assert fake.saved == {}

    def test_an_unknown_event_is_404(self, monkeypatch):
        self._install(monkeypatch, [dict(self._SYNCED)], calendar=self._calendar())

        assert self._cancel("/events/2026-09-15/nope/cancel").status_code == 404

    def test_a_malformed_date_is_rejected_at_the_boundary(self):
        assert self._cancel("/events/not-a-date/e1/cancel").status_code == 422


class TestDeleteEvent:
    """DELETE /events/{date}/{id} — the edit view's delete button.

    It was drawn in Ship 5 and wired to nothing: every tap answered "Not wired
    up yet". A delete here must actually hold: an event whose source would
    regenerate it is refused rather than removed until the next read."""

    def _install(self, monkeypatch, events, calendar=None):
        import src.main as main
        import src.api.routes.events as events_route

        class FakeEvents:
            # The real service's lock (routes take it around reconcile + save).
            lock = __import__('threading').RLock()

            def __init__(self):
                self.saved = {}

            def reconcile(self, date, fresh, available=None):
                return [dict(e) for e in events]

            def save_events(self, date, evts):
                self.saved[date] = evts

        fake = FakeEvents()
        monkeypatch.setattr(main, "get_events", lambda: fake)
        monkeypatch.setattr(main, "get_calendar", lambda: calendar)

        async def no_sources(date):
            return [], set()

        monkeypatch.setattr(events_route, "_merge_from_sources", no_sources)
        return fake

    @staticmethod
    def _calendar(deleted=True):
        class FakeCalendar:
            is_initialized = True

            def __init__(self):
                self.deleted = []

            async def delete_event(self, event_id):
                self.deleted.append(event_id)
                return deleted

        return FakeCalendar()

    def _delete(self, path):
        from fastapi.testclient import TestClient
        from src.main import app
        return TestClient(app).delete(path)

    _KEEP = {"id": "k1", "name": "Lunch", "source": "manual", "source_ids": {}}

    def test_a_block_you_made_is_removed(self, monkeypatch):
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Water the plants", "source": "manual", "source_ids": {}},
            dict(self._KEEP),
        ])

        r = self._delete("/events/2026-09-15/e1")

        assert r.status_code == 200, r.text
        assert [e["id"] for e in fake.saved["2026-09-15"]] == ["k1"]
        assert r.json()["calendar_sync"]["attempted"] is False

    def test_its_google_entry_goes_too(self, monkeypatch):
        """Removed only from the store, a Google-synced block is merged straight
        back on the next read, so the delete would not hold."""
        calendar = self._calendar()
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Dog walk", "source": "manual",
             "source_ids": {"calendar_id": "g1"}},
            dict(self._KEEP),
        ], calendar=calendar)

        r = self._delete("/events/2026-09-15/e1")

        assert r.status_code == 200, r.text
        assert calendar.deleted == ["g1"]
        assert [e["id"] for e in fake.saved["2026-09-15"]] == ["k1"]
        assert r.json()["calendar_sync"] == {"ok": True, "attempted": True, "event_id": "g1"}

    def test_nothing_is_removed_when_google_refuses(self, monkeypatch):
        calendar = self._calendar(deleted=False)
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Dog walk", "source": "manual",
             "source_ids": {"calendar_id": "g1"}},
        ], calendar=calendar)

        r = self._delete("/events/2026-09-15/e1")

        assert r.status_code == 502
        assert fake.saved == {}

    def test_nothing_is_removed_when_google_is_unreachable(self, monkeypatch):
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Dog walk", "source": "manual",
             "source_ids": {"calendar_id": "g1"}},
        ], calendar=None)

        r = self._delete("/events/2026-09-15/e1")

        assert r.status_code == 503
        assert fake.saved == {}

    def test_a_block_its_source_regenerates_is_refused(self, monkeypatch):
        """A timed checkbox, a scheduled habit or a location visit comes back
        on the next merge; removing the row would be a delete that undoes
        itself."""
        calendar = self._calendar()
        for key in ("note_line", "habit_slug", "visit_id", "transit_id"):
            fake = self._install(monkeypatch, [
                {"id": "e1", "name": "Standup", "source": "merged", "source_ids": {key: "x"}},
            ], calendar=calendar)

            r = self._delete("/events/2026-09-15/e1")

            assert r.status_code == 409, key
            assert fake.saved == {}, key
        assert calendar.deleted == []

    def test_an_event_in_another_calendar_is_refused(self, monkeypatch):
        calendar = self._calendar()
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Standup", "source": "calendar", "calendar": "Work",
             "source_ids": {"calendar_id": "g1"}},
        ], calendar=calendar)

        r = self._delete("/events/2026-09-15/e1")

        assert r.status_code == 409
        assert calendar.deleted == []
        assert fake.saved == {}

    def test_an_unknown_event_is_404(self, monkeypatch):
        self._install(monkeypatch, [dict(self._KEEP)])

        assert self._delete("/events/2026-09-15/nope").status_code == 404

    def test_a_malformed_date_is_rejected_at_the_boundary(self):
        assert self._delete("/events/not-a-date/e1").status_code == 422


class TestSetState:
    """POST /events/{date}/{id}/state — spec §2.3."""

    def _install(self, monkeypatch, events):
        """Stub the events service and the source merge, returning the fake so
        tests can inspect what was saved."""
        import src.main as main
        import src.api.routes.events as events_route

        class FakeEvents:
            # The real service's lock (routes take it around reconcile + save).
            lock = __import__('threading').RLock()

            def __init__(self):
                self.saved = {}

            def get_events(self, date):
                return [dict(e) for e in events]

            def reconcile(self, date, fresh, available=None):
                return [dict(e) for e in events]

            def save_events(self, date, evts):
                self.saved[date] = evts

        fake = FakeEvents()
        monkeypatch.setattr(main, "get_events", lambda: fake)

        async def no_sources(date):
            return [], set()

        monkeypatch.setattr(events_route, "_merge_from_sources", no_sources)
        return fake

    def _client(self):
        from fastapi.testclient import TestClient
        from src.main import app
        return TestClient(app)

    def test_approving_a_calendar_block_stores_approved(self, monkeypatch):
        import src.main as main

        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Standup", "source": "calendar",
             "source_ids": {"calendar_id": "g1"}},
        ])
        # The habit hook (Task 7) calls get_vault() on every approval; this
        # block has no start/end time so it never reaches list_active_habits,
        # but get_vault() itself must resolve to something.
        monkeypatch.setattr(main, "get_vault", lambda: MagicMock())

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "approved"})

        assert r.status_code == 200
        assert r.json()["state"] == "approved"
        assert fake.saved["2026-09-10"][0]["state"] == "approved"

    def test_approving_a_trip_approves_the_stops_drawn_under_it(self, monkeypatch):
        """2026-12-02: one ✓ on the trip settles its stops; another trip and a
        stop you already dismissed are left alone."""
        import src.main as main
        trip = lambda tid, part: {"id": tid, "part": part}
        fake = self._install(monkeypatch, [
            {"id": "t1", "name": "Dog walk", "source": "manual", "proposed": True, "trip": trip("aa", "trip")},
            {"id": "s1", "name": "Dog park", "source": "manual", "proposed": True, "trip": trip("aa", "stop:s1")},
            {"id": "s2", "name": "Kiosk", "source": "manual", "proposed": True, "state": "dismissed",
             "trip": trip("aa", "stop:s2")},
            {"id": "x1", "name": "Other", "source": "manual", "proposed": True, "trip": trip("bb", "stop:s1")},
        ])
        monkeypatch.setattr(main, "get_vault", lambda: MagicMock())
        monkeypatch.setattr(main, "get_calendar", lambda: None)
        approved = []
        fake.save_events = lambda date, evts: approved.extend(
            e["id"] for e in evts if e.get("state") == "approved")

        r = self._client().post("/events/2026-12-02/t1/state", json={"state": "approved"})

        assert r.status_code == 200, r.text
        assert sorted(set(approved)) == ["s1", "t1"]

    # --- a proposal reaches Google only once approved --------------------

    _PROPOSAL = {
        "id": "p1", "name": "Water the plants", "source": "manual",
        "proposed": True, "source_ids": {},
        "start_time": "2026-09-13T17:00:00", "end_time": "2026-09-13T17:10:00",
    }

    @staticmethod
    def _fake_calendar(monkeypatch, gcal_id="gcal_p1"):
        import src.main as main

        class FakeCalendar:
            is_initialized = True

            def __init__(self):
                self.created = []

            async def create_event(self, **kwargs):
                self.created.append(kwargs)
                return gcal_id

        calendar = FakeCalendar()
        monkeypatch.setattr(main, "get_calendar", lambda: calendar)
        return calendar

    @staticmethod
    def _fake_note(monkeypatch):
        import src.main as main
        written = {}

        class FakeVault:
            def read_daily_note(self, date):
                return {"content": "## Notes\n- hi\n"}

            def write_daily_note(self, date, content):
                written["date"] = date
                written["content"] = content

        monkeypatch.setattr(main, "get_vault", lambda: FakeVault())
        return written

    def test_approving_a_proposal_puts_it_on_google_and_in_the_note(self, monkeypatch):
        """A proposal was kept off Google and ## Schedule so a dismissed one
        leaves nothing behind. Approval is the moment it becomes real."""
        fake = self._install(monkeypatch, [dict(self._PROPOSAL)])
        calendar = self._fake_calendar(monkeypatch)
        written = self._fake_note(monkeypatch)

        r = self._client().post("/events/2026-09-13/p1/state", json={"state": "approved"})

        assert r.status_code == 200, r.text
        assert r.json()["calendar_sync"] == {"ok": True, "attempted": True, "event_id": "gcal_p1"}
        assert calendar.created == [{
            "name": "Water the plants", "date": "2026-09-13",
            "start_time": "17:00", "end_time": "17:10",
        }]
        saved = fake.saved["2026-09-13"][0]
        assert saved["state"] == "approved"
        assert saved["source_ids"] == {"calendar_id": "gcal_p1"}
        assert "- 17:00–17:10 Water the plants" in written["content"]

    def test_approving_a_proposal_without_a_calendar_still_approves(self, monkeypatch):
        import src.main as main
        fake = self._install(monkeypatch, [dict(self._PROPOSAL)])
        monkeypatch.setattr(main, "get_calendar", lambda: None)
        written = self._fake_note(monkeypatch)

        r = self._client().post("/events/2026-09-13/p1/state", json={"state": "approved"})

        assert r.status_code == 200, r.text
        assert r.json()["calendar_sync"]["reason"] == "calendar_not_configured"
        assert fake.saved["2026-09-13"][0]["state"] == "approved"
        assert "- 17:00–17:10 Water the plants" in written["content"]

    def test_dismissing_a_proposal_never_reaches_google(self, monkeypatch):
        fake = self._install(monkeypatch, [dict(self._PROPOSAL)])
        calendar = self._fake_calendar(monkeypatch)

        r = self._client().post("/events/2026-09-13/p1/state", json={"state": "dismissed"})

        assert r.status_code == 200
        assert calendar.created == []
        assert fake.saved["2026-09-13"][0]["state"] == "dismissed"

    def test_approving_a_calendar_block_creates_nothing_in_google(self, monkeypatch):
        import src.main as main

        self._install(monkeypatch, [
            {"id": "e1", "name": "Standup", "source": "calendar",
             "source_ids": {"calendar_id": "g1"}},
        ])
        calendar = self._fake_calendar(monkeypatch)
        # The habit hook (Task 7) calls get_vault() on every approval; this
        # block has no start/end time so it never reaches list_active_habits,
        # but get_vault() itself must resolve to something.
        monkeypatch.setattr(main, "get_vault", lambda: MagicMock())

        self._client().post("/events/2026-09-10/e1/state", json={"state": "approved"})

        assert calendar.created == []

    def test_dismissing_a_calendar_block_stores_dismissed(self, monkeypatch):
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Standup", "source": "calendar",
             "source_ids": {"calendar_id": "g1"}},
        ])

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "dismissed"})

        assert r.json()["state"] == "dismissed"
        assert fake.saved["2026-09-10"][0]["state"] == "dismissed"

    def test_dismissing_an_unfired_habit_stores_dismissed_and_does_not_complete_it(
        self, monkeypatch
    ):
        """§2.3's dispatch table: "habit, not fired | ✕ store dismissed".

        Only the `approved` branches ever tick a habit or a checkbox — this
        block has not been ticked (`completed: False`), so `resolve_state`
        derives "pending", not "approved", and dismissing it falls past both
        approve branches and the already-approved check into the bottom
        `save_events` fallback, storing a `state="dismissed"` row keyed to
        the unstable `habit_slug` id. That row-clutter is accepted (spec
        §2.5); what must never happen is dismissing *also* completing the
        habit, which is why the negative assertion is load-bearing here.
        """
        import src.api.routes.events as events_route

        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Dog walk", "source": "habit",
             "source_ids": {"habit_slug": "dog-walk"}, "completed": False,
             "habit": {"name": "Dog walk"}},
        ])

        calls = []

        def spy_complete_habit(*a, **kw):
            calls.append((a, kw))
            raise AssertionError("dismissing an unfired habit must not complete it")

        monkeypatch.setattr(events_route, "complete_habit", spy_complete_habit)

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "dismissed"})

        assert r.status_code == 200
        assert r.json()["state"] == "dismissed"
        assert fake.saved["2026-09-10"][0]["state"] == "dismissed"
        assert calls == []

    def test_dismissing_an_unchecked_timed_checkbox_stores_dismissed_and_does_not_write_the_note(
        self, monkeypatch
    ):
        """§2.3's dispatch table: "checkbox, timed, unchecked | ✕ store
        dismissed". Same shape as the habit case above: the block is not yet
        `completed`, so dismissing it falls into the bottom `save_events`
        fallback and stores a `state="dismissed"` row keyed to the unstable
        `note_line` id, without ever writing the daily note."""
        import src.main as main

        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Visit dentist", "source": "daily-note",
             "source_ids": {"note_line": "abc123"}, "completed": False},
        ])

        class SpyVault:
            def write_daily_note(self, *a, **kw):
                raise AssertionError(
                    "dismissing an unchecked checkbox must not write the note"
                )

        monkeypatch.setattr(main, "get_vault", lambda: SpyVault())

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "dismissed"})

        assert r.status_code == 200
        assert r.json()["state"] == "dismissed"
        assert fake.saved["2026-09-10"][0]["state"] == "dismissed"

    def test_dismissing_never_touches_google(self, monkeypatch):
        """§2.5 and §9: dismissal is local in this ship. cancel and delete are
        deferred, and a dismissal must not quietly become either."""
        import src.main as main

        calls = []
        self._install(monkeypatch, [
            {"id": "e1", "name": "Standup", "source": "calendar",
             "source_ids": {"calendar_id": "g1"}, "calendar_id": "g1"},
        ])

        class LoudCalendar:
            async def delete_event(self, *a, **kw):
                calls.append("delete")

            async def update_event(self, *a, **kw):
                calls.append("update")

        monkeypatch.setattr(main, "get_calendar", lambda: LoudCalendar())

        self._client().post("/events/2026-09-10/e1/state",
                            json={"state": "dismissed"})

        assert calls == []

    def test_approving_an_unfired_habit_ticks_it_and_stores_nothing(self, monkeypatch):
        """Ticking makes `completed` true, so resolve_state derives approved on
        the next merge. Storing a state row as well is the §2.1 stale-row bug,
        because habit_slug ids are not stable."""
        import src.main as main
        import src.api.routes.events as events_route

        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Dog walk", "source": "habit",
             "source_ids": {"habit_slug": "dog-walk"}, "completed": False,
             "habit": {"name": "Dog walk"},
             "start_time": "2026-09-10T19:00", "end_time": "2026-09-10T20:00"},
        ])

        class FakeVault:
            def list_active_habits(self):
                return [{"metadata": {"name": "Dog walk"},
                         "path": "20-habits/dog-walk.md"}]

        monkeypatch.setattr(main, "get_vault", lambda: FakeVault())

        seen = {}

        def fake_complete(vault, path, now=None):
            seen["path"] = path
            seen["now"] = now
            return {"already_completed": False, "name": "Dog walk",
                    "tokens_earned": 5, "new_streak": 13,
                    "date": now.date().isoformat()}

        monkeypatch.setattr(events_route, "complete_habit", fake_complete)

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "approved"})

        assert r.json()["habit"]["tokens_earned"] == 5
        assert r.json()["habit"]["new_streak"] == 13
        assert seen["path"] == "20-habits/dog-walk.md"
        assert fake.saved == {}          # no state row written

    def test_approving_a_habit_block_stamps_the_blocks_date(self, monkeypatch):
        """The reason Task 6 exists. Confirming Monday's block records Monday,
        not today."""
        import src.main as main
        import src.api.routes.events as events_route

        self._install(monkeypatch, [
            {"id": "e1", "name": "Dog walk", "source": "habit",
             "source_ids": {"habit_slug": "dog-walk"}, "completed": False,
             "habit": {"name": "Dog walk"},
             "start_time": "2026-09-07T19:00", "end_time": "2026-09-07T20:00"},
        ])

        class FakeVault:
            def list_active_habits(self):
                return [{"metadata": {"name": "Dog walk"},
                         "path": "20-habits/dog-walk.md"}]

        monkeypatch.setattr(main, "get_vault", lambda: FakeVault())

        seen = {}

        def fake_complete(vault, path, now=None):
            seen["now"] = now
            return {"already_completed": False, "name": "Dog walk",
                    "tokens_earned": 5, "new_streak": 2,
                    "date": now.date().isoformat()}

        monkeypatch.setattr(events_route, "complete_habit", fake_complete)

        self._client().post("/events/2026-09-07/e1/state",
                            json={"state": "approved"})

        assert seen["now"].date().isoformat() == "2026-09-07"

    def test_dismissing_a_ticked_habit_is_refused(self, monkeypatch):
        """§2.4: nothing in this ship unticks a habit. Unreachable from /day,
        so refuse rather than invent a reverse path."""
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Dog walk", "source": "habit",
             "source_ids": {"habit_slug": "dog-walk"}, "completed": True,
             "habit": {"name": "Dog walk"}},
        ])

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "dismissed"})

        assert r.status_code == 409
        assert "untick" in r.json()["detail"].lower()
        assert fake.saved == {}

    def test_approving_an_already_approved_block_is_a_no_op(self, monkeypatch):
        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Dog walk", "source": "manual", "source_ids": {}},
        ])

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "approved"})

        assert r.status_code == 200
        assert r.json()["state"] == "approved"
        assert fake.saved == {}

    def test_unknown_event_is_404(self, monkeypatch):
        self._install(monkeypatch, [])

        r = self._client().post("/events/2026-09-10/nope/state",
                                json={"state": "approved"})

        assert r.status_code == 404

    def test_an_invalid_state_is_rejected(self, monkeypatch):
        self._install(monkeypatch, [
            {"id": "e1", "source": "calendar", "source_ids": {"calendar_id": "g1"}},
        ])

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "suggested"})

        assert r.status_code == 422

    # --- checkbox branch: fix round 1 --------------------------------
    #
    # `daily_set_task_state` can only see and write `## Tasks`, because it
    # re-renders that section wholesale via `render_tasks_section`. But
    # `parse_all_todos` — which is what turns a timed checkbox into a block
    # in the first place — is section-agnostic (Ship 1). These tests pin the
    # route to `set_todo_checked` instead, which edits the matched line
    # in place wherever it lives.

    def test_approving_an_unfired_checkbox_ticks_it_and_stores_nothing(self, monkeypatch):
        """Ticking makes `completed` true, so resolve_state derives approved
        on the next merge — storing a state row too would key an approval to
        an unstable `note_line` id, the same stale-row trap as the habit
        branch."""
        import src.main as main

        fake = self._install(monkeypatch, [
            {"id": "e1", "name": "Visit dentist", "source": "daily-note",
             "source_ids": {"note_line": "abc123"}, "completed": False,
             "start_time": "2026-09-10T14:00", "end_time": "2026-09-10T15:00"},
        ])

        written = {}

        class FakeVault:
            def read_daily_note(self, date):
                return {"content": "## Tasks\n- [ ] Visit dentist\n"}

            def write_daily_note(self, date, content):
                written["date"] = date
                written["content"] = content

        monkeypatch.setattr(main, "get_vault", lambda: FakeVault())

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "approved"})

        assert r.status_code == 200
        assert r.json()["checkbox"] == {"text": "Visit dentist"}
        assert r.json()["habit"] is None
        assert written["content"] == "## Tasks\n- [x] Visit dentist\n"
        assert fake.saved == {}          # no state row written

    def test_approving_a_checkbox_under_a_non_tasks_heading_is_approved(self, monkeypatch):
        """The regression this fix round exists for: a timed checkbox under
        `## Schedule` (or any heading other than `## Tasks`) is exactly the
        block the day view shows, and `daily_set_task_state` cannot reach it
        because it only ever writes back to `## Tasks`."""
        import src.main as main

        self._install(monkeypatch, [
            {"id": "e1", "name": "Standup", "source": "daily-note",
             "source_ids": {"note_line": "xyz789"}, "completed": False,
             "start_time": "2026-09-10T09:00", "end_time": "2026-09-10T09:15"},
        ])

        written = {}

        class FakeVault:
            def read_daily_note(self, date):
                return {"content": "## Schedule\n- [ ] 09:00 — Standup (15m)\n"}

            def write_daily_note(self, date, content):
                written["content"] = content

        monkeypatch.setattr(main, "get_vault", lambda: FakeVault())

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "approved"})

        assert r.status_code == 200
        assert r.json()["checkbox"] == {"text": "Standup"}
        assert written["content"] == "## Schedule\n- [x] 09:00 — Standup (15m)\n"

    def test_approving_a_checkbox_with_no_match_is_404(self, monkeypatch):
        import src.main as main

        self._install(monkeypatch, [
            {"id": "e1", "name": "Ghost task", "source": "daily-note",
             "source_ids": {"note_line": "ghost"}, "completed": False},
        ])

        class FakeVault:
            def read_daily_note(self, date):
                return {"content": "## Tasks\n- [ ] Something else\n"}

        monkeypatch.setattr(main, "get_vault", lambda: FakeVault())

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "approved"})

        assert r.status_code == 404

    def test_approving_an_ambiguous_checkbox_is_409(self, monkeypatch):
        import src.main as main

        self._install(monkeypatch, [
            {"id": "e1", "name": "Walk dog", "source": "daily-note",
             "source_ids": {"note_line": "dup"}, "completed": False},
        ])

        class FakeVault:
            def read_daily_note(self, date):
                return {"content": (
                    "## Tasks\n- [ ] Walk dog in the park\n"
                    "- [ ] Walk dog to the vet\n"
                )}

        monkeypatch.setattr(main, "get_vault", lambda: FakeVault())

        r = self._client().post("/events/2026-09-10/e1/state",
                                json={"state": "approved"})

        assert r.status_code == 409


class TestPatchPinning:
    """PATCH /events/{date}/{event_id} — Ship 4 follow-up: an edit made
    through this route must survive the next reconcile, not silently
    revert. `USER_SETTABLE_FIELDS` bounds what `user_set` may hold."""

    def test_patch_pins_the_fields_it_changes(self, monkeypatch, tmp_path):
        """A rename through PATCH must survive the next merge. Ship 4 built
        user_set for this and wired it only into the agent's update_event."""
        from fastapi.testclient import TestClient
        from src.main import app
        from src.services.events_service import EventsService
        import src.main as main

        svc = EventsService(tmp_path / "events")
        svc.save_events("2026-09-10", [{
            "id": "e1", "name": "Standup", "source": "calendar",
            "source_ids": {"calendar_id": "g1"},
            "start_time": "2026-09-10T09:00", "end_time": "2026-09-10T10:00",
        }])
        monkeypatch.setattr(main, "get_events", lambda: svc)

        r = TestClient(app).patch("/events/2026-09-10/e1",
                                  json={"name": "Sprint planning"})

        assert r.status_code == 200
        stored = svc.get_events("2026-09-10")[0]
        assert stored["name"] == "Sprint planning"
        assert stored["user_set"]["name"] == "Sprint planning"

        # And it survives a merge that says otherwise — which is the whole point.
        fresh = [{
            "id": "whatever", "name": "Standup", "source": "calendar",
            "source_ids": {"calendar_id": "g1"},
            "start_time": "2026-09-10T09:00", "end_time": "2026-09-10T10:00",
        }]
        reconciled = svc.reconcile("2026-09-10", fresh, {"calendar"})
        assert reconciled[0]["name"] == "Sprint planning"

    def test_patch_moves_a_blocks_times(self, monkeypatch, tmp_path):
        """The /day edit view's Save sends start_time/end_time. The body model
        had no such fields, so pydantic dropped them, the route saved the
        event unchanged and returned 200 — and the bot said "✓ Saved"."""
        from fastapi.testclient import TestClient
        from src.main import app
        from src.services.events_service import EventsService
        import src.main as main

        svc = EventsService(tmp_path / "events")
        svc.save_events("2026-09-13", [{
            "id": "e1", "name": "Lunch", "source": "manual",
            "source_ids": {"calendar_id": "g1"},
            "start_time": "2026-09-13T12:30", "end_time": "2026-09-13T13:00",
            "duration_minutes": 30,
        }])
        monkeypatch.setattr(main, "get_events", lambda: svc)

        r = TestClient(app).patch("/events/2026-09-13/e1", json={
            "start_time": "2026-09-13T12:45", "end_time": "2026-09-13T13:30",
        })

        assert r.status_code == 200, r.text
        stored = svc.get_events("2026-09-13")[0]
        assert stored["start_time"] == "2026-09-13T12:45"
        assert stored["end_time"] == "2026-09-13T13:30"
        assert stored["duration_minutes"] == 45
        assert stored["user_set"]["start_time"] == "2026-09-13T12:45"
        assert stored["user_set"]["end_time"] == "2026-09-13T13:30"

    def test_patch_rejects_a_field_it_cannot_apply(self, monkeypatch, tmp_path):
        """A field the route does not know must be a 422, not a silent 200.
        Dropping unknown keys is how the time edit reported success for months."""
        from fastapi.testclient import TestClient
        from src.main import app
        from src.services.events_service import EventsService
        import src.main as main

        svc = EventsService(tmp_path / "events")
        svc.save_events("2026-09-13", [{"id": "e1", "name": "Lunch", "source": "manual"}])
        monkeypatch.setattr(main, "get_events", lambda: svc)

        r = TestClient(app).patch("/events/2026-09-13/e1", json={"starts": "12:45"})

        assert r.status_code == 422

    @staticmethod
    def _patch_with_calendar(monkeypatch, tmp_path, event, body):
        from fastapi.testclient import TestClient
        from src.main import app
        from src.services.events_service import EventsService
        import src.main as main

        class FakeCalendar:
            is_initialized = True

            def __init__(self):
                self.updated = []

            async def update_event(self, **kwargs):
                self.updated.append(kwargs)
                return True

        svc = EventsService(tmp_path / "events")
        svc.save_events("2026-09-13", [event])
        calendar = FakeCalendar()
        monkeypatch.setattr(main, "get_events", lambda: svc)
        monkeypatch.setattr(main, "get_calendar", lambda: calendar)
        r = TestClient(app).patch("/events/2026-09-13/e1", json=body)
        return r, calendar

    def test_patch_pushes_a_time_edit_to_google(self, monkeypatch, tmp_path):
        """✎ on a block already in Google changed only Mazkir's copy, so the
        calendar kept the old times while /day showed the new ones."""
        r, calendar = self._patch_with_calendar(monkeypatch, tmp_path, {
            "id": "e1", "name": "Lunch", "source": "manual",
            "source_ids": {"calendar_id": "g1"},
            "start_time": "2026-09-13T12:30", "end_time": "2026-09-13T13:00",
        }, {"start_time": "2026-09-13T12:45", "end_time": "2026-09-13T13:30"})

        assert r.status_code == 200, r.text
        # Google's dateTime is RFC 3339, which the bot's HH:MM form is not.
        assert calendar.updated == [{
            "event_id": "g1", "name": "Lunch",
            "start_time": "2026-09-13T12:45:00", "end_time": "2026-09-13T13:30:00",
        }]
        assert r.json()["calendar_sync"] == {"ok": True, "attempted": True, "event_id": "g1"}

    def test_patch_leaves_another_calendars_event_alone(self, monkeypatch, tmp_path):
        r, calendar = self._patch_with_calendar(monkeypatch, tmp_path, {
            "id": "e1", "name": "Standup", "source": "calendar", "calendar": "Work",
            "source_ids": {"calendar_id": "g1"},
            "start_time": "2026-09-13T09:00", "end_time": "2026-09-13T09:30",
        }, {"start_time": "2026-09-13T09:05"})

        assert calendar.updated == []
        assert r.json()["calendar_sync"]["reason"] == "not_in_mazkir_calendar"

    def test_patch_of_a_block_not_in_google_calls_nothing(self, monkeypatch, tmp_path):
        r, calendar = self._patch_with_calendar(monkeypatch, tmp_path, {
            "id": "e1", "name": "Water the plants", "source": "manual", "proposed": True,
            "source_ids": {},
            "start_time": "2026-09-13T17:00", "end_time": "2026-09-13T17:10",
        }, {"start_time": "2026-09-13T17:30", "end_time": "2026-09-13T17:40"})

        assert r.status_code == 200, r.text
        assert calendar.updated == []

    def test_patch_does_not_pin_photos(self, monkeypatch, tmp_path):
        """Only the five USER_SETTABLE_FIELDS are pinnable. photos and assets
        are preserved by other means, and a stray key in user_set would
        become a way to rewrite reconciliation's own bookkeeping."""
        from fastapi.testclient import TestClient
        from src.main import app
        from src.services.events_service import EventsService
        import src.main as main

        svc = EventsService(tmp_path / "events")
        svc.save_events("2026-09-10", [{
            "id": "e1", "name": "Standup", "source": "calendar",
            "source_ids": {"calendar_id": "g1"},
        }])
        monkeypatch.setattr(main, "get_events", lambda: svc)

        TestClient(app).patch("/events/2026-09-10/e1",
                              json={"photos": [{"path": "a.jpg"}]})

        stored = svc.get_events("2026-09-10")[0]
        assert stored["photos"] == [{"path": "a.jpg"}]
        assert "photos" not in stored.get("user_set", {})

    def test_patch_rejects_a_malformed_date(self):
        """422 at the boundary — not a 500, and not a filesystem touch. The date
        reaches EventsService._file_path, which builds events_path / f"{date}.json"."""
        from fastapi.testclient import TestClient
        from src.main import app

        r = TestClient(app).patch("/events/not-a-date/e1",
                                  json={"name": "Sprint planning"})

        assert r.status_code == 422

    def test_set_state_rejects_a_malformed_date(self):
        """422 at the boundary — not a 500, and not a filesystem touch. The date
        reaches EventsService._file_path, which builds events_path / f"{date}.json"."""
        from fastapi.testclient import TestClient
        from src.main import app

        r = TestClient(app).post("/events/not-a-date/e1/state",
                                 json={"state": "approved"})

        assert r.status_code == 422
