"""A card or habit about another child of the hashtag's parent is not what the owner did.

"practiced scales for 30 min #piano" linked the block to "Practice guitar" and ticked that
habit (the owner's third sandbox run, 2027-01-02).
"""
from __future__ import annotations

import pytest

from src.services.cards.habitbook import HabitBook
from src.services.cards.index import CardIndex
from src.services.cards.store import CardStore
from src.services.events_service import EventsService
from src.services.tags import TagList
from src.services.vault_service import VaultService

from tests.test_tag_questions import TZ, make_agent, write_list
from tests.test_tags_owner_hashtags import model_call, stored

LIST = """\
version: 1
tags:
  music: {}
  music/guitar: { variants: [guitar] }
  music/piano:  { variants: [piano] }
  music/chords: { variants: [chords] }
  dev: {}
"""
PIANO = "practiced scales for 30 min #piano"
DAY = "2026-12-29"
BLOCK = {"name": "Practiced scales", "date": DAY,
         "start_time": f"{DAY}T10:00", "end_time": f"{DAY}T10:30"}


@pytest.fixture
def world(tmp_path, vault_path):
    write_list(vault_path, LIST)
    tags = TagList(vault_path)
    vault = VaultService(vault_path, TZ)
    vault.attach_tag_list(tags)
    index = CardIndex(vault.vault_path)
    store = CardStore(vault, index)
    vault.attach_habit_book(HabitBook(vault, index, store))
    vault.create_habit(name="Practice guitar", frequency="daily")
    events = EventsService(tmp_path / "events")
    agent = make_agent(tmp_path, tag_list=tags, vault=vault, events=events, cards=index, card_store=store)
    return agent, events, vault


def ticked(vault):
    return bool(vault.read_habit("Practice guitar")["metadata"].get("last_completed"))


def test_piano_is_not_linked_to_the_guitar_card(world):
    agent, events, _ = world
    result, questions = model_call(agent, PIANO, "create_event",
                                   {**BLOCK, "card": "Practice guitar", "tags": ["music/piano"]})
    assert result["ok"], result
    block = stored(events, DAY, result["data"]["event_id"])
    assert (block.get("card"), block["tags"]) == (None, ["music/piano"])
    assert "music/guitar" in result["data"]["card_skipped"]
    assert questions == []


def test_piano_does_not_tick_the_guitar_habit(world):
    agent, _, vault = world
    result, _ = model_call(agent, PIANO, "complete_habit", {"habit_name": "Practice guitar"})
    assert result["error"]["code"] == "STATE_CONFLICT"
    assert not ticked(vault)


@pytest.mark.parametrize("message", [
    "practiced scales for 30 min #guitar",
    "practiced scales for 30 min",                      # no hashtag: the model's call stands
    "guitar for 30 min, then scales #piano",            # the message names guitar itself
    "practiced 30 min #dev",                            # an unrelated tag says nothing
    "practiced 30 min #music",                          # the parent covers guitar
])
def test_guitar_still_links_and_ticks(world, message):
    agent, events, vault = world
    made, _ = model_call(agent, message, "create_event", {**BLOCK, "card": "Practice guitar"})
    assert stored(events, DAY, made["data"]["event_id"])["card"] == "[[Practice guitar]]"
    result, _ = model_call(agent, message, "complete_habit", {"habit_name": "Practice guitar"})
    assert result["ok"], result
    assert ticked(vault)


def test_an_update_does_not_link_the_rival_card_either(world):
    agent, events, _ = world
    made, _ = model_call(agent, PIANO, "create_event", dict(BLOCK))
    event_id = made["data"]["event_id"]
    result, _ = model_call(agent, PIANO, "update_event",
                           {"event_id": event_id, "date": DAY, "card": "Practice guitar"})
    assert result["ok"], result
    assert stored(events, DAY, event_id).get("card") is None
    assert "card_skipped" in result["data"]


def test_a_card_is_judged_by_its_tags_too(tmp_path):
    write_list(tmp_path, LIST)
    tags = TagList(tmp_path)
    assert tags.rival(["piano"], ["Weekly lesson"], ["habit", "guitar"]) == "music/guitar"
    assert tags.rival(["piano"], ["Weekly lesson"], ["habit", "music"]) is None
    assert tags.rival(["piano"], ["Piano and guitar"]) is None
