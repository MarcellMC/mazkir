"""Which cards load into a turn, and how they read in the prompt.

Code chooses the cards (spec §11): names in the message or in the message
replied to, the block an edit-view reply is about, and an activity whose
`usually` window is open now. The model never picks one here.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
from typing import Any

from src.services.cards.facts import CardFacts, block_card, card_facts, scan_ledger
from src.services.cards.index import CardIndex
from src.services.cards.model import Card

logger = logging.getLogger(__name__)

MAX_CARDS = 5
BODY_CHARS = 800
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_BLOCK_NOTE = re.compile(r"event_id (\S+) on (\d{4}-\d{2}-\d{2})")
_WINDOW = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")
_HIDDEN_FIELDS = frozenset({"type", "name", "category", "created", "updated", "inferred"})


def _window_open(usually: Any, now: dt.datetime) -> bool:
    """`usually.days` holds the weekday the window opened on and `usually.time` contains `now`."""
    if not isinstance(usually, dict):
        return False
    days = usually.get("days")
    window = _WINDOW.match(str(usually.get("time") or ""))
    if not isinstance(days, list) or not window:
        return False
    sh, sm, eh, em = (int(g) for g in window.groups())
    if sh > 23 or eh > 23 or sm > 59 or em > 59:
        return False
    start, end = dt.time(sh, sm), dt.time(eh, em)
    days = {str(d).strip().casefold() for d in days}
    here = now.time().replace(second=0, microsecond=0)
    today = _WEEKDAYS[now.weekday()]
    if start <= end:
        return today in days and start <= here <= end
    # Past midnight: the window belongs to the day it opened.
    if here >= start:
        return today in days
    if here <= end:
        return _WEEKDAYS[(now.weekday() - 1) % 7] in days
    return False


def _reply_block_card(index: CardIndex, events: Any, reply_text: str | None) -> Card | None:
    m = _BLOCK_NOTE.search(reply_text or "")
    if not m or events is None:
        return None
    event_id, date = m.groups()
    try:
        blocks = events.get_events(date)
    except Exception:
        logger.warning("could not read events for %s", date, exc_info=True)
        return None
    for block in blocks if isinstance(blocks, list) else []:
        if isinstance(block, dict) and block.get("id") == event_id:
            return block_card(index, block)
    return None


def _place_cards_here(index: CardIndex, at_place: str | None) -> list[Card]:
    """The place card named `at_place`, then the active activities linked to it by `place`."""
    if not at_place:
        return []
    place = next((c for c in index.candidates(at_place) if c.category == "place" and c.status in ("active", "paused")), None)
    if place is None:
        return []
    return [place] + [
        c for field, c in index.linked_from(place.name)
        if field == "place" and c.category == "activity" and c.status == "active"
    ]


def triggered_cards(
    index: CardIndex, events: Any, *, text: str, reply_text: str | None,
    now: dt.datetime, limit: int = MAX_CARDS, at_place: str | None = None,
) -> list[Card]:
    found: list[Card] = []
    seen: set[str] = set()

    def add(cards: list[Card]) -> None:
        for card in cards:
            if card.path not in seen and len(found) < limit:
                seen.add(card.path)
                found.append(card)

    add(index.mentioned_in(text))
    add(index.mentioned_in(reply_text or ""))
    block = _reply_block_card(index, events, reply_text)
    if block is not None:
        add([block])
    add(_place_cards_here(index, at_place))
    add([
        c for c in index.all()
        if c.category == "activity" and c.status == "active" and _window_open(c.meta.get("usually"), now)
    ])
    return found


def _field_text(value: Any) -> str:
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return ", ".join(_field_text(v) for v in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def render_card(card: Card, index: CardIndex, facts: CardFacts) -> str:
    lines = [f"### {card.name} ({card.category})"]
    for key, value in card.meta.items():
        if key in _HIDDEN_FIELDS or value is None or value == [] or value == {}:
            continue
        lines.append(f"{key}: {_field_text(value)}")
    inferred = card.meta.get("inferred") or []
    if inferred:
        lines.append(f"guessed by Mazkir: {', '.join(str(f) for f in inferred)}")
    for target in card.links.get("belongs_to", ()):
        parent = index.get(target)
        if parent is not None:
            lines.append(f"belongs to: {index.index_line(parent)}")
            break
    tasks = [
        c.name for c in index.belonging_to(card.name)
        if "task" in c.tags and c.status in ("active", "paused")
    ]
    if tasks:
        lines.append(f"open tasks here: {', '.join(tasks)}")
    linked = [f"{field} ← {c.name}" for field, c in index.linked_from(card.name)]
    if linked:
        lines.append(f"linked from: {', '.join(linked)}")
    if facts.last_seen:
        lines.append(f"last seen: {facts.last_seen}")
    if facts.next_plans:
        lines.append(f"next plans: {', '.join(facts.next_plans)}")
    if facts.open_todos:
        lines.append(f"open todos: {'; '.join(facts.open_todos)}")
    if facts.time_spent_30d_min:
        lines.append(f"time spent, last 30 days: {facts.time_spent_30d_min} min")
    body = (card.body or "").strip()
    if body:
        lines.append(body if len(body) <= BODY_CHARS else body[:BODY_CHARS] + " …")
    return "\n".join(lines)


def _facts_or_none(card: Card, index: CardIndex, events: Any, vault: Any, today: dt.date, scan: Any) -> CardFacts:
    try:
        return card_facts(card, index, events, vault, today, scan=scan)
    except Exception:
        logger.warning("could not derive facts for card %s", card.name, exc_info=True)
        return CardFacts(None, (), (), 0)


def render_cards(index: CardIndex, events: Any, vault: Any, cards: list[Card], today: dt.date) -> str:
    """The cards as prompt text, their facts from one ledger scan. May raise; callers guard."""
    scan = scan_ledger(events, today)       # one ledger read serves every card
    return "\n\n".join(
        render_card(card, index, _facts_or_none(card, index, events, vault, today, scan))
        for card in cards
    )


def loaded_cards(
    index: CardIndex, events: Any, vault: Any, *, text: str, reply_text: str | None, now: dt.datetime,
    at_place: str | None = None,
) -> tuple[str, tuple[str, ...]]:
    """The loaded cards as prompt text and their paths, or ("", ()). Never raises: a turn must not fail over a card."""
    try:
        cards = triggered_cards(index, events, text=text, reply_text=reply_text, now=now, at_place=at_place)
        if not cards:
            return "", ()
        return render_cards(index, events, vault, cards, now.date()), tuple(c.path for c in cards)
    except Exception:
        logger.warning("could not load cards for the turn", exc_info=True)
        return "", ()


def card_section(
    index: CardIndex, events: Any, vault: Any, *, text: str, reply_text: str | None, now: dt.datetime,
) -> str:
    """The loaded cards as prompt text, or ""."""
    return loaded_cards(index, events, vault, text=text, reply_text=reply_text, now=now)[0]
