"""One tap on a tag question (tags spec §5): ✓ adds the tag to the list, `#closest` swaps
it on the items, ✕ drops it from them and is not asked again today."""
from __future__ import annotations

import datetime as dt

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routes import tags as tags_route
from src.services import tag_questions
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.events_service import EventsService
from src.services.tag_questions import TagQuestionStore
from src.services.tags import TagList
from src.services.vault_service import VaultService

TZ = "Asia/Jerusalem"

LIST = """\
version: 1
tags:
  piano:   { variants: [keys] }
  music:   {}
  dev:     {}
"""

NOTE = "60-knowledge/notes/scales.md"


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "vault" / "00-system").mkdir(parents=True)
    (tmp_path / "vault" / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    vault = VaultService(tmp_path / "vault", TZ)
    (vault.vault_path / "00-system" / "tags.yaml").write_text(LIST, encoding="utf-8")
    tags = TagList(vault.vault_path)
    cards = CardIndex(vault.vault_path)
    card_store = CardStore(vault, cards)
    events = EventsService(tmp_path / "events")
    store = TagQuestionStore(tmp_path / "data" / "tag_questions.json", TZ)
    monkeypatch.setattr(tags_route, "get_tag_route_deps", lambda: {
        "store": store, "tags": tags, "vault": vault, "cards": cards,
        "card_store": card_store, "events": events,
    })
    app = FastAPI()
    app.include_router(tags_route.router)

    class Env:
        pass
    e = Env()
    e.client, e.vault, e.tags, e.cards, e.card_store, e.events, e.store = (
        TestClient(app), vault, tags, cards, card_store, events, store)
    return e


def note(env, tags, path=NOTE):
    env.vault.write_file(path, {"type": "knowledge", "name": "Scales", "tags": list(tags)}, "Practice notes.")
    return {"kind": "file", "path": path}


def note_tags(env, path=NOTE):
    return env.vault.read_file(path)["metadata"]["tags"]


def card(env, tags):
    made = env.card_store.create("activity", "Band practice", {"tags": list(tags)}, today=dt.date(2026, 12, 26))
    return {"kind": "file", "path": made.path}


def split_block(env, tags):
    """A block split at midnight: two rows sharing a logical_id. The question names one."""
    env.events.save_events("2026-12-25", [{
        "id": "evA", "name": "Jam", "start_time": "2026-12-25T23:00:00", "end_time": "2026-12-26T00:00:00",
        "source": "manual", "logical_id": "L1", "tags": list(tags)}])
    env.events.save_events("2026-12-26", [{
        "id": "evB", "name": "Jam", "start_time": "2026-12-26T00:00:00", "end_time": "2026-12-26T01:00:00",
        "source": "manual", "logical_id": "L1", "tags": list(tags)}])
    return {"kind": "event", "date": "2026-12-25", "event_id": "evA"}


def block_tags(env, date, event_id):
    return next(e for e in env.events.get_events(date) if e["id"] == event_id).get("tags")


def asked(env, kind, tag, refs, closest=None, qid="q0000001"):
    env.store.save({"id": qid, "kind": kind, "tag": tag, "closest": closest, "refs": refs})
    return qid


def tap(env, qid, action):
    return env.client.post(f"/tags/questions/{qid}/{action}")


def test_add_writes_list_and_settles(env):
    ref = note(env, ["instruments/violin"])
    qid = asked(env, "new", "instruments/violin", [ref])
    res = tap(env, qid, "add")
    assert res.status_code == 200
    body = res.json()
    assert body["line"] is None
    assert "#instruments/violin" in body["toast"] and "added" in body["toast"]
    assert body["question"]["tag"] == "instruments/violin"
    # In the list, with its parent, which was missing.
    assert env.tags.normalize("instruments/violin") == "instruments/violin"
    assert env.tags.normalize("instruments") == "instruments"
    # The item keeps its tag, now listed.
    assert note_tags(env) == ["instruments/violin"]
    assert env.store.get(qid)["settled"] == "add"
    again = tap(env, qid, "add").json()
    assert again["toast"] == "Already settled" and again["line"] is None


def test_swap_rewrites_every_ref(env):
    refs = [note(env, ["pianoo", "practice"]), split_block(env, ["pianoo", "dev"]), card(env, ["pianoo"])]
    qid = asked(env, "new", "pianoo", refs, closest="piano")
    body = tap(env, qid, "swap").json()
    assert body["line"] is None
    assert "#piano" in body["toast"]
    assert note_tags(env) == ["piano", "practice"]            # in place, the order kept
    assert block_tags(env, "2026-12-25", "evA") == ["piano", "dev"]
    assert block_tags(env, "2026-12-26", "evB") == ["piano", "dev"]   # the other half too
    env.cards.refresh(force=True)
    assert list(env.cards.get("Band practice").tags) == ["piano"]
    assert env.tags.normalize("pianoo") is None               # nothing added to the list
    assert env.store.get(qid)["settled"] == "swap"


def test_swap_where_the_item_already_has_the_tag_keeps_it_once(env):
    ref = note(env, ["pianoo", "piano"])
    qid = asked(env, "new", "pianoo", [ref], closest="piano")
    tap(env, qid, "swap")
    assert note_tags(env) == ["piano"]


def test_swap_without_a_closest_tag_keeps_the_line(env):
    ref = note(env, ["pianoo"])
    qid = asked(env, "new", "pianoo", [ref])
    body = tap(env, qid, "swap").json()
    assert body["line"] == {"id": qid, "kind": "new", "tag": "pianoo", "closest": None, "settled": None}
    assert note_tags(env) == ["pianoo"]
    assert "settled" not in env.store.get(qid)


def test_remove_drops_and_dismisses_for_today(env):
    refs = [note(env, ["Pianoo", "practice"]), split_block(env, ["pianoo"])]
    qid = asked(env, "new", "pianoo", refs, closest="piano")
    body = tap(env, qid, "remove").json()
    assert body["line"] is None
    assert "#pianoo" in body["toast"]
    assert note_tags(env) == ["practice"]                     # any case
    assert block_tags(env, "2026-12-25", "evA") == []
    assert block_tags(env, "2026-12-26", "evB") == []
    assert env.store.dismissed_today("pianoo")
    # Not asked again today.
    with tag_questions.collecting(env.store) as questions:
        tag_questions.ask([("new", "pianoo")], tag_list=env.tags, item_ref={"kind": "file", "path": NOTE})
    assert questions == []


def test_propose_add_writes_onto_refs(env):
    refs = [note(env, ["dinner"]), card(env, []), split_block(env, [])]
    qid = asked(env, "propose", "cooking", refs)
    body = tap(env, qid, "add").json()
    assert body["line"] is None
    assert env.tags.normalize("cooking") == "cooking"
    assert note_tags(env) == ["dinner", "cooking"]
    env.cards.refresh(force=True)
    assert list(env.cards.get("Band practice").tags) == ["cooking"]
    assert block_tags(env, "2026-12-25", "evA") == ["cooking"]
    assert block_tags(env, "2026-12-26", "evB") == ["cooking"]


def test_propose_remove_writes_nothing_and_dismisses(env):
    ref = note(env, ["dinner"])
    qid = asked(env, "propose", "cooking", [ref])
    body = tap(env, qid, "remove").json()
    assert body["line"] is None
    assert note_tags(env) == ["dinner"]
    assert env.tags.normalize("cooking") is None
    assert env.store.dismissed_today("cooking")


def test_tap_on_a_gone_item(env):
    gone_note = {"kind": "file", "path": "60-knowledge/notes/deleted.md"}
    gone_block = {"kind": "event", "date": "2026-12-25", "event_id": "undone"}
    swap_q = asked(env, "new", "pianoo", [gone_note, gone_block], closest="piano", qid="q0000001")
    remove_q = asked(env, "new", "pianoo", [gone_note], qid="q0000002")
    add_q = asked(env, "propose", "cooking", [gone_note, note(env, ["dinner"])], qid="q0000003")

    swapped = tap(env, swap_q, "swap")
    assert swapped.status_code == 200
    assert "item gone" in swapped.json()["toast"].lower()
    assert swapped.json()["line"] is None

    removed = tap(env, remove_q, "remove")
    assert removed.status_code == 200
    assert "item gone" in removed.json()["toast"].lower()
    assert env.store.dismissed_today("pianoo")

    # ✓ still adds to the list, and to the item that is still there.
    added = tap(env, add_q, "add")
    assert added.status_code == 200
    assert "added" in added.json()["toast"] and "gone" in added.json()["toast"]
    assert env.tags.normalize("cooking") == "cooking"
    assert note_tags(env) == ["dinner", "cooking"]


def test_unknown_question_is_404(env):
    assert tap(env, "deadbeef", "add").status_code == 404


def test_unknown_action_is_rejected(env):
    qid = asked(env, "new", "pianoo", [])
    assert tap(env, qid, "explode").status_code == 422


def test_add_with_no_list_keeps_the_line(env):
    (env.vault.vault_path / "00-system" / "tags.yaml").unlink()
    qid = asked(env, "new", "pianoo", [note(env, ["pianoo"])])
    body = tap(env, qid, "add").json()
    assert body["line"]["tag"] == "pianoo"
    assert "settled" not in env.store.get(qid)
