"""scripts/tags_cleanup.py: variants to canonical, unknown tags, block activity → tags, the Explore
board tagged by column (tags spec §6, §8). Dry run by default; --write backs up and checks bytes."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from src.config import settings

LIST = """\
version: 1
tags:
  idea:          { variants: [ideas] }
  dog:           {}
  fitness:       { variants: [workout] }
  moc:           {}
  explore:       {}
  explore/watch: {}
  explore/read:  {}
  explore/listen: {}
  explore/play:  {}
"""

FM_NOTE = """\
---
type: note
# a comment the owner wrote
name: 'Quoted: name'
aliases:
- Thinking
created: '2022-03-26'
tags:
  - ideas
  - moc
  - idea
  - mystery
updated: 2023-01-01
---
# ideas

Thinking about #ideas today, and #Ideas/ again (#unlisted).

```
#ideas in code
```
Inline `#ideas` code, a link https://example.org/page#ideas and [[Other note#ideas]].
## Heading with #ideas
"""

FLOW_NOTE = "---\ntags: [Ideas, dog]\n---\nbody #workout\n"
STRING_NOTE = "---\ntags: ideas dog\n---\nplain\n"

BOARD = """\
---
kanban-plugin: basic
tags:
- explore
- moc
type: moc
---

## Watch

