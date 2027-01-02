"""Propose the owner's tag list, 00-system/tags.yaml, from the tags in real use (tags spec §8).

    python scripts/tags_seed.py                          # print the proposed list, write nothing
    python scripts/tags_seed.py --out tags-draft.yaml    # save it as a draft to edit
    python scripts/tags_seed.py --write --from tags-draft.yaml   # install the reviewed draft
    python scripts/tags_seed.py --fold music:guitar,piano --out tags-draft.yaml   # nest tags

What it reads: every note's frontmatter `tags` and inline `#tags` (read as tag search reads them:
code, URLs and wikilinks do not count), outside the folders tag search never scans (conversation
logs, templates, skills, scripts, media). Counts are notes, shown as comments.

What it proposes:
  * variants grouped under one tag: a known variant under its tag (`KNOWN_VARIANTS`:
    development and developing under dev, learning under learn, …), else a plural under its
    singular, an -ing or -ment form under its stem, but only when that tag is in use too (or
    listed anyway, below). The group's tag is the
    stem, spelled as first used, by the note's `created` date (else a date in its file name);
  * every parent of a nested tag (`explore` for `explore/watch`);
  * always listed: the system tags (habit, task, daily, goal, moc), `green` (reserved), every
    time-matrix key (activities and categories, so the matrix check passes), the Workbench's main
    tags (explore, idea, create, dev) and the Explore board's columns (explore/watch, read,
    listen, play), which tags_cleanup.py writes. These are never made a variant of something else:
    a used form that reduces to one goes under it (`meeting` under a matrix key `meetings`);
  * `about` lines for the system tags, `green`, and drafts for explore, idea, create and dev
    (marked `draft` in the comment: edit them). No model is called;
  * `--fold PARENT:a,b,c` (repeatable) nests tags: each `a` becomes `PARENT/a` with `a` as its
    variant, so tags_cleanup.py rewrites #a to #PARENT/a. A flat `a` in the list goes, its own
    variants carried over; a child not in use is listed anyway; a hyphenated child also takes
    its forms without the hyphen and with an underscore; the parent is added if missing.

The dry run and --out write nothing in the vault. --out refuses to overwrite an existing file
without --force, and never writes the installed list itself. --write installs a draft as it is
(comments kept) after checking it is a valid list; it refuses to replace an existing list without
--force, and with --force first copies the old one to <data>/backups/tags-seed-<stamp>/tags.yaml.
Exit status: 0 done, 1 refused (exists, invalid), 2 wrong arguments.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import frontmatter
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # apps/vault-server

from src.config import settings  # noqa: E402
from src.services.tag_search import _frontmatter_tags, _vault_notes, inline_tags  # noqa: E402
from src.services.tags import (  # noqa: E402
    SYSTEM_TAGS, TAGS_FILE, TIME_MATRIX_FILE, TagList, TagListError, _parse,
)
from src.services.time_matrix import TimeMatrixError, load_time_matrix  # noqa: E402
from src.services.vault_service import _replace_atomically  # noqa: E402

GREEN = "green"
ABOUT = {
    "habit": "system: a habit",
    "task": "system: a task",
    "daily": "system: a daily note",
    "goal": "system: a goal",
    "moc": "system: a map of content",
    GREEN: "reserved; kept on a block, never routed",
}
DRAFT_ABOUT = {
    "explore": "input: taking in what others made, by channel",
    "idea": "processing: own thoughts, drafts that may grow",
    "create": "output: making something",
    "dev": "software work: day job and own projects",
    # The Explore board's columns, named as the lists they are, so "my watch list" reads as
    # explore/watch (ruling R11).
    "explore/watch": "the watch list: films, videos",
    "explore/read": "the reading list: books, articles",
    "explore/listen": "music and podcasts to listen to",
    "explore/play": "games to play",
}
BOARD_TAGS = ("explore/watch", "explore/read", "explore/listen", "explore/play")
# Variants the stem rules miss or would put elsewhere (`development` reduces to `develop`),
# applied when the tag on the right is in use or listed anyway. They win over the rules.
KNOWN_VARIANTS = {
    "development": "dev",
    "developing": "dev",
    "learning": "learn",
    "tasks": "task",
    "ideas": "idea",
    "notes": "note",
    "articles": "article",
    "reviews": "review",
}

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_NO_DATE = "9999-99-99"


def _fold(tag: str) -> str:
    return str(tag or "").strip().lstrip("#").strip().casefold()


def _scalar(value: str) -> str:
    """`value` as a YAML scalar, quoted only when it must be."""
    return yaml.safe_dump([value], allow_unicode=True, default_flow_style=True, width=1 << 30).strip()[1:-1]


# -- reading the vault -----------------------------------------------------


@dataclass
class Usage:
    notes: dict[str, set[str]] = field(default_factory=dict)            # fold -> notes using it
    first: dict[str, tuple[str, int, str]] = field(default_factory=dict)   # spelling -> (date, order, spelling)
    scanned: int = 0

    def add(self, spelling: str, rel: str, when: str, order: int) -> None:
        spelling = str(spelling).strip().lstrip("#").strip()
        if not spelling:
            return
        self.notes.setdefault(spelling.casefold(), set()).add(rel)
        seen = self.first.get(spelling)
        if seen is None or (when, order) < seen[:2]:
            self.first[spelling] = (when, order, spelling)

    def count(self, fold: str) -> int:
        return len(self.notes.get(fold, ()))

    def first_spelling(self, fold: str) -> str | None:
        found = [v for s, v in self.first.items() if s.casefold() == fold]
        return min(found)[2] if found else None


def _when(meta: dict, path: Path) -> str:
    created = meta.get("created")
    if created is not None and (m := _DATE.match(str(created))):
        return m.group(0)
    if m := _DATE.search(path.stem):
        return m.group(0)
    return _NO_DATE


def read_usage(vault_path: Path) -> Usage:
    usage = Usage()
    for order, (path, rel) in enumerate(_vault_notes(vault_path, set())):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            print(f"note: could not read {rel}, skipped", file=sys.stderr)
            continue
        usage.scanned += 1
        try:
            post = frontmatter.loads(text)
            meta, body = dict(post.metadata), post.content
        except Exception:
            meta, body = {}, text
        when = _when(meta, path)
        for tag in (*_frontmatter_tags(meta), *inline_tags(body)):
            usage.add(tag, rel, when, order)
    return usage


def matrix_keys(vault_path: Path) -> list[str]:
    path = vault_path / TIME_MATRIX_FILE
    if not path.exists():
        print(f"note: no {TIME_MATRIX_FILE}, so no matrix keys were added", file=sys.stderr)
        return []
    try:
        matrix = load_time_matrix(path)
    except TimeMatrixError as e:
        print(f"note: {TIME_MATRIX_FILE} unreadable ({e}), so no matrix keys were added", file=sys.stderr)
        return []
    return list(dict.fromkeys([*matrix.activities, *matrix.categories]))


# -- grouping --------------------------------------------------------------


def stem_candidates(tag: str) -> list[str]:
    """The forms `tag` may be a variant of, by the known table: plural → singular, -ing and
    -ment forms → stem. Only ever shorter than `tag`."""
    out: list[str] = []
    if tag.endswith("ies") and len(tag) > 4:
        out.append(tag[:-3] + "y")
    if tag.endswith("es") and tag[:-2].endswith(("s", "x", "z", "ch", "sh")):
        out.append(tag[:-2])
    if tag.endswith("s") and not tag.endswith(("ss", "us", "is")) and len(tag) > 3:
        out.append(tag[:-1])
    if tag.endswith("ing") and len(tag) > 5:
        base = tag[:-3]
        out += [base, base + "e"]
        if len(base) > 2 and base[-1] == base[-2]:
            out.append(base[:-1])
    if tag.endswith("ment") and len(tag) > 6:
        out.append(tag[:-4])
    return out


@dataclass
class Entry:
    key: str
    about: str | None = None
    variants: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)    # comment parts


def propose(usage: Usage, matrix: list[str], folds: list[tuple[str, list[str]]] = ()) -> dict[str, Entry]:
    """The proposed list: canonical key -> entry. `folds`: (parent, children) to nest."""
    always: dict[str, str] = {}               # fold -> spelling, for the tags listed whatever their use
    for key in (*sorted(SYSTEM_TAGS), GREEN, *DRAFT_ABOUT, *BOARD_TAGS, *matrix):
        always.setdefault(_fold(key), key)
    used = set(usage.notes)
    known = used | set(always)

    parent_of: dict[str, str] = {}
    for variant, tag in KNOWN_VARIANTS.items():
        if variant in used and tag in known and variant not in always:
            parent_of[variant] = tag
    # A listed-anyway tag is never a variant; a used form it reduces to goes under it instead,
    # before anything else can claim that form (`meeting` under `meetings`, not under `meet`).
    for key in sorted(always):
        for stem in stem_candidates(key):
            if stem in used and stem not in always and stem not in parent_of:
                parent_of[stem] = key
                break
    for tag in sorted(used - set(always)):
        if tag in parent_of:
            continue
        for stem in stem_candidates(tag):
            if stem in known:
                parent_of[tag] = stem
                break

    def root(tag: str) -> str:
        while tag in parent_of:
            tag = parent_of[tag]
        return tag

    groups: dict[str, list[str]] = {}
    for tag in sorted(known):
        groups.setdefault(root(tag), []).append(tag)

    entries: dict[str, Entry] = {}
    for top, members in groups.items():
        key = always.get(top) or usage.first_spelling(top) or top
        variants = sorted(m for m in members if m != top)
        entry = Entry(key, variants=variants)
        total = len(set().union(*(usage.notes.get(m, set()) for m in members)))
        part = f"{total} note" + ("" if total == 1 else "s")
        if variants:
            part += " (" + ", ".join(f"{v} {usage.count(v)}" for v in variants) + ")"
        entry.notes.append(part)
        entries[key] = entry

    for parent, children in folds:
        _fold_under(entries, parent, children)

    # Parents of nested tags.
    folds = {_fold(k): k for k in entries}
    folds.update({v: k for k, e in entries.items() for v in e.variants})
    for key in list(entries):
        parts = key.split("/")
        for i in range(len(parts) - 1, 0, -1):
            parent = "/".join(parts[:i])
            if _fold(parent) not in folds:
                entries[parent] = Entry(parent, notes=["0 notes", "parent"])
                folds[_fold(parent)] = parent

    matrix_folds = {_fold(k) for k in matrix}
    for key, entry in entries.items():
        fold = _fold(key)
        if fold in ABOUT:
            entry.about = ABOUT[fold]
        elif fold in DRAFT_ABOUT:
            entry.about = DRAFT_ABOUT[fold]
            entry.notes.append("draft about: edit")
        if fold in matrix_folds:
            entry.notes.append("time matrix")
        if key in BOARD_TAGS:
            entry.notes.append("Explore board column")
    return entries


def _fold_under(entries: dict[str, Entry], parent: str, children: list[str]) -> None:
    """Each child becomes `parent/child` with the child as its variant (ruling R14)."""
    for child in children:
        want = _fold(child)
        key = f"{parent}/{child}"
        variants = [want]
        if "-" in want:
            variants += [want.replace("-", "_"), want.replace("-", "")]
        notes: list[str] = []
        about = None
        for name in [k for k in entries if _fold(k) == want]:   # the flat tag goes
            flat = entries.pop(name)
            variants += flat.variants
            notes += flat.notes
            about = about or flat.about
        held = {v for v in variants}
        for other in entries.values():   # a variant belongs to one tag only
            other.variants = [v for v in other.variants if v not in held]
        existing = next((k for k in entries if _fold(k) == _fold(key)), None)
        entry = entries.pop(existing) if existing else Entry(key)
        entry.key = existing or key
        entry.variants = sorted(set(entry.variants) | held)
        entry.about = entry.about or about
        entry.notes = (entry.notes or notes or ["0 notes"]) + [f"folded under {parent}"]
        entries[entry.key] = entry


def parse_fold(spec: str) -> tuple[str, list[str]]:
    """`PARENT:a,b,c` → (parent, [a, b, c]); ValueError when it is not that."""
    parent, sep, rest = spec.partition(":")
    parent = parent.strip().strip("/").lstrip("#")
    children = [c.strip().lstrip("#") for c in rest.split(",") if c.strip().lstrip("#")]
    if not sep or not parent or not children or any("/" in c for c in children):
        raise ValueError(f"--fold wants PARENT:a,b,c, got {spec!r}")
    return parent, children


def render(entries: dict[str, Entry], usage: Usage) -> str:
    lines = [
        f"# Draft tag list from scripts/tags_seed.py, {datetime.now():%Y-%m-%d}, notes read: {usage.scanned}.",
        "# Counts are notes using the tag (and each variant). Edit it, then install it with",
        "#   python scripts/tags_seed.py --write --from <this file>",
        "version: 1",
        "tags:",
    ]
    for key in sorted(entries, key=lambda k: (k.casefold(), k)):
        entry = entries[key]
        comment = "  # " + ", ".join(entry.notes)
        if not entry.about and not entry.variants:
            lines.append(f"  {_scalar(key)}: {{}}{comment}")
            continue
        lines.append(f"  {_scalar(key)}:{comment}")
        if entry.about:
            lines.append(f"    about: {_scalar(entry.about)}")
        if entry.variants:
            lines.append(f"    variants: [{', '.join(_scalar(v) for v in entry.variants)}]")
    return "\n".join(lines) + "\n"


def build_draft(vault_path: Path, folds: list[tuple[str, list[str]]] = ()) -> str:
    usage = read_usage(vault_path)
    text = render(propose(usage, matrix_keys(vault_path), folds), usage)
    _parse(yaml.safe_load(text))           # never hand the owner a draft that would not load
    return text


# -- writing ---------------------------------------------------------------


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def install(source: Path, vault_path: Path, data_path: Path, force: bool) -> int:
    try:
        text = source.read_text(encoding="utf-8")
        _parse(yaml.safe_load(text))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, TagListError) as e:
        print(f"refused: {source} is not a valid tag list ({e}); nothing was written")
        return 1
    target = vault_path / TAGS_FILE
    if target.exists():
        if not force:
            print(f"refused: {target} exists; pass --force to replace it (it is backed up first)")
            return 1
        backup = data_path / "backups" / f"tags-seed-{_stamp()}"
        try:
            backup.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            raise SystemExit(f"{backup} exists: not overwriting an earlier backup; nothing was written")
        shutil.copy2(target, backup / target.name)
        print(f"backup: {backup / target.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    _replace_atomically(target, text)
    tags = TagList(vault_path)
    if not tags.active():
        print(f"warning: {target} was written but does not load; check it")
        return 1
    missing = [k for k in matrix_keys(vault_path) if tags.normalize(k) is None]
    if missing:
        print(f"warning: time-matrix keys not in the list: {', '.join(missing)}")
    if tags.normalize(GREEN) is None:
        print("warning: 'green' is not in the list, so every #green will be asked about")
    print(f"installed {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=None, help="save the draft here instead of printing it")
    ap.add_argument("--write", action="store_true", help="install the draft given with --from")
    ap.add_argument("--from", dest="source", type=Path, default=None, help="the reviewed draft to install")
    ap.add_argument("--force", action="store_true", help="replace an existing file (backed up first)")
    ap.add_argument("--fold", action="append", default=[], metavar="PARENT:a,b,c",
                    help="nest a, b, c under PARENT (PARENT/a with variant a); repeatable")
    ap.add_argument("--vault", type=Path, default=None, help="vault root (default: VAULT_PATH)")
    ap.add_argument("--data", type=Path, default=None,
                    help="data folder holding backups/ (default: beside the events data)")
    args = ap.parse_args(argv)

    vault_path = Path(args.vault or settings.vault_path)
    data_path = Path(args.data or settings.events_data_path.parent)
    if args.write:
        if args.fold:
            print("--fold shapes a draft: run it without --write, review the draft, then --write --from it")
            return 2
        if args.source is None:
            print("--write installs a reviewed draft: give it with --from PATH")
            return 2
        return install(args.source, vault_path, data_path, args.force)

    try:
        folds = [parse_fold(spec) for spec in args.fold]
    except ValueError as e:
        print(e)
        return 2
    text = build_draft(vault_path, folds)
    if args.out is None:
        sys.stdout.write(text)
        return 0
    if args.out.resolve() == (vault_path / TAGS_FILE).resolve():
        print("--out never writes the installed list: save a draft elsewhere, then --write --from it")
        return 2
    if args.out.exists() and not args.force:
        print(f"refused: {args.out} exists; pass --force to replace it")
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    _replace_atomically(args.out, text)
    print(f"draft: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
