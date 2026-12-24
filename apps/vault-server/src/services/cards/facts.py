"""A card's link from the ledger, and the facts derived from it.

A ledger block carries `card: "[[Name]]"`. Nothing about the card is copied onto
the block: last seen, next plans, time spent and open todos are read from the
ledger and the daily notes when asked, so they cannot go stale (spec §4).
Pure reads: nothing here writes, and a missing events file or note is skipped.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterator

from src.services.approval import _local_now, has_begun, resolve_state
from src.services.cards.index import CardIndex
from src.services.cards.model import Card, name_key, wikilink_targets
from src.services.daily_tasks import parse_all_todos
from src.services.events_service import is_complete

logger = logging.getLogger(__name__)

WINDOW_DAYS = 60          # the ledger is read this far back and this far ahead
SPENT_DAYS = 30
TODO_NOTES = 14
MAX_PLANS = 5
MAX_TODOS = 5
_WIKILINK = re.compile(r"\[\[(.*?)\]\]")


@dataclass(frozen=True)
class CardFacts:
    last_seen: str | None
    next_plans: tuple[str, ...]
    open_todos: tuple[str, ...]
    time_spent_30d_min: int


def block_target(index: CardIndex, name: str) -> Card | None:
    """The one card a block may link to by this name or alias, else None.

    A block's card names what it is for: an activity, a person or a group,
    never a place (ruling R9; a block's place is `place_id` / `place_text`).
    Place cards are left out before the uniqueness check, so a place and an
    activity a hand edit gave one name still link the activity.
    """
    found = [c for c in index.candidates(name) if c.category != "place"]
    return found[0] if len(found) == 1 else None


def card_ref(index: CardIndex | None, *names: str | None) -> str | None:
    """`[[<card name>]]` for the first name that resolves to exactly one non-place card, else None."""
    if index is None:
        return None
    for name in names:
        if not name or not str(name).strip():
            continue
        card = block_target(index, str(name))
        if card is not None:
            return f"[[{card.name}]]"
    return None


def block_card(index: CardIndex | None, block: dict) -> Card | None:
    """The card a block's `card` link points at, by name or alias, so a renamed card still owns it.

    A link to a place card reads as no link (R9), so nothing is attributed to,
    or matched through, a place.
    """
    if index is None:
        return None
    for target in wikilink_targets(block.get("card")):
        card = block_target(index, target)
        if card is not None:
            return card
    return None


def _owner_lookup(index: CardIndex) -> Callable[[dict], Card | None]:
    """`block_card` with each distinct link text resolved once: a scan reads hundreds of blocks."""
    seen: dict[str, Card | None] = {}

    def owner(block: dict) -> Card | None:
        for target in wikilink_targets(block.get("card")):
            if target not in seen:
                seen[target] = block_target(index, target)
            if seen[target] is not None:
                return seen[target]
        return None

    return owner


LedgerScan = list[tuple[dt.date, list[dict]]]


def scan_ledger(events: Any, today: dt.date) -> LedgerScan:
    """Every day's blocks across the window, read once: a turn derives facts for several cards from one scan.

    A day that cannot be read is skipped; one warning covers all of them, so an
    unreachable store does not log a traceback per day on every turn.
    """
    if events is None:
        return []
    scan: LedgerScan = []
    failed: list[str] = []
    for offset in range(-WINDOW_DAYS, WINDOW_DAYS + 1):
        day = today + dt.timedelta(days=offset)
        try:
            blocks = events.get_events(day.isoformat())
        except Exception:
            if not failed:
                logger.warning("could not read events for %s", day, exc_info=True)
            failed.append(day.isoformat())
            continue
        if isinstance(blocks, list):
            scan.append((day, [b for b in blocks if isinstance(b, dict)]))
    if len(failed) > 1:
        logger.warning("could not read events for %d more days in the window", len(failed) - 1)
    return scan


def _linked_blocks(card: Card, index: CardIndex, scan: LedgerScan) -> Iterator[tuple[dt.date, dict]]:
    """Blocks in the scan whose link resolves to `card`."""
    owner = _owner_lookup(index)
    for day, blocks in scan:
        for block in blocks:
            found = owner(block)
            if found is not None and found.path == card.path:
                yield day, block


def linked_block_count(card: Card, index: CardIndex, events: Any, today: dt.date) -> int:
    """How many ledger blocks in the window link to the card, whatever their state."""
    return sum(1 for _ in _linked_blocks(card, index, scan_ledger(events, today)))


def _is_plan(block: dict, day: dt.date, today: dt.date) -> bool:
    """Still only intent: marked plan/proposed and not confirmed.

    A ✓ stores `state: "approved"` and leaves `intent`/`proposed` as they were,
    so a plan that began and is now approved is evidence the thing happened.
    `resolve_state` alone cannot say so: it calls a plan still ahead "approved"
    too, which is why the confirmation only counts once the block has begun.
    """
    if block.get("intent") != "plan" and block.get("proposed") is not True:
        return False
    if day > today:
        return True
    now = _local_now() if day == today else dt.datetime.combine(today, dt.time.min)
    return not (has_begun(block, now) and resolve_state(block, now) == "approved")


def _unsure(block: dict) -> bool:
    return any("unsure" in str(block.get(k) or "").casefold() for k in ("name", "note"))


def _minutes(block: dict) -> int:
    try:
        start = dt.datetime.fromisoformat(str(block["start_time"])).replace(tzinfo=None)
        end = dt.datetime.fromisoformat(str(block["end_time"])).replace(tzinfo=None)
    except (KeyError, ValueError):
        return 0
    return max(0, int((end - start).total_seconds() // 60))


def _open_todos(card: Card, vault: Any, today: dt.date) -> tuple[str, ...]:
    if vault is None:
        return ()
    keys = {name_key(t) for t in (card.name, *card.aliases)}
    found: list[str] = []
    for back in range(TODO_NOTES):
        day = (today - dt.timedelta(days=back)).isoformat()
        try:
            body = vault.read_daily_note(day).get("content") or ""
        except Exception:
            logger.warning("could not read the daily note for %s", day, exc_info=True)
            continue
        for todo in parse_all_todos(body):
            if todo.state != "unchecked":
                continue
            links = {name_key(t) for m in _WIKILINK.finditer(todo.text) for t in wikilink_targets(m.group(0))}
            if links & keys:
                found.append(todo.text)
                if len(found) == MAX_TODOS:
                    return tuple(found)
    return tuple(found)


def card_facts(
    card: Card, index: CardIndex, events: Any, vault: Any, today: dt.date,
    scan: LedgerScan | None = None,
) -> CardFacts:
    """Facts for one card. Pass a `scan_ledger` result to share one ledger read between cards."""
    if scan is None:
        scan = scan_ledger(events, today)
    last_seen: dt.date | None = None
    plans: dict[dt.date, bool] = {}     # date -> any block that day says "unsure"
    spent = 0
    spent_from = today - dt.timedelta(days=SPENT_DAYS - 1)
    for day, block in _linked_blocks(card, index, scan):
        if block.get("state") == "dismissed":
            continue
        plan = _is_plan(block, day, today)
        if day <= today and not plan and (last_seen is None or day > last_seen):
            last_seen = day
        if day >= today and plan:
            plans[day] = plans.get(day, False) or _unsure(block)
        if spent_from <= day <= today and not plan and is_complete(block):
            spent += _minutes(block)
    next_plans = tuple(
        day.isoformat() + (" (unsure)" if plans[day] else "")
        for day in sorted(plans)[:MAX_PLANS]
    )
    return CardFacts(
        last_seen=last_seen.isoformat() if last_seen else None,
        next_plans=next_plans,
        open_todos=_open_todos(card, vault, today),
        time_spent_30d_min=spent,
    )
