"""Loading cards into every turn (memory cards, step 1, task 7)."""
from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock

import pytest

from src.services.agent_service import AgentService
from src.services.cards.context import card_section, render_card, triggered_cards
from src.services.cards.facts import CardFacts
from src.services.cards.index import CardIndex
from src.services.events_service import EventsService
from src.services.memory_service import ConversationContext
from src.services.vault_service import VaultService

NOW = dt.datetime(2026, 12, 16, 22, 30)      # a Wednesday
TODAY = NOW.date()


@pytest.fixture
def vault(tmp_path):
    (tmp_path / "AGENTS.md").write_text("# agents")
    return VaultService(tmp_path, "Asia/Jerusalem")


@pytest.fixture
def index(vault):
    return CardIndex(vault.vault_path)


@pytest.fixture
def events(tmp_path):
    return EventsService(tmp_path / "events")


def seed(vault, rel, meta, body=""):
    vault.write_file(f"20-cards/{rel}", dict(meta), body)


def card_meta(category, name, **extra):
    return {"type": "card", "category": category, "name": name, "status": "active", **extra}


def names(cards):
    return [c.name for c in cards]


def test_mention_and_reply_block_and_usually_window(vault, index, events):
    seed(vault, "people/Dani.md", card_meta("person", "Dani"))
    seed(vault, "activities/Gym.md", card_meta("activity", "Gym"))
    seed(vault, "activities/Night shift.md", card_meta(
        "activity", "Night shift", usually={"days": ["wed"], "time": "22:00-23:30"}))
    seed(vault, "activities/Reading.md", card_meta("activity", "Reading"))
    seed(vault, "activities/Choir.md", card_meta(
        "activity", "Choir", usually={"days": ["thu"], "time": "22:00-23:30"}))
    seed(vault, "activities/Chess.md", card_meta(
        "activity", "Chess", usually={"days": ["wed"], "time": "08:00-09:00"}))
    events.save_events("2026-12-15", [{"id": "blk1", "name": "Lift", "card": "[[Gym]]",
                                       "start_time": "2026-12-15T07:00:00",
                                       "end_time": "2026-12-15T08:00:00"}])

    found = triggered_cards(
        index, events, text="coffee with Dani",
        reply_text="[That message is the edit view of block event_id blk1 on 2026-12-15. Save it.]",
        now=NOW)

    # mention, then reply block, then usually window. Wrong weekday, wrong hour, no trigger: absent.
    assert names(found) == ["Dani", "Gym", "Night shift"]


def test_reply_text_mention_comes_after_text_mention(vault, index, events):
    seed(vault, "people/Dani.md", card_meta("person", "Dani"))
    seed(vault, "people/Avi.md", card_meta("person", "Avi"))
    found = triggered_cards(index, events, text="saw Avi", reply_text="that was Dani", now=NOW)
    assert names(found) == ["Avi", "Dani"]


def test_usually_window_wraps_midnight_and_uses_the_day_it_opened(vault, index, events):
    seed(vault, "activities/Night shift.md", card_meta(
        "activity", "Night shift", usually={"days": ["tue"], "time": "22:00-06:00"}))
    # Wednesday 02:00 is inside Tuesday's window.
    assert names(triggered_cards(index, events, text="", reply_text=None,
                                 now=dt.datetime(2026, 12, 16, 2, 0))) == ["Night shift"]
    # Wednesday 23:00 is Wednesday's window, which Tuesday's card does not claim.
    assert triggered_cards(index, events, text="", reply_text=None,
                           now=dt.datetime(2026, 12, 16, 23, 0)) == []


def test_malformed_usually_never_triggers_or_raises(vault, index, events):
    seed(vault, "activities/A.md", card_meta("activity", "Aaa", usually="evenings"))
    seed(vault, "activities/B.md", card_meta("activity", "Bbb", usually={"days": "wed", "time": "late"}))
    seed(vault, "activities/C.md", card_meta("activity", "Ccc", usually={"days": ["wed"], "time": "25:00-26:00"}))
    assert triggered_cards(index, events, text="", reply_text=None, now=NOW) == []


