"""Seed memory cards: `Me`, and people the vault and the ledger already mention.

    python scripts/cards_bootstrap.py            # print the candidates, write nothing
    python scripts/cards_bootstrap.py --write    # create 20-cards/Me.md and one person card each

Candidates come from two places:
  - knowledge notes under 60-knowledge/notes/ tagged `people`, `person` or `contacts`;
  - ledger block names (data/events/{date}.json) of the form "with <Name>" or
    "<Name>'s place", where <Name> is one or two capitalised words (lowercase words
    are skipped: "with the team", "with bob") seen on at least 3 distinct days.
A name that already resolves to a card is left out.

Written cards are proposals in file form: `inferred: [name]` and a body saying where
the name came from. Edit or delete them in Obsidian. Nothing is overwritten.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

import frontmatter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # apps/vault-server

from src.config import settings  # noqa: E402
from src.services.cards.index import CardIndex  # noqa: E402
from src.services.cards.model import name_key, validate_metadata  # noqa: E402
from src.services.cards.store import CARDS_FOLDER, CardStore, CardWriteError  # noqa: E402
from src.services.vault_service import VaultService  # noqa: E402

NOTES_FOLDER = "60-knowledge/notes"
PEOPLE_TAGS = frozenset({"people", "person", "contacts"})
MIN_DAYS = 3
ME = "Me"

_WORD = r"[^\W\d_]+(?:-[^\W\d_]+)*"
# "with Alex", "with Éva Cohen", "with Alex and Bob" (the group keeps up to two words).
_WITH = re.compile(rf"(?<!\w)with\s+({_WORD}(?:\s+{_WORD})?)", re.IGNORECASE)
# "Tali's place", "at Tali's place" (the group keeps up to two words before 's).
_PLACE_OF = re.compile(rf"(?<!\w)((?:{_WORD}\s+)?{_WORD})['’]s\s+place\b", re.IGNORECASE)


class Candidate(NamedTuple):
    category: str
    name: str
    evidence: list[str]


def names_in(text: str) -> list[str]:
    """Person names a block name implies, in the order written."""
    found: list[str] = []
    for m in _WITH.finditer(text):
        lead: list[str] = []
        for word in m.group(1).split():          # the leading run of capitalised words
            if not word[:1].isupper():
                break
            lead.append(word)
        if lead:
            found.append(" ".join(lead))
    for m in _PLACE_OF.finditer(text):
        words = m.group(1).split()
        tail: list[str] = []
        for word in reversed(words):             # the trailing run of capitalised words
            if not word[:1].isupper():
                break
            tail.insert(0, word)
        if tail:
            found.append(" ".join(tail))
    return found


def _note_candidates(vault_path: Path) -> dict[str, tuple[str, list[str]]]:
    out: dict[str, tuple[str, list[str]]] = {}
    for path in sorted((vault_path / NOTES_FOLDER).glob("*.md")):
        try:
            post = frontmatter.load(path)
        except Exception:
            continue
        tags = post.metadata.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        if not PEOPLE_TAGS & {str(t).strip().lower() for t in tags}:
            continue
        name = str(post.metadata.get("name") or path.stem).strip()
        if name:
            out.setdefault(name_key(name), (name, []))[1].append(path.relative_to(vault_path).as_posix())
    return out


def _ledger_candidates(events_path: Path) -> dict[str, tuple[str, list[str]]]:
    days: dict[str, tuple[str, set[str]]] = {}
    for path in sorted(events_path.glob("*.json")) if events_path.is_dir() else []:
        try:
            events = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for event in events if isinstance(events, list) else []:
            if not isinstance(event, dict) or not isinstance(event.get("name"), str):
                continue
            for name in names_in(event["name"]):
                days.setdefault(name_key(name), (name, set()))[1].add(path.stem)
    return {key: (name, sorted(dates)) for key, (name, dates) in days.items() if len(dates) >= MIN_DAYS}


def candidates(vault_path: Path, events_path: Path) -> list[Candidate]:
    merged: dict[str, tuple[str, list[str]]] = _note_candidates(Path(vault_path))
    for key, (name, dates) in _ledger_candidates(Path(events_path)).items():
        merged.setdefault(key, (name, []))[1].extend(dates)
    index = CardIndex(Path(vault_path))
    return [
        Candidate("person", name, evidence)
        for _key, (name, evidence) in sorted(merged.items())
        if not index.candidates(name)
    ]


def _write_me(vault: VaultService, index: CardIndex, today: str) -> bool:
    """Create 20-cards/Me.md (the top of the folder, which the store never writes to)."""
    if index.candidates(ME) or (vault.vault_path / CARDS_FOLDER / f"{ME}.md").exists():
        return False
    meta = {"type": "card", "category": "person", "name": ME, "status": "active",
            "created": today, "updated": today}
    problems = validate_metadata(meta, folder=None)
    if problems:
        raise RuntimeError("; ".join(problems))
    vault.write_file(f"{CARDS_FOLDER}/{ME}.md", meta, "")
    index.refresh(force=True)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--vault", type=Path, default=None, help="vault root (default: VAULT_PATH)")
    ap.add_argument("--events", type=Path, default=None, help="events folder (default: EVENTS_DATA_PATH)")
    args = ap.parse_args(argv)
    vault_path = args.vault or settings.vault_path
    events_path = args.events or settings.events_data_path

    vault = VaultService(vault_path, settings.vault_timezone)
    index = CardIndex(vault.vault_path)
    found = candidates(vault.vault_path, events_path)
    me_missing = not index.candidates(ME) and not (vault.vault_path / CARDS_FOLDER / f"{ME}.md").exists()

    if me_missing:
        print(f"person\t{ME}\t(the owner's own card)")
    for c in found:
        print(f"{c.category}\t{c.name}\t{', '.join(c.evidence)}")
    if not args.write:
        return 0

    today = datetime.now(ZoneInfo(settings.vault_timezone)).date()
    created = _write_me(vault, index, today.isoformat())
    print(f"{'created' if created else 'kept'} {CARDS_FOLDER}/{ME}.md")
    store = CardStore(vault, index)
    wrote = 0
    for c in found:
        try:
            store.create(c.category, c.name, {"inferred": ["name"]},
                         f"Seeded from: {', '.join(c.evidence)}", today=today)
            wrote += 1
        except CardWriteError as e:
            print(f"skipped {c.name!r}: {e.message}")
    print(f"wrote {wrote} cards")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
