"""Move the habit files in 20-habits/ onto habit cards (memory cards, step 2).

    python scripts/habits_to_cards.py                     # print what would happen, write nothing
    python scripts/habits_to_cards.py --write             # back up 20-habits/, make the cards, remove the files
    python scripts/habits_to_cards.py --skip "Stretch"    # leave that file where it is

Every file in 20-habits/ becomes 20-cards/activities/<name>.md:

    type: habit      -> type: card
    category: <old>  -> category: activity, and <old> becomes a tag
    tags             -> habit, <old category>, then the old tags (each once)

Every other field (streaks, last_completed, google_event_id, created, updated, aliases and
any field this script does not know) and the body with its ## Completion Log are kept as
they are: nothing is restamped. A bare-string `aliases` becomes a one-item list.

Nothing is lost:
  * with --write, 20-habits/ is first copied to <data>/backups/20-habits-<YYYYMMDD-HHMMSS-us>/,
    before anything is changed and only when there is something to do; an existing backup
    folder is never overwritten (the run stops);
  * a name or alias another card already holds is a clash: reported with the holder, the file
    stays. A name a card cannot have (`[`, `]`, `#`, `^`, `|`) or a file that fails the card
    schema is reported as kept;
  * each card is read back through a fresh card index and must equal the file field for field,
    body included; otherwise the card is taken back and the file stays;
  * a file is removed only if its bytes are still those read at the start. If it changed
    meanwhile (a completion), it is kept ("changed since copy, kept") and the card just made
    from the older copy is taken back, so the newer file stays the habit; re-run to move it;
  * 20-habits/ is removed only when it is empty.

Run it with the live server stopped: the server writes completions to these files. If it cannot
be stopped, run it while no habit is being ticked and no message or tap is sent.

Exit status: 1 when anything was kept or clashed (dry run included), 0 otherwise. A re-run
finds the cards ("has card") and writes nothing new; a file left behind by an interrupted run
whose card already equals it is removed then.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import frontmatter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # apps/vault-server

from src.config import settings  # noqa: E402
from src.services.cards.habitbook import HABIT_TAG, LEGACY_FOLDER, HabitBook  # noqa: E402
from src.services.cards.index import CardIndex  # noqa: E402
from src.services.cards.model import card_filename, name_key, validate_metadata  # noqa: E402
from src.services.cards.store import CARDS_FOLDER, CardStore, CardWriteError  # noqa: E402
from src.services.vault_service import VaultService, _replace_atomically  # noqa: E402

CARD_FOLDER = f"{CARDS_FOLDER}/activities"
# Old fields the card changes; every other field is carried as it is.
_REPLACED = ("type", "category", "tags")
_SHOWN = frozenset({*_REPLACED, "name"})
_TROUBLE = ("clash", "kept")


@dataclass
class Plan:
    file: str                                   # path relative to the vault
    action: str                                 # card | has card | skip | clash | kept
    name: str
    raw: bytes = b""                            # the file's bytes as read at the start
    meta: dict = field(default_factory=dict)    # the card's whole frontmatter
    body: str = ""
    target: str = ""                            # the card's path relative to the vault
    holder: str = ""                            # on a clash: "<card name> (<category>)"
    reason: str = ""

    @property
    def kept_fields(self) -> list[str]:
        return sorted(k for k in self.meta if k not in _SHOWN)


def card_tags(old: dict) -> list[str]:
    tags: list[str] = [HABIT_TAG]
    raw = old.get("tags") or []
    for tag in [old.get("category"), *([raw] if isinstance(raw, str) else raw)]:
        tag = str(tag or "").strip().lstrip("#")
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def card_meta(old: dict) -> dict:
    meta: dict = {"type": "card", "category": "activity"}
    for key, value in old.items():
        if key not in _REPLACED:
            meta[key] = value
    if isinstance(meta.get("aliases"), str):
        meta["aliases"] = [meta["aliases"]]
    meta["tags"] = card_tags(old)
    return meta


def read_plan(path: Path, vault_path: Path) -> Plan:
    rel = path.relative_to(vault_path).as_posix()
    try:
        raw = path.read_bytes()
        post = frontmatter.loads(raw.decode("utf-8"))
    except Exception as e:                      # an unreadable file is reported, never fatal
        return Plan(rel, "kept", path.stem, reason=f"unreadable: {type(e).__name__}: {e}")
    old = dict(post.metadata)
    name = str(old.get("name") or "").strip()
    plan = Plan(rel, "card", name or path.stem, raw, card_meta(old), post.content)
    if not name:
        plan.action, plan.reason = "kept", "no name"
    else:
        plan.target = f"{CARD_FOLDER}/{card_filename(name)}"
    return plan


def _holder(card) -> str:
    return f"{card.name} ({card.category})"


def _has_card(plan: Plan, index: CardIndex) -> bool:
    """The card this file would become is already there, equal to it (an interrupted run)."""
    return any(c.path == plan.target and HabitBook.is_habit(c) and c.meta == plan.meta and c.body == plan.body
               for c in index.all(include_retired=True))


def plan_all(vault_path: Path, index: CardIndex, store: CardStore, skip: set[str]) -> list[Plan]:
    plans: list[Plan] = []
    claimed: dict[str, str] = {}
    for path in sorted((vault_path / LEGACY_FOLDER).glob("*.md")):
        plan = read_plan(path, vault_path)
        plans.append(plan)
        if plan.action != "card":
            continue
        if {name_key(plan.name), name_key(path.stem)} & skip:
            plan.action = "skip"
            continue
        try:
            store._check_name(plan.name)        # the store's own name rules
        except CardWriteError as e:
            plan.action, plan.reason = "kept", e.message
            continue
        problems = validate_metadata(plan.meta, folder="activities")
        if problems:
            plan.action, plan.reason = "kept", "; ".join(problems)
            continue
        if _has_card(plan, index):
            plan.action = "has card"
            continue
        names = [plan.name, *map(str, plan.meta.get("aliases") or [])]
        for text in names:                      # names free across every card, and this run's
            holders = index.candidates(text)
            if name_key(text) in claimed:
                plan.action, plan.holder = "clash", claimed[name_key(text)]
            elif holders:
                plan.action, plan.holder = "clash", _holder(holders[0])
            if plan.action == "clash":
                break
        if plan.action == "clash":
            continue
        if (vault_path / plan.target).exists():
            plan.action, plan.reason = "kept", f"{plan.target} exists and is not a card of that name"
            continue
        for text in names:
            claimed[name_key(text)] = f"{plan.name} (activity)"
    return plans


def describe(plan: Plan) -> str:
    action = f"clash {plan.holder}" if plan.action == "clash" else plan.action
    line = f"{plan.file} → {action}  {plan.name}"
    if plan.action in ("card", "clash"):
        line += f"  tags={','.join(plan.meta['tags'])}  kept: {', '.join(plan.kept_fields)}"
    if plan.reason:
        line += f"  ({plan.reason})"
    return line


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def backup_folder(source: Path, data_path: Path) -> Path:
    """A copy of 20-habits/ under <data>/backups/; never replaces an earlier backup."""
    target = data_path / "backups" / f"{LEGACY_FOLDER}-{_stamp()}"
    if target.exists():
        raise SystemExit(f"{target} exists: not overwriting an earlier backup; nothing was written")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    return target


def write_card(vault_path: Path, rel: str, meta: dict, body: str) -> None:
    """The card's exact frontmatter, atomically. Not `write_file`, which restamps `updated`."""
    post = frontmatter.Post(body)
    post.metadata.update(meta)
    target = vault_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    _replace_atomically(target, frontmatter.dumps(post))


