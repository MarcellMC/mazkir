"""Card facts and the `card:` link on ledger blocks (memory cards, step 1, task 5)."""
from __future__ import annotations

import datetime as dt

import pytest

from src.services.cards.facts import CardFacts, block_card, card_facts, card_ref, linked_block_count
from src.services.cards.index import CardIndex
from src.services.events_service import EventsService
from src.services.vault_service import VaultService

TODAY = dt.date(2026, 12, 16)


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


def activity(name, **extra):
    return {"type": "card", "category": "activity", "name": name, "status": "active", **extra}


def day(offset):
    return (TODAY + dt.timedelta(days=offset)).isoformat()


def blk(id, date, start, end, card="[[Work with Dani]]", **extra):
    b = {"id": id, "name": "Working", "start_time": f"{date}T{start}:00" if start else None,
         "end_time": f"{date}T{end}:00" if end else None, "source": "manual", "card": card}
    b.update(extra)
    return b


def put(events, date, *blocks):
    events.save_events(date, list(blocks))


def test_card_ref_resolves_name_or_alias_and_skips_unknown(vault, index):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani", aliases=["Dani sessions"]))
    assert card_ref(index, "dani sessions") == "[[Work with Dani]]"
    assert card_ref(index, "nothing", "Work with Dani") == "[[Work with Dani]]"
    assert card_ref(index, None, "", "nothing") is None
    assert card_ref(None, "Work with Dani") is None


def test_card_ref_ignores_an_ambiguous_alias(vault, index):
    seed(vault, "activities/A.md", activity("A", aliases=["Shared"]))
    seed(vault, "activities/B.md", activity("B", aliases=["Shared"]))
    assert card_ref(index, "Shared") is None


def test_renamed_card_still_owns_old_links(vault, index):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani", aliases=["Old"]))
    card = index.get("Work with Dani")
    assert block_card(index, {"card": "[[Old]]"}) == card
    assert block_card(index, {"card": "[[Work with Dani]]"}) == card
    assert block_card(index, {"card": "[[Gone]]"}) is None
    assert block_card(index, {"card": None}) is None
    assert block_card(index, {}) is None
    assert block_card(None, {"card": "[[Old]]"}) is None


def test_facts_last_seen_next_plans_and_todos(vault, index, events):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani", aliases=["Dani sessions"]))
    seed(vault, "activities/Other.md", activity("Other"))
    card = index.get("Work with Dani")
    put(events, day(-3),
        blk("old", day(-3), "10:00", "11:00"),
        blk("older", day(-3), "09:00", "09:30", card="[[Dani sessions]]"),
        blk("dis", day(-3), "12:00", "14:00", state="dismissed"),
        blk("other", day(-3), "15:00", "16:00", card="[[Other]]"))
    put(events, day(-1), blk("promise", day(-1), "10:00", "11:00", intent="plan"))
    put(events, day(0),
        blk("now", day(0), "08:00", "09:30"),
        blk("plan", day(0), "20:00", "21:00", intent="plan"))
    put(events, day(2), blk("p1", day(2), "10:00", "11:00", proposed=True),
        blk("p1b", day(2), "15:00", "16:00", intent="plan"))
    put(events, day(5), blk("p2", day(5), "10:00", "11:00", intent="plan", name="Dani, unsure"))
    put(events, day(6), blk("p3", day(6), "10:00", "11:00", intent="plan", note="unsure about it"))
    put(events, day(7), blk("p4", day(7), "10:00", "11:00", intent="plan"),
        blk("dp", day(7), "12:00", "13:00", intent="plan", state="dismissed"))
    put(events, day(8), blk("p5", day(8), "10:00", "11:00", intent="plan"))
    put(events, day(9), blk("p6", day(9), "10:00", "11:00", intent="plan"))
    put(events, day(70), blk("far", day(70), "10:00", "11:00", intent="plan"))

    vault.write_daily_note(day(-1), "## Tasks\n- [ ] Send [[Work with Dani]] the invoice\n"
                                    "- [x] Done [[Work with Dani]] thing\n- [ ] Unrelated\n")
    vault.write_daily_note(day(-5), "## Notes\n- [ ] Ask about [[Dani sessions]]\n")
    vault.write_daily_note(day(-20), "- [ ] Too old [[Work with Dani]]\n")

    facts = card_facts(card, index, events, vault, TODAY)

    assert isinstance(facts, CardFacts)
    assert facts.last_seen == day(0)
    assert facts.next_plans == (day(0), day(2), day(5) + " (unsure)", day(6) + " (unsure)", day(7))
    assert facts.open_todos == ("Send [[Work with Dani]] the invoice", "Ask about [[Dani sessions]]")
    # 60 + 90 + 30 (today) minutes; the 2 h dismissed block, the plans and the other card's do not count
    assert facts.time_spent_30d_min == 60 + 30 + 90


