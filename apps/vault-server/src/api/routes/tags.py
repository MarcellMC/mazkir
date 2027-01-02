"""One tap on a tag question under a reply (tags spec §5).

`POST /tags/questions/{id}/{action}`:
- `add` (✓) puts the tag on the owner's list, its parent too if missing. A `propose`
  question wrote nothing yet, so its `add` also writes the tag onto every item.
- `swap` (`#closest`) replaces the tag with the closest listed one on every item.
- `remove` (✕) drops the tag from every item, and the tag is not asked again today.

The answer is `{toast, line, question}`. `line` is the question to draw again while it
is still open, null once it is settled; `question` is what was asked (`tag`, `closest`,
`settled`), so a client can draw the settled line. The bot owns the line's words.

An item that was undone, deleted or moved away is skipped and the toast says "item gone";
`add` still succeeds, since the list is the point of it. A settled question answers
"Already settled" and changes nothing, so a double tap is harmless.

Edits go through the card store for cards, `VaultService.update_file` for other notes and
`EventsService.update_event` for blocks, reaching every half of a block split at
midnight. The handler is a plain `def`, so FastAPI runs its file writes in its threadpool.
"""
from __future__ import annotations

import datetime as dt
import logging
import threading
from typing import Callable, Literal

from fastapi import APIRouter, Depends, HTTPException

from src.auth import verify_api_key
from src.services.cards.store import CARDS_FOLDER, CardWriteError

router = APIRouter(prefix="/tags", tags=["tags"], dependencies=[Depends(verify_api_key)])
logger = logging.getLogger(__name__)

SETTLED = "Already settled"
ITEM_GONE = "Item gone"
NO_CLOSEST = "No listed tag to swap to"
NO_LIST = "There is no tag list to add to"

# One question's read-modify-write at a time: a double tap must not settle it twice.
_lock = threading.Lock()

Edit = Callable[[list], list]


def get_tag_route_deps() -> dict:
    """Module-level shim so tests can hand in their own services."""
    from src.main import get_card_store, get_cards, get_events, get_tag_questions, get_tags, get_vault
    store = get_tag_questions()
    if store is None:
        raise HTTPException(503, "Tag questions not initialized")
    return {"store": store, "tags": get_tags(), "vault": get_vault(), "cards": get_cards(),
            "card_store": get_card_store(), "events": get_events()}


def _fold(tag) -> str:
    return str(tag or "").strip().lstrip("#").strip().casefold()


def _tag_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return list(value)


def _adding(tag: str) -> Edit:
    def edit(tags: list) -> list:
        return tags if any(_fold(t) == _fold(tag) for t in tags) else [*tags, tag]
    return edit


def _removing(tag: str) -> Edit:
    def edit(tags: list) -> list:
        return [t for t in tags if _fold(t) != _fold(tag)]
    return edit


def _swapping(tag: str, closest: str, *, add_if_absent: bool) -> Edit:
    """`tag` becomes `closest` where it stood; `closest` is kept once. A `propose` tag was
    never written, so there the swap writes `closest` instead."""
    def edit(tags: list) -> list:
        if not any(_fold(t) == _fold(tag) for t in tags):
            return _adding(closest)(tags) if add_if_absent else tags
        out: list = []
        for t in tags:
            new = closest if _fold(t) == _fold(tag) else t
            if not any(_fold(o) == _fold(new) for o in out):
                out.append(new)
        return out
    return edit


# -- one item ---------------------------------------------------------------


def _edit_file(deps: dict, path: str, edit: Edit) -> bool:
    """False when the file is gone."""
    vault = deps["vault"]
    if not path or not (vault.vault_path / path).is_file():
        return False
    if path.startswith(CARDS_FOLDER + "/"):
        cards, card_store = deps.get("cards"), deps.get("card_store")
        if cards is None or card_store is None:
            return False
        cards.refresh()
        found = next((c for c in cards.all(include_retired=True) if c.path == path), None)
        if found is None:
            return False
        new = edit(list(found.tags))
        if new != list(found.tags):
            card_store.update(found.name, set_fields={"tags": new}, today=dt.datetime.now(vault.tz).date())
        return True
    meta = vault.read_file(path)["metadata"]
    old = _tag_list(meta.get("tags"))
    new = edit(old)
    if new != old:
        vault.update_file(path, {"tags": new})
    return True