def test_paused_card_does_not_trigger_by_window(vault, index, events):
    seed(vault, "activities/Choir.md", {**card_meta("activity", "Choir", usually={"days": ["wed"], "time": "22:00-23:30"}),
                                        "status": "paused"})
    assert triggered_cards(index, events, text="", reply_text=None, now=NOW) == []


def test_reply_block_with_unknown_block_or_failing_events_is_skipped(vault, index):
    seed(vault, "activities/Gym.md", card_meta("activity", "Gym"))
    note = "event_id nope on 2026-12-15."
    assert triggered_cards(index, EventsService(vault.vault_path / "e"), text="", reply_text=note, now=NOW) == []
    boom = MagicMock()
    boom.get_events.side_effect = RuntimeError("down")
    assert triggered_cards(index, boom, text="", reply_text=note, now=NOW) == []


def test_cap_and_dedupe(vault, index, events):
    for n in ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf"):
        seed(vault, f"people/{n}.md", card_meta("person", n))
    text = "Alpha Bravo Charlie Delta Echo Foxtrot Golf"
    found = triggered_cards(index, events, text=text, reply_text=None, now=NOW)
    assert names(found) == ["Alpha", "Bravo", "Charlie", "Delta", "Echo"]
    assert len(triggered_cards(index, events, text=text, reply_text=None, now=NOW, limit=2)) == 2

    twice = triggered_cards(index, events, text="Alpha and Bravo", reply_text="Bravo and Alpha", now=NOW)
    assert names(twice) == ["Alpha", "Bravo"]


def test_render_marks_guesses_and_cuts_body(vault, index):
    seed(vault, "activities/Band.md", card_meta("activity", "Band"))
    seed(vault, "people/Dani.md", card_meta("person", "Dani", relation="drummer"))
    seed(vault, "activities/Concert.md", card_meta(
        "activity", "Concert", tags=["task"], belongs_to="[[Band]]"))
    seed(vault, "activities/Soundcheck.md", card_meta(
        "activity", "Soundcheck", tags=["task"], belongs_to="[[Band]]"))
    seed(vault, "activities/Old.md", {**card_meta("activity", "Old gig", tags=["task"], belongs_to="[[Band]]"),
                                      "status": "done"})
    seed(vault, "activities/Rehearsal.md", card_meta(
        "activity", "Rehearsal", belongs_to="[[Band]]", place="[[Studio]]", frequency="weekly",
        aliases=["Practice"], inferred=["frequency", "place"],
        usually={"days": ["wed"], "time": "20:00-22:00"}), "x" * 900)
    seed(vault, "activities/Jam.md", {**card_meta("activity", "Jam"), "with": "[[Rehearsal]]"})
    card = index.get("Rehearsal")
    facts = CardFacts(last_seen="2026-12-10", next_plans=("2026-12-17", "2026-12-24 (unsure)"),
                      open_todos=("Book the room",), time_spent_30d_min=240)

    text = render_card(card, index, facts)
    lines = text.split("\n")

    assert lines[0] == "### Rehearsal (activity)"
    assert "frequency: weekly" in lines
    assert "status: active" in lines
    assert "linked from: with ← Jam" in lines
    assert "aliases: Practice" in lines
    assert any(line.startswith("usually: ") and "wed" in line and "20:00-22:00" in line for line in lines)
    assert not any(line.startswith(("type:", "name:", "category:", "created:", "updated:", "inferred:"))
                   for line in lines)
    assert "guessed by Mazkir: frequency, place" in lines
    assert "belongs to: Band · activity" in lines
    assert "last seen: 2026-12-10" in lines
    assert "next plans: 2026-12-17, 2026-12-24 (unsure)" in lines
    assert "open todos: Book the room" in lines
    assert "time spent, last 30 days: 240 min" in lines
    body = lines[-1]
    assert body == "x" * 800 + " …"

    band = render_card(index.get("Band"), index, CardFacts(None, (), (), 0))
    assert "open tasks here: Concert, Soundcheck" in band          # the done task is not open
    assert "last seen" not in band and "next plans" not in band and "time spent" not in band
    assert "guessed by Mazkir" not in band and "belongs to" not in band
    assert "linked from: belongs_to ← Concert" in band

    short = render_card(index.get("Dani"), index, CardFacts(None, (), (), 0))
    assert sorted(short.split("\n")) == ["### Dani (person)", "relation: drummer", "status: active"]


