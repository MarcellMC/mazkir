"""`find_by_tag` (tags spec §7): one tag across notes, cards, ledger blocks and todos."""
from __future__ import annotations

import datetime as dt
import json
from unittest.mock import MagicMock

import pytest

from src.services.cards.index import CardIndex
from src.services.events_service import EventsService
from src.services.tag_search import CAP, find_by_tag, inline_tags
from src.services.tags import TagList
from src.services.vault_service import VaultService

TODAY = dt.date(2026, 12, 26)

LIST = """\
version: 1
tags:
  dev:           { variants: [development] }
  explore:       { about: "input" }
  explore/watch: { variants: [watch] }
  explore/read:  {}
  idea:          {}
"""


def put(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    put(root, "AGENTS.md", "# agents")
    put(root, "00-system/tags.yaml", LIST)
    vault = VaultService(root, "Asia/Jerusalem")
    events = EventsService(tmp_path / "events")
    return root, vault, events, TagList(root), CardIndex(root)


def run(world, tag, **params):
    root, vault, events, tags, cards = world
    return find_by_tag({"tag": tag, **params}, tag_list=tags, vault=vault, events=events,
                       cards=cards, today=TODAY)


def block(id, name, day, start, end, **kw):
    return {"id": id, "name": name, "start_time": f"{day}T{start}", "end_time": f"{day}T{end}", **kw}


def save_day(world, day, blocks):
    world[2].save_events(day, blocks)


def test_parent_includes_children(world):
    root = world[0]
    put(root, "60-knowledge/notes/Dune.md", "---\nname: Dune\ntags: [explore/watch]\n---\nfilm\n")
    put(root, "60-knowledge/notes/Essay.md", "---\nname: Essay\ntags: []\n---\nRead #explore/read soon\n")
    put(root, "60-knowledge/notes/Other.md", "---\nname: Other\ntags: [dev]\n---\nnothing\n")
    put(root, "20-cards/activities/Cinema.md",
        "---\ntype: card\ncategory: activity\nname: Cinema\nstatus: active\ntags: [watch]\n---\n")
    world[4].refresh(force=True)
    save_day(world, "2026-12-27", [block("e1", "Film night", "2026-12-27", "20:00", "22:00", tags=["explore/watch"])])

    out = run(world, "explore")["data"]
    assert out["tag"] == "explore"
    g = out["groups"]
    assert sorted(n["name"] for n in g["notes"]) == ["Dune", "Essay"]
    assert g["cards"] == [{"name": "Cinema", "path": "20-cards/activities/Cinema.md"}]
    assert g["blocks"] == [{"name": "Film night", "date": "2026-12-27", "event_id": "e1"}]
    # A child does not find its parent or siblings.
    child = run(world, "explore/watch")["data"]["groups"]
    assert [n["name"] for n in child["notes"]] == ["Dune"]
    # The cards are not read twice as notes.
    assert all("20-cards" not in n["path"] for n in g["notes"])
    # A variant of a listed tag searches that tag.
    assert run(world, "#Watch")["data"]["tag"] == "explore/watch"


def test_open_only_drops_done_todos_and_past_blocks(world):
    root = world[0]
    put(root, "10-daily/2026-12-20.md",
        "---\ntype: daily\n---\n## Tasks\n- [ ] watch Dune #explore/watch\n- [x] watch Alien #explore/watch\n"
        "- [ ] unrelated #dev\n")
    put(root, "40-tasks/active/old.md", "---\nname: Old\nstatus: done\ntags: [explore]\n---\n")
    put(root, "40-tasks/active/new.md", "---\nname: New\nstatus: active\ntags: [explore]\n---\n")
    put(root, "20-cards/activities/Done thing.md",
        "---\ntype: card\ncategory: activity\nname: Done thing\nstatus: done\ntags: [explore]\n---\n")
    world[4].refresh(force=True)
    save_day(world, "2026-12-25", [block("past", "Yesterday", "2026-12-25", "10:00", "11:00", tags=["explore"])])
    save_day(world, "2026-12-26", [
        block("now", "Today", "2026-12-26", "10:00", "11:00", tags=["explore"]),
        block("gone", "Dismissed", "2026-12-26", "12:00", "13:00", tags=["explore"], state="dismissed"),
    ])

    g = run(world, "explore")["data"]["groups"]
    assert [t["text"] for t in g["todos"]] == ["watch Dune #explore/watch"]
    assert g["todos"][0]["date"] == "2026-12-20" and g["todos"][0]["done"] is False
    assert [n["name"] for n in g["notes"]] == ["New"]
    assert g["cards"] == []
    assert [b["event_id"] for b in g["blocks"]] == ["now"]

    everything = run(world, "explore", open_only=False)["data"]["groups"]
    assert sorted(t["done"] for t in everything["todos"]) == [False, True]
    assert sorted(n["name"] for n in everything["notes"]) == ["New", "Old"]
    assert [c["name"] for c in everything["cards"]] == ["Done thing"]
    assert [b["event_id"] for b in everything["blocks"]] == ["now", "past"]


def test_block_found_by_inherited_card_tag(world):
    root = world[0]
    put(root, "20-cards/activities/Band practice.md",
        "---\ntype: card\ncategory: activity\nname: Band practice\nstatus: active\ntags: [dev]\n---\n")
    world[4].refresh(force=True)
    save_day(world, "2026-12-27", [
        block("b1", "Rehearsal", "2026-12-27", "18:00", "19:00", card="[[Band practice]]", tags=[]),
        block("b2", "Nap", "2026-12-27", "14:00", "15:00", tags=[]),
    ])
    blocks = run(world, "development")["data"]["groups"]["blocks"]
    assert [b["event_id"] for b in blocks] == ["b1"]


def test_unknown_tag_offers_closest(world):
    out = run(world, "explor")
    assert out["ok"] is False and out["error"]["code"] == "PATH_NOT_FOUND"
    assert out["error"]["details"]["closest"][0] == "explore"
    assert "explore" in out["error"]["message"]
    assert run(world, "zzzz")["error"]["details"]["closest"] == []


def test_cap_and_more(world):
    root = world[0]
    for i in range(CAP + 5):
        put(root, f"60-knowledge/notes/n{i:02}.md", f"---\nname: n{i:02}\ntags: [idea]\n---\n")
    out = run(world, "idea")["data"]
    assert len(out["groups"]["notes"]) == CAP
    assert out["more"] == {"notes": 5}
    assert run(world, "idea", kinds=["cards"])["data"]["groups"]["notes"] == []


def test_moc_board_checkbox_lines_are_found(world):
    root = world[0]
    put(root, "00-system/mocs/004 Ideas MOC.md",
        "---\ntype: moc\n---\n# Ideas\n- [ ] build a thing #idea\n- [x] shipped it #idea\n- plain line\n")
    put(root, "00-system/conversations/2026-12-26/1.md", "---\ntype: conversation\n---\nLet's talk #idea\n- [ ] x #idea\n")
    todos = run(world, "idea")["data"]["groups"]["todos"]
    assert todos == [{"text": "build a thing #idea", "date": None, "done": False,
                      "path": "00-system/mocs/004 Ideas MOC.md"}]
    all_ = run(world, "idea", open_only=False)["data"]["groups"]
    assert sorted(t["text"] for t in all_["todos"]) == ["build a thing #idea", "shipped it #idea"]
    # Conversation logs are never scanned.
    assert all("conversations" not in x["path"] for x in all_["notes"] + all_["todos"] if "path" in x)
    assert run(world, "idea", open_only=False)["data"]["groups"]["notes"] == []


def test_inline_tags_skip_code_urls_and_anchors_and_keep_the_typed_form():
    text = ("Watch #explore/watch and #dev-session\n```\n#code\n```\n`#inline` see https://x.org/a#frag "
            "[[Note#Heading]] &#39; # not a tag")
    assert inline_tags(text) == ("explore/watch", "dev-session")


def test_inline_hashtag_prefix_does_not_find_the_prefix_tag(world):
    # "#dev-session" is a routing prefix of dev in the fast lane, but not a dev note here.
    put(world[0], "60-knowledge/notes/A.md", "---\nname: A\n---\nlog #dev-session\n")
    assert run(world, "dev")["data"]["groups"]["notes"] == []


def test_a_slash_tag_inline_finds_via_the_parent_rule_only(world):
    put(world[0], "60-knowledge/notes/B.md", "---\nname: B\n---\nsee #explore/watch\n")
    assert [n["name"] for n in run(world, "explore")["data"]["groups"]["notes"]] == ["B"]
    assert [n["name"] for n in run(world, "explore/read")["data"]["groups"]["notes"]] == []


def test_without_a_list_the_tag_is_taken_as_given(tmp_path):
    root = tmp_path / "v"
    root.mkdir()
    put(root, "AGENTS.md", "x")
    put(root, "60-knowledge/notes/A.md", "---\nname: A\ntags: [Violin]\n---\n")
    out = find_by_tag({"tag": "#violin"}, tag_list=TagList(root), vault=VaultService(root, "Asia/Jerusalem"),
                      events=None, cards=None, today=TODAY)
    assert out["ok"] and [n["name"] for n in out["data"]["groups"]["notes"]] == ["A"]


def test_bad_arguments(world):
    assert run(world, "")["error"]["code"] == "SCHEMA_INVALID"
    assert run(world, "dev", kinds=["bogus"])["error"]["code"] == "SCHEMA_INVALID"


def test_the_tool_is_registered_safe_and_parallel(tmp_path):
    from src.services.agent_service import AgentService
    root = tmp_path / "v"
    root.mkdir()
    put(root, "AGENTS.md", "x")
    put(root, "00-system/tags.yaml", LIST)
    put(root, "60-knowledge/notes/A.md", "---\nname: A\ntags: [dev]\n---\n")
    vault = VaultService(root, "Asia/Jerusalem")
    agent = AgentService(claude=MagicMock(), vault=vault, memory=MagicMock(), calendar=None,
                         events=EventsService(tmp_path / "ev"), media_path=tmp_path / "media",
                         tag_list=TagList(root))
    entry = agent.tools["find_by_tag"]
    assert entry["risk"] == "safe" and entry["safe_for_parallel"] is True
    assert entry["schema"]["input_schema"]["required"] == ["tag"]
    result = agent.run_tool("find_by_tag", {"tag": "development"})
    assert result["ok"], result
    assert [n["name"] for n in result["data"]["groups"]["notes"]] == ["A"]
    assert json.dumps(result)


def test_a_note_with_broken_frontmatter_is_read_as_prose(world):
    put(world[0], "60-knowledge/books/Broken.md", "---\ntags: [a\nname: x: y\n---\nbody #idea\n")
    assert [n["path"] for n in run(world, "idea")["data"]["groups"]["notes"]] == ["60-knowledge/books/Broken.md"]


def test_templates_and_system_folders_are_not_searched_but_mocs_are(world):
    root = world[0]
    put(root, "00-system/templates/_task_.md", "---\ntype: template\ntags: [task]\n---\n- [ ] #idea review tabs\n")
    put(root, "00-system/skills/time.md", "---\nname: time\n---\n#idea is reserved\n")
    put(root, "00-system/mocs/Ideas MOC.md", "---\ntype: moc\n---\n- [ ] real board line #idea\n")
    put(root, ".obsidian/x.md", "#idea")
    task = run(world, "task")["data"]["groups"]
    assert task["notes"] == []
    idea = run(world, "idea")["data"]["groups"]
    assert [t["text"] for t in idea["todos"]] == ["real board line #idea"]
    assert idea["notes"] == []


# -- see_also (ruling R11): a watch list is explore/watch ----------------------

JUNK_LIST = """\
version: 1
tags:
  watch:         {}
  explore:       { about: "input" }
  explore/watch: { about: "the watch list: films, videos" }
  explore/read:  {}
  dev:           {}
"""


@pytest.fixture
def junk_world(tmp_path):
    root = tmp_path / "jv"
    root.mkdir()
    put(root, "AGENTS.md", "# agents")
    put(root, "00-system/tags.yaml", JUNK_LIST)
    put(root, "60-knowledge/notes/Dune.md", "---\nname: Dune\ntags: [explore/watch]\n---\nfilm\n")
    put(root, "60-knowledge/notes/Clock.md", "---\nname: Clock\ntags: [watch]\n---\na wristwatch\n")
    put(root, "60-knowledge/notes/SICP.md", "---\nname: SICP\ntags: [explore/read]\n---\nbook\n")
    vault = VaultService(root, "Asia/Jerusalem")
    return root, vault, EventsService(tmp_path / "events"), TagList(root), CardIndex(root)


def test_a_listed_tag_points_at_listed_tags_ending_in_it(junk_world):
    out = run(junk_world, "watch")
    assert out["ok"], out
    data = out["data"]
    assert data["tag"] == "watch"
    assert [n["name"] for n in data["groups"]["notes"]] == ["Clock"]
    assert data["see_also"] == ["explore/watch"]
    # A tag nothing else ends in has no see_also.
    assert "see_also" not in run(junk_world, "explore/watch")["data"]
    assert "see_also" not in run(junk_world, "dev")["data"]


def test_an_unlisted_last_segment_searches_the_tags_it_ends(junk_world):
    out = run(junk_world, "read")
    assert out["ok"], out
    data = out["data"]
    assert data["see_also"] == ["explore/read"]
    assert data["searched"] == ["explore/read"]
    assert [n["name"] for n in data["groups"]["notes"]] == ["SICP"]
    # Nothing ends in it: as before, the closest listed tags.
    assert run(junk_world, "zzzz")["error"]["code"] == "PATH_NOT_FOUND"


def test_the_tool_description_names_the_lists(tmp_path):
    from src.services.agent_service import AgentService
    agent = AgentService(claude=MagicMock(), vault=MagicMock(), memory=MagicMock(), calendar=None,
                         events=None, media_path=tmp_path / "media")
    text = agent.tools["find_by_tag"]["schema"]["description"]
    assert "'watch list'" in text and "explore/watch" in text
    assert "'reading list'" in text and "explore/read" in text