def reads_back_equal(vault_path: Path, plan: Plan) -> bool:
    fresh = CardIndex(vault_path, timezone=settings.vault_timezone)
    card = next((c for c in fresh.all(include_retired=True) if c.path == plan.target), None)
    return card is not None and card.meta == plan.meta and card.body == plan.body


def remove_original(path: Path, raw: bytes) -> bool:
    """Remove the file only if it still holds the bytes read at the start."""
    if path.read_bytes() != raw:
        return False
    path.unlink()
    return True


def take_back(path: Path, written: bytes) -> bool:
    """Remove a card this run made, unless something has written to it since."""
    if path.read_bytes() != written:
        return False
    path.unlink()
    return True


def _keep(plan: Plan, reason: str, card: Path | None = None, written: bytes = b"") -> None:
    if card is not None and not take_back(card, written):
        reason += f"; {plan.target} was changed too and is kept: merge the two by hand"
    plan.action, plan.reason = "kept", reason
    print(f"{plan.file}: {reason}")


def apply(vault_path: Path, index: CardIndex, plans: list[Plan]) -> None:
    for plan in plans:
        source = vault_path / plan.file
        if plan.action == "has card":
            if not remove_original(source, plan.raw):
                _keep(plan, "changed since copy, kept")
            continue
        if plan.action != "card":
            continue
        card = vault_path / plan.target
        if card.exists():
            _keep(plan, f"{plan.target} appeared meanwhile, kept")
            continue
        write_card(vault_path, plan.target, plan.meta, plan.body)
        index.refresh(force=True)
        written = card.read_bytes()
        if not reads_back_equal(vault_path, plan):
            _keep(plan, "the card did not read back equal to the file, kept", card, written)
        elif not remove_original(source, plan.raw):
            _keep(plan, "changed since copy, kept", card, written)
        else:
            print(f"{plan.file} → {plan.target}")
        index.refresh(force=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--skip", nargs="+", default=[], metavar="NAME", help="leave these files alone")
    ap.add_argument("--vault", type=Path, default=None, help="vault root (default: VAULT_PATH)")
    ap.add_argument("--data", type=Path, default=None,
                    help="data folder holding backups/ (default: beside the events data)")
    args = ap.parse_args(argv)

    vault = VaultService(args.vault or settings.vault_path, settings.vault_timezone)
    data_path = args.data or settings.events_data_path.parent
    index = CardIndex(vault.vault_path, timezone=settings.vault_timezone)
    store = CardStore(vault, index)
    plans = plan_all(vault.vault_path, index, store, {name_key(n) for n in args.skip})
    for plan in plans:
        print(describe(plan))

    if args.write:
        if any(p.action in ("card", "has card") for p in plans):
            print(f"backup: {backup_folder(vault.vault_path / LEGACY_FOLDER, data_path)}")
            apply(vault.vault_path, index, plans)
            legacy = vault.vault_path / LEGACY_FOLDER
            if legacy.is_dir() and not any(legacy.iterdir()):
                legacy.rmdir()
                print(f"removed {LEGACY_FOLDER}/")
        else:
            print("nothing to do")
        moved = sum(p.action in ("card", "has card") for p in plans)
        print(f"moved {moved}, left {len(plans) - moved} in {LEGACY_FOLDER}/")
    return 1 if any(p.action in _TROUBLE for p in plans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