def _edit_event(deps: dict, date: str | None, event_id: str, edit: Edit) -> bool:
    """False when no event file holds the block any more (undone or deleted)."""
    events = deps.get("events")
    if events is None or not event_id:
        return False
    with events.lock:
        found_date = events.resolve_event_date(event_id, date)
        if found_date is None:
            return False
        event = next(e for e in events.get_events(found_date) if e.get("id") == event_id)
        rows = [(found_date, event)]
        logical_id = event.get("logical_id")
        if logical_id:   # every half of a block split at midnight is one block
            day = dt.date.fromisoformat(found_date)
            for other in (day - dt.timedelta(days=1), day + dt.timedelta(days=1)):
                rows += [(other.isoformat(), e) for e in events.get_events(other.isoformat())
                         if e.get("logical_id") == logical_id and e.get("id") != event_id]
        for row_date, row in rows:
            old = _tag_list(row.get("tags"))
            new = edit(old)
            if new != old:
                events.update_event(row_date, row["id"], {"tags": new})
    return True


def _edit_refs(deps: dict, refs: list, edit: Edit) -> tuple[int, int]:
    """(items still there, items gone). A ref that fails to edit counts as gone."""
    there = gone = 0
    for ref in refs or []:
        try:
            if ref.get("kind") == "event":
                ok = _edit_event(deps, ref.get("date"), ref.get("event_id"), edit)
            elif ref.get("kind") == "file":
                ok = _edit_file(deps, ref.get("path"), edit)
            else:
                ok = False
        except CardWriteError as e:
            logger.warning("Tag edit on %s refused by the card store: %s", ref, e)
            ok = False
        except Exception:
            # A tap is never an error to the owner: the item reads as gone, the rest go on.
            logger.warning("Tag edit on %s failed", ref, exc_info=True)
            ok = False
        there += ok
        gone += not ok
    return there, gone


def _toast(done: str, there: int, gone: int, *, nothing_if_all_gone: bool) -> str:
    """`done`, told which items were gone. A swap or ✕ whose every item is gone did
    nothing, so it says only that; ✓ still added the tag to the list."""
    if not gone:
        return done
    if not there:
        return ITEM_GONE if nothing_if_all_gone else f"{done} — item gone"
    return f"{done} — {gone} item{'s' if gone > 1 else ''} gone"


def _shown(record: dict) -> dict:
    return {"id": record["id"], "kind": record.get("kind"), "tag": record.get("tag"),
            "closest": record.get("closest"), "settled": record.get("settled")}


# -- the route ----------------------------------------------------------------


@router.post("/questions/{question_id}/{action}")
def tap_question(question_id: str, action: Literal["add", "swap", "remove"]) -> dict:
    deps = get_tag_route_deps()
    store = deps["store"]
    with _lock:
        record = store.get(question_id)
        if record is None:
            raise HTTPException(404, "That question is gone — questions are kept for a week")
        if record.get("settled"):
            return {"toast": SETTLED, "line": None, "question": _shown(record)}

        tag, closest, kind = record.get("tag") or "", record.get("closest"), record.get("kind")
        refs = record.get("refs") or []
        if action == "add":
            tag_list = deps.get("tags")
            if tag_list is None or not tag_list.active():   # the list went missing since
                return {"toast": NO_LIST, "line": _shown(record), "question": _shown(record)}
            listed = tag_list.add(tag)
            toast = f"#{listed} added to your list"
            if kind == "propose":
                toast = _toast(toast, *_edit_refs(deps, refs, _adding(listed)), nothing_if_all_gone=False)
        elif action == "swap":
            if not closest:
                return {"toast": NO_CLOSEST, "line": _shown(record), "question": _shown(record)}
            edit = _swapping(tag, closest, add_if_absent=kind == "propose")
            toast = _toast(f"Now #{closest}", *_edit_refs(deps, refs, edit), nothing_if_all_gone=True)
        else:
            there, gone = _edit_refs(deps, refs, _removing(tag)) if kind == "new" else (len(refs), 0)
            store.dismiss(tag)
            toast = _toast(f"Removed #{tag}, not asked again today", there, gone, nothing_if_all_gone=True)

        record = {**record, "settled": action}
        store.save(record)
        return {"toast": toast, "line": None, "question": _shown(record)}