def test_section_joins_cards_and_derives_facts_from_one_ledger_scan(vault, index, events):
    seed(vault, "people/Dani.md", card_meta("person", "Dani"))
    seed(vault, "activities/Gym.md", card_meta("activity", "Gym"))
    seed(vault, "activities/Reading.md", card_meta("activity", "Reading"))
    events.save_events("2026-12-14", [
        {"id": "g", "name": "Lift", "card": "[[Gym]]", "source": "manual",
         "start_time": "2026-12-14T07:00:00", "end_time": "2026-12-14T08:00:00"},
        {"id": "r", "name": "Read", "card": "[[Reading]]", "source": "manual",
         "start_time": "2026-12-14T09:00:00", "end_time": "2026-12-14T09:30:00"}])
    spy = MagicMock(wraps=events)

    section = card_section(index, spy, vault, text="Dani, Gym and Reading", reply_text=None, now=NOW)

    assert section.count("### ") == 3
    assert "\n\n### Gym (activity)" in section
    assert "last seen: 2026-12-14" in section
    assert "time spent, last 30 days: 60 min" in section
    assert "time spent, last 30 days: 30 min" in section
    # 121 days in the window, each read once however many cards load.
    assert spy.get_events.call_count == 121


def test_section_is_empty_when_nothing_triggers(vault, index, events):
    seed(vault, "people/Dani.md", card_meta("person", "Dani"))
    assert card_section(index, events, vault, text="hello", reply_text=None, now=NOW) == ""


def test_section_failure_is_silent(vault, index, caplog):
    seed(vault, "people/Dani.md", card_meta("person", "Dani"))
    boom = MagicMock()
    boom.get_events.side_effect = RuntimeError("down")
    section = card_section(index, boom, vault, text="Dani", reply_text=None, now=NOW)
    assert section.startswith("### Dani (person)")          # the card, without facts
    assert "last seen" not in section

    broken = MagicMock()
    broken.mentioned_in.side_effect = RuntimeError("index fell over")
    assert card_section(broken, boom, vault, text="Dani", reply_text=None, now=NOW) == ""


# -- prompt wiring -------------------------------------------------------------


def make_agent(tmp_path, cards):
    memory = MagicMock()
    memory.assemble_context.return_value = ConversationContext(
        messages=[], summary="", vault_snapshot="No data.", knowledge="")
    vault = MagicMock()
    vault.vault_path = tmp_path
    vault.tz = dt.timezone.utc
    vault.read_daily_note.return_value = {"content": ""}
    events = MagicMock()
    events.get_events.return_value = []
    return AgentService(claude=MagicMock(), vault=vault, memory=memory, calendar=MagicMock(),
                        events=events, media_path=tmp_path / "media", cards=cards)


def test_empty_index_gives_no_prompt_sections(tmp_path):
    for cards in (None, CardIndex(tmp_path)):
        agent = make_agent(tmp_path, cards)
        assert "## Memory cards" not in agent._build_static_prefix()
        system = agent._build_system_prompt(ConversationContext([], "", "No data.", ""))
        assert "## Memory cards" not in system
        assert "Memory cards loaded" not in system


def test_prompt_sections_when_cards_exist(vault, tmp_path):
    seed(vault, "people/Dani.md", card_meta("person", "Dani", aliases=["Danny"]))
    agent = make_agent(tmp_path, CardIndex(vault.vault_path))
    prefix = agent._build_static_prefix()
    assert "## Memory cards\nCards are what Mazkir remembers about the owner." in prefix
    assert "Use read_card for a card not loaded below, create_card or update_card" in prefix
    assert "Dani (Danny) · person" in prefix.split("## Memory cards", 1)[1]

    ctx = ConversationContext([], "", "No data.", "", cards="### Dani (person)")
    system = agent._build_system_prompt(ctx)
    assert "## Memory cards loaded for this message\n### Dani (person)" in system