def test_facts_time_spent_window_and_incomplete_blocks(vault, index, events):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani"))
    card = index.get("Work with Dani")
    put(events, day(-30), blk("edge", day(-30), "10:00", "11:00"))   # 31st day back
    put(events, day(-29), blk("in", day(-29), "10:00", "10:45"),
        blk("open", day(-29), "12:00", None))
    facts = card_facts(card, index, events, vault, TODAY)
    assert facts.time_spent_30d_min == 45
    assert facts.last_seen == day(-29)


def test_facts_with_no_ledger_and_no_notes(vault, index, events):
    seed(vault, "activities/Quiet.md", activity("Quiet"))
    facts = card_facts(index.get("Quiet"), index, events, vault, TODAY)
    assert facts == CardFacts(last_seen=None, next_plans=(), open_todos=(), time_spent_30d_min=0)
    assert card_facts(index.get("Quiet"), index, None, None, TODAY) == facts


def test_linked_block_count_counts_every_state_in_the_window(vault, index, events):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani"))
    card = index.get("Work with Dani")
    put(events, day(-1), blk("a", day(-1), "10:00", "11:00"),
        blk("b", day(-1), "12:00", "13:00", state="dismissed"))
    put(events, day(3), blk("c", day(3), "10:00", "11:00", intent="plan"))
    put(events, day(61), blk("d", day(61), "10:00", "11:00"))
    assert linked_block_count(card, index, events, TODAY) == 3


def test_a_confirmed_past_plan_counts_as_seen_and_as_time_spent(vault, index, events):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani"))
    card = index.get("Work with Dani")
    put(events, day(-6),
        blk("done", day(-6), "10:00", "11:00", intent="plan", state="approved"))
    put(events, day(-4),
        blk("unconfirmed", day(-4), "10:00", "12:00", intent="plan"))
    facts = card_facts(card, index, events, vault, TODAY)
    assert facts.last_seen == day(-6)
    assert facts.time_spent_30d_min == 60
    assert facts.next_plans == ()


def test_an_approved_proposed_block_in_the_past_counts_but_a_pending_one_does_not(vault, index, events):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani"))
    card = index.get("Work with Dani")
    put(events, day(-5), blk("ok", day(-5), "10:00", "10:30", proposed=True, state="approved"))
    put(events, day(-2), blk("pending", day(-2), "10:00", "12:00", proposed=True))
    facts = card_facts(card, index, events, vault, TODAY)
    assert facts.last_seen == day(-5)
    assert facts.time_spent_30d_min == 30


def test_a_plan_ahead_stays_a_plan_even_when_approved(vault, index, events):
    seed(vault, "activities/Work with Dani.md", activity("Work with Dani"))
    card = index.get("Work with Dani")
    put(events, day(3), blk("ahead", day(3), "10:00", "11:00", proposed=True, state="approved"),
        blk("ahead2", day(3), "12:00", "13:00", intent="plan", state="approved"))
    facts = card_facts(card, index, events, vault, TODAY)
    assert facts.next_plans == (day(3),)
    assert facts.last_seen is None and facts.time_spent_30d_min == 0