- [ ] [Some Made Up Film](https://example.org/film#x)
- [ ] Another Pretend Film #explore/watch
- [x] A Seen Film


## Read

- [ ] An Invented Book


## Listen

- [ ] A Fictional Album


## Play

- [ ] A Fake Game


## Done

**Complete**
- [x] Finished Thing

%% kanban:settings
```
{"kanban-plugin":"basic"}
```
%%
"""


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "tags_cleanup.py"
    spec = importlib.util.spec_from_file_location("tags_cleanup", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def no_live_data(tmp_path, monkeypatch):
    """Even a forgotten --vault, --events or --data must not reach the real vault or data."""
    monkeypatch.setattr(settings, "events_data_path", tmp_path / "default-data" / "events")
    monkeypatch.setattr(settings, "vault_path", tmp_path / "default-vault")


@pytest.fixture
def world(tmp_path):
    vault = tmp_path / "vault"
    (vault / "00-system").mkdir(parents=True)
    (vault / "00-system" / "tags.yaml").write_text(LIST, encoding="utf-8")
    data = tmp_path / "data"
    events = data / "events"
    events.mkdir(parents=True)
    return vault, data, events


def args(world, *extra) -> list[str]:
    vault, data, events = world
    return ["--vault", str(vault), "--data", str(data), "--events", str(events), *extra]


def put(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def day(events: Path, date: str, blocks: list[dict]) -> Path:
    path = events / f"{date}.json"
    path.write_text(json.dumps(blocks, indent=2), encoding="utf-8")
    return path


def snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def mapping(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "activity-map.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_needs_an_installed_list(world, capsys):
    mod = _script()
    vault, _data, _events = world
    (vault / "00-system" / "tags.yaml").unlink()
    assert mod.main(args(world)) == 2
    assert "tags_seed.py" in capsys.readouterr().out


def test_dry_run_writes_nothing(world, tmp_path, capsys):
    mod = _script()
    vault, data, events = world
    put(vault, "60-knowledge/notes/a.md", FM_NOTE)
    put(vault, "00-system/mocs/001 Board.md", BOARD)
    day(events, "2026-10-01", [{"id": "e1", "name": "Out", "activity": "stroll"}])
    before = snapshot(tmp_path)

    assert mod.main(args(world, "--map-activity", str(mapping(tmp_path, "stroll: [dog]\n")))) == 0
    out = capsys.readouterr().out

    assert snapshot(tmp_path) == {**before, "activity-map.yaml": snapshot(tmp_path)["activity-map.yaml"]}
    assert not (data / "backups").exists()
    assert "ideas → idea" in out
    assert "mystery" in out and "unlisted" in out          # unknown tags, with counts
    assert "stroll" in out and "dog" in out
    assert "#explore/read" in out


def test_variants_rewritten_in_frontmatter_and_inline(world, tmp_path):
    mod = _script()
    vault, data, _events = world
    a = put(vault, "60-knowledge/notes/a.md", FM_NOTE)
    b = put(vault, "60-knowledge/notes/b.md", FLOW_NOTE)
    c = put(vault, "60-knowledge/notes/c.md", STRING_NOTE)
    untouched = put(vault, "60-knowledge/notes/d.md", "---\ntags: [idea]\n---\n#dog\n")
    skipped = put(vault, "00-system/conversations/2026-01-01/1.md", "said #ideas\n")
    originals = {p: p.read_bytes() for p in (a, b, c)}

    assert mod.main(args(world, "--write")) == 0

    new_a = a.read_text(encoding="utf-8")
    old_head, old_body = FM_NOTE.split("\n---\n", 1)
    new_head, new_body = new_a.split("\n---\n", 1)
    # Frontmatter: only the tags lines change; the variant becomes canonical and its duplicate goes.
    assert new_head == old_head.replace("  - ideas\n  - moc\n  - idea\n", "  - idea\n  - moc\n")
    # Body: prose tags rewritten; headings, code, URLs and wikilinks left alone.
    assert new_body == old_body.replace(
        "Thinking about #ideas today, and #Ideas/ again",
        "Thinking about #idea today, and #idea/ again",
    )
    assert b.read_text(encoding="utf-8") == "---\ntags: [idea, dog]\n---\nbody #fitness\n"
    assert c.read_text(encoding="utf-8") == "---\ntags: idea dog\n---\nplain\n"
    assert untouched.read_text(encoding="utf-8") == "---\ntags: [idea]\n---\n#dog\n"
    assert skipped.read_text(encoding="utf-8") == "said #ideas\n"

    # Every changed file was backed up first, byte for byte.
    [backup] = list((data / "backups").glob("tags-*"))
    for path, raw in originals.items():
        assert (backup / "vault" / path.relative_to(vault)).read_bytes() == raw
    assert not (backup / "vault" / "60-knowledge/notes/d.md").exists()


def test_activity_migration_needs_every_value_mapped(world, tmp_path, capsys):
    mod = _script()
    _vault, data, events = world
    path = day(events, "2026-10-01", [
        {"id": "e1", "name": "Out", "activity": "stroll", "tags": ["green"]},
        {"id": "e2", "name": "Bite", "activity": "Snack"},
        {"id": "e3", "name": "Run", "activity_category": "jogging"},
        {"id": "e4", "name": "Empty", "activity": None, "activity_category": None},
        {"id": "e5", "name": "None at all"},
    ])
    raw = path.read_bytes()

    # Not every value has an entry: listed, and --write refuses with nothing written.
    partial = mapping(tmp_path, "stroll: [dog]\n")
    assert mod.main(args(world, "--write", "--map-activity", str(partial))) == 1
    out = capsys.readouterr().out
    assert "snack" in out.lower() and "jogging" in out
    assert path.read_bytes() == raw and not (data / "backups").exists()

    # No mapping file at all: also refused.
    assert mod.main(args(world, "--write")) == 1
    assert path.read_bytes() == raw

    # A mapped tag the list does not know is refused too.
    unknown = mapping(tmp_path, "stroll: [dog]\nsnack: null\njogging: [running]\n")
    assert mod.main(args(world, "--write", "--map-activity", str(unknown))) == 1
    assert path.read_bytes() == raw

    full = mapping(tmp_path, "stroll: [dog]\nsnack: null\njogging: [workout]\n")
    assert mod.main(args(world, "--write", "--map-activity", str(full))) == 0
    blocks = {b["id"]: b for b in json.loads(path.read_text(encoding="utf-8"))}
    assert blocks["e1"] == {"id": "e1", "name": "Out", "tags": ["green", "dog"]}
    assert blocks["e2"] == {"id": "e2", "name": "Bite"}
    assert blocks["e3"] == {"id": "e3", "name": "Run", "tags": ["fitness"]}
    assert blocks["e4"] == {"id": "e4", "name": "Empty"}
    assert blocks["e5"] == {"id": "e5", "name": "None at all"}
    [backup] = list((data / "backups").glob("tags-*"))
    assert (backup / "events" / "2026-10-01.json").read_bytes() == raw


def test_explore_board_lines_tagged_by_column(world, capsys):
    mod = _script()
    vault, _data, _events = world
    board = put(vault, "00-system/mocs/001 Board.md", BOARD)

    assert mod.main(args(world)) == 0
    out = capsys.readouterr().out
    assert "An Invented Book" in out and "#explore/read" in out
    assert board.read_text(encoding="utf-8") == BOARD

    assert mod.main(args(world, "--write")) == 0
    expected = (
        BOARD
        .replace("(https://example.org/film#x)\n", "(https://example.org/film#x) #explore/watch\n")
        .replace("- [x] A Seen Film\n", "- [x] A Seen Film #explore/watch\n")
        .replace("An Invented Book\n", "An Invented Book #explore/read\n")
        .replace("A Fictional Album\n", "A Fictional Album #explore/listen\n")
        .replace("A Fake Game\n", "A Fake Game #explore/play\n")
    )
    assert board.read_text(encoding="utf-8") == expected


def test_board_tags_missing_from_the_list_block_write(world, capsys):
    mod = _script()
    vault, data, _events = world
    (vault / "00-system" / "tags.yaml").write_text(
        "version: 1\ntags:\n  explore: {}\n  moc: {}\n", encoding="utf-8")
    board = put(vault, "00-system/mocs/001 Board.md", BOARD)
    assert mod.main(args(world, "--write")) == 1
    assert "explore/watch" in capsys.readouterr().out
    assert board.read_text(encoding="utf-8") == BOARD
    assert not (data / "backups").exists()


def test_changed_file_is_skipped(world, monkeypatch, capsys):
    mod = _script()
    vault, _data, _events = world
    a = put(vault, "60-knowledge/notes/a.md", "#ideas one\n")
    b = put(vault, "60-knowledge/notes/b.md", "#ideas two\n")
    real_backup = mod.backup_files

    def backup_then_edit(*a_, **kw):
        folder = real_backup(*a_, **kw)
        a.write_text("#ideas one, edited meanwhile\n", encoding="utf-8")   # the owner, in Obsidian
        return folder

    monkeypatch.setattr(mod, "backup_files", backup_then_edit)
    assert mod.main(args(world, "--write")) == 1
    out = capsys.readouterr().out
    assert "60-knowledge/notes/a.md" in out and "changed" in out
    assert a.read_text(encoding="utf-8") == "#ideas one, edited meanwhile\n"
    assert b.read_text(encoding="utf-8") == "#idea two\n"


def test_rerun_is_a_no_op(world, tmp_path, capsys):
    mod = _script()
    vault, data, events = world
    put(vault, "60-knowledge/notes/a.md", FM_NOTE)
    put(vault, "60-knowledge/notes/b.md", FLOW_NOTE)
    put(vault, "00-system/mocs/001 Board.md", BOARD)
    day(events, "2026-10-01", [{"id": "e1", "name": "Out", "activity": "stroll"}])
    full = mapping(tmp_path, "stroll: [dog]\n")

    assert mod.main(args(world, "--write", "--map-activity", str(full))) == 0
    first = snapshot(tmp_path)
    capsys.readouterr()

    assert mod.main(args(world, "--write", "--map-activity", str(full))) == 0
    assert "nothing to do" in capsys.readouterr().out
    assert snapshot(tmp_path) == first
    assert len(list((data / "backups").glob("tags-*"))) == 1


CODE_NOTE = """\
Prose #ideas here.

- item
  ```
  #ideas in a fence nested in a list
  ```

> [!note]
> ```
> #ideas in a callout fence
> ```

````
```
#ideas inside a four-backtick fence
```
#ideas still inside it
````

  ~~~
  #ideas in an indented tilde fence
  ~~~

A paragraph.

    #ideas in indented code

<!-- #ideas in an HTML comment -->
%% #ideas in an Obsidian comment %%
Inline ``#ideas`` in a double-backtick span.
After all that, #ideas.
"""


def test_code_is_never_rewritten(world, capsys):
    mod = _script()
    vault, _data, _events = world
    note = put(vault, "60-knowledge/notes/code.md", CODE_NOTE)
    callout = put(vault, "60-knowledge/notes/callout.md", "> ```\n> #ideas\nAfter the callout #ideas\n")
    unclosed = put(vault, "60-knowledge/notes/unclosed.md",
                   "Before #ideas\n```python\n#ideas never closed\nmore #ideas\n")
    listed = put(vault, "60-knowledge/notes/listed.md", "- item\n\n    #ideas maybe code\n")
    marker = put(vault, "60-knowledge/notes/marker.md", "- ```\n  #ideas\n  ```\nThen #ideas, and ```#ideas``` inline\n")

    assert mod.main(args(world)) == 0
    out = capsys.readouterr().out
    assert "unclosed.md: line 3: #ideas left alone (inside a code fence" in out
    assert "unclosed.md: line 4: #ideas left alone" in out
    assert "listed.md: line 3: #ideas left alone (indented in a list, may be code)" in out

    assert mod.main(args(world, "--write")) == 0
    assert note.read_text(encoding="utf-8") == (
        CODE_NOTE.replace("Prose #ideas here.", "Prose #idea here.")
        .replace("After all that, #ideas.", "After all that, #idea."))
    # A callout's fence ends with the callout.
    assert callout.read_text(encoding="utf-8") == "> ```\n> #ideas\nAfter the callout #idea\n"
    assert unclosed.read_text(encoding="utf-8") == (
        "Before #idea\n```python\n#ideas never closed\nmore #ideas\n")
    assert listed.read_text(encoding="utf-8") == "- item\n\n    #ideas maybe code\n"
    assert marker.read_text(encoding="utf-8") == "- ```\n  #ideas\n  ```\nThen #idea, and ```#ideas``` inline\n"


def test_frontmatter_comments_and_quote_styles_kept(world, capsys):
    mod = _script()
    vault, _data, _events = world
    flow = put(vault, "n/flow.md", "---\ntags: [\"ideas\", 'dog']  # why\nname: x\n---\nbody\n")
    block = put(vault, "n/block.md", "---\ntags:  # mine\n  # first the topic\n  - ideas # why\n  - dog\n---\n")
    quoted = put(vault, "n/quoted.md", "---\ntags: \"ideas dog\"  # note\n---\n")
    plain = put(vault, "n/plain.md", "---\ntags: ideas, dog\n---\n")
    dup = "---\ntags:\n- ideas\n- idea  # keep this\n---\n"
    dup_path = put(vault, "n/dup.md", dup)

    assert mod.main(args(world)) == 0
    out = capsys.readouterr().out
    assert "n/dup.md: a duplicate tag line to drop carries a comment: left alone" in out

    assert mod.main(args(world, "--write")) == 0
    assert flow.read_text(encoding="utf-8") == "---\ntags: [\"idea\", 'dog']  # why\nname: x\n---\nbody\n"
    assert block.read_text(encoding="utf-8") == (
        "---\ntags:  # mine\n  # first the topic\n  - idea # why\n  - dog\n---\n")
    assert quoted.read_text(encoding="utf-8") == "---\ntags: \"idea dog\"  # note\n---\n"
    assert plain.read_text(encoding="utf-8") == "---\ntags: idea, dog\n---\n"
    assert dup_path.read_text(encoding="utf-8") == dup


def test_board_tag_goes_before_a_block_id(world):
    mod = _script()
    vault, _data, _events = world
    board = put(vault, "00-system/mocs/b.md",
                "---\nkanban-plugin: basic\ntags: [explore, moc]\n---\n## Read\n- [ ] A Made Up Book ^ab12cd\n")
    assert mod.main(args(world, "--write")) == 0
    assert board.read_text(encoding="utf-8").endswith("- [ ] A Made Up Book #explore/read ^ab12cd\n")


def test_empty_activity_keys_go_without_a_mapping(world):
    mod = _script()
    _vault, _data, events = world
    path = day(events, "2026-10-02", [{"id": "e1", "name": "X", "activity": None, "activity_category": ""}])
    assert mod.main(args(world, "--write")) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == [{"id": "e1", "name": "X"}]


def test_daily_checkbox_rewrite_is_flagged(world, capsys):
    mod = _script()
    vault, _data, _events = world
    put(vault, "10-daily/2026-10-01.md", "## Tasks\n- [ ] 10:00 Think #ideas\n")
    assert mod.main(args(world)) == 0
    assert "its /day block gets a new id" in capsys.readouterr().out


def test_crlf_and_bom_survive(world):
    mod = _script()
    vault, _data, _events = world
    crlf = put(vault, "n/crlf.md", "---\r\ntags:\r\n- ideas # c\r\n- x\r\n---\r\nhi #ideas\r\n")
    bom = put(vault, "n/bom.md", "﻿---\nBC: '#ideas'\ntags: [ideas]\n---\nx #ideas &#ideas a#ideas\n")
    assert mod.main(args(world, "--write")) == 0
    assert crlf.read_bytes() == b"---\r\ntags:\r\n- idea # c\r\n- x\r\n---\r\nhi #idea\r\n"
    assert bom.read_bytes() == "﻿---\nBC: '#ideas'\ntags: [idea]\n---\nx #idea &#ideas a#ideas\n".encode()


def test_a_fold_made_variant_is_rewritten_under_its_parent(tmp_path):
    """After `tags_seed.py --fold music:guitar`, #guitar and a card's `guitar` become music/guitar."""
    mod = _script()
    vault = tmp_path / "vault"
    put(vault, "00-system/tags.yaml",
        "version: 1\ntags:\n  habit: {}\n  music: {}\n  music/guitar: { variants: [guitar] }\n")
    data = tmp_path / "data"
    (data / "events").mkdir(parents=True)
    card = put(vault, "20-cards/activities/Guitar practice.md",
               "---\ntype: card\ncategory: activity\nname: Guitar practice\ntags: [habit, guitar]\n---\nbody\n")
    block_list = put(vault, "60-knowledge/notes/riffs.md", "---\ntags:\n  - guitar\n---\nnew riff #guitar\n")

    assert mod.main(["--vault", str(vault), "--data", str(data), "--events", str(data / "events"),
                     "--write"]) == 0
    assert card.read_text(encoding="utf-8") == (
        "---\ntype: card\ncategory: activity\nname: Guitar practice\ntags: [habit, music/guitar]\n---\nbody\n")
    assert block_list.read_text(encoding="utf-8") == "---\ntags:\n  - music/guitar\n---\nnew riff #music/guitar\n"