def test_turn_loads_cards_chosen_by_code_into_the_system_prompt(vault, tmp_path):
    seed(vault, "people/Dani.md", card_meta("person", "Dani", relation="drummer"))
    agent = make_agent(tmp_path, CardIndex(vault.vault_path))
    agent.vault.tz = dt.timezone.utc
    seen = {}

    def fake_run(chat_id, log_text, messages, system, **kw):
        seen["system"] = system
        return "ok"

    agent._run_agent_turn = fake_run
    agent._handle_message_inner("lunch with Dani", 1, None, None, None)
    assert "## Memory cards loaded for this message" in seen["system"]
    assert "### Dani (person)" in seen["system"]
    assert "relation: drummer" in seen["system"]

    agent._handle_message_inner("hello", 1, None, None, None)
    assert "Memory cards loaded" not in seen["system"]


def test_at_place_loads_place_and_its_activities(vault, index, events):
    seed(vault, "people/Dani.md", card_meta("person", "Dani"))
    seed(vault, "places/Sports club.md", card_meta("place", "Sports club", place_id="sports-club"))
    seed(vault, "activities/Sauna.md", card_meta("activity", "Sauna", place="[[Sports club]]", **{"with": ["[[Dani]]"]}))
    seed(vault, "activities/Reading.md", card_meta("activity", "Reading"))
    seed(vault, "activities/Old swim.md", {**card_meta("activity", "Old swim", place="[[Sports club]]"), "status": "done"})
    found = triggered_cards(index, events, text="", reply_text=None, now=NOW, at_place="Sports club")
    assert names(found) == ["Sports club", "Sauna"]
    # after a mention, within the cap
    found = triggered_cards(index, events, text="Dani", reply_text=None, now=NOW, at_place="sports CLUB")
    assert names(found) == ["Dani", "Sports club", "Sauna"]
    assert names(triggered_cards(index, events, text="", reply_text=None, now=NOW, at_place="Sports club", limit=1)) == ["Sports club"]


def test_at_place_unknown_or_none_loads_nothing_extra(vault, index, events):
    seed(vault, "places/Sports club.md", card_meta("place", "Sports club", place_id="sports-club"))
    seed(vault, "activities/Sauna.md", card_meta("activity", "Sauna", place="[[Sports club]]"))
    seed(vault, "activities/Reading.md", card_meta("activity", "Reading"))
    assert triggered_cards(index, events, text="", reply_text=None, now=NOW, at_place=None) == []
    assert triggered_cards(index, events, text="", reply_text=None, now=NOW, at_place="Nowhere") == []
    # a name that belongs to an activity is not a place
    assert triggered_cards(index, events, text="", reply_text=None, now=NOW, at_place="Sauna") == []


def _turn_system(vault, tmp_path, monkeypatch, where):
    seed(vault, "places/Sports club.md", card_meta("place", "Sports club", place_id="sports-club"))
    agent = make_agent(tmp_path, CardIndex(vault.vault_path))
    seen = {}
    agent._run_agent_turn = lambda chat_id, log_text, messages, system, **kw: seen.setdefault("system", system)
    monkeypatch.setattr("src.services.location.runtime.get_runtime", lambda: object())
    monkeypatch.setattr("src.services.location.now.where_now", where)
    agent._handle_message_inner("hello", 1, None, None, None)
    return seen["system"]


def test_turn_at_a_known_place_loads_its_card(vault, tmp_path, monkeypatch):
    system = _turn_system(vault, tmp_path, monkeypatch,
                          lambda rt, chat: {"where": "trip", "at_stop": {"id": "s1", "place": "Sports club"}})
    assert "### Sports club (place)" in system


def test_a_failing_location_lookup_never_fails_the_turn(vault, tmp_path, monkeypatch):
    def boom(rt, chat):
        raise RuntimeError("down")

    system = _turn_system(vault, tmp_path, monkeypatch, boom)
    assert "Memory cards loaded" not in system
