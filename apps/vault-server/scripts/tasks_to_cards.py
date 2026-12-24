"""Turn the old task files into task cards (memory cards, step 4).

    python scripts/tasks_to_cards.py                          # print what would happen, write nothing
    python scripts/tasks_to_cards.py --write                  # create the cards, move the originals
    python scripts/tasks_to_cards.py --skip "Old idea"        # leave that file where it is
    python scripts/tasks_to_cards.py --as-activity "Guitar"   # a card without the `task` tag or task fields

Every file in 40-tasks/active/ becomes a card in 20-cards/activities/, named by its
`name`, tagged `task` (and its old `category`):

    due_date -> due, category -> a tag, priority, tokens_on_completion, google_event_id
    and the body are kept; scheduled_at, due_soft and any other old field are dropped
    (a planned date is a plan block in the ledger, not a field).

With --write the original is moved to 40-tasks/migrated/ (never deleted: the vault may hold
uncommitted work). A file whose card name already exists is reported and left in place, so
the script can be re-run. Skipped files stay in 40-tasks/active/. 40-tasks/archive/ is not read.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import frontmatter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # apps/vault-server

from src.config import settings  # noqa: E402
from src.services.cards.index import CardIndex  # noqa: E402
from src.services.cards.model import name_key  # noqa: E402
from src.services.cards.store import CardStore, CardWriteError  # noqa: E402
from src.services.cards.task_rules import DEFAULT_PRIORITY, as_date  # noqa: E402
from src.services.cards.taskbook import DEFAULT_TOKENS, TASK_TAG  # noqa: E402
from src.services.vault_service import VaultService  # noqa: E402

ACTIVE_FOLDER = "40-tasks/active"
MIGRATED_FOLDER = "40-tasks/migrated"

# Old fields that become something on the card (or are the store's own); the rest are dropped.
_CARRIED = frozenset({
    "type", "name", "status", "created", "updated", "due_date", "category", "tags",
    "priority", "tokens_on_completion", "google_event_id",
})


@dataclass
class Plan:
    file: str                                   # path relative to the vault
    action: str                                 # task | activity | skip
    name: str
    fields: dict = field(default_factory=dict)
    body: str = ""
    dropped: list[str] = field(default_factory=list)
    reason: str = ""


def _int(value, default: int, low: int | None = None, high: int | None = None) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    if (low is not None and number < low) or (high is not None and number > high):
        return default
    return number


def _tags(meta: dict, *, task: bool) -> list[str]:
    tags: list[str] = [TASK_TAG] if task else []
    old = meta.get("tags") or []
    wanted = [meta.get("category"), *([old] if isinstance(old, str) else old)]
    for tag in wanted:
        tag = str(tag or "").strip().lstrip("#")
        # An old file may already list `task` among its tags; an activity must not keep it,
        # or it would be a task card after all.
        if tag and tag not in tags and (task or tag != TASK_TAG):
            tags.append(tag)
    return tags


def plan_file(path: Path, vault_path: Path, *, as_activity: bool) -> Plan:
    rel = path.relative_to(vault_path).as_posix()
    post = frontmatter.load(path)
    meta = post.metadata
    name = str(meta.get("name") or path.stem).strip()
    fields: dict = {"tags": _tags(meta, task=not as_activity)}
    dropped = sorted(k for k in meta if k not in _CARRIED)
    if meta.get("google_event_id"):
        fields["google_event_id"] = str(meta["google_event_id"])
    if as_activity:
        dropped += [k for k in ("due_date", "priority", "tokens_on_completion") if meta.get(k) not in (None, "")]
    else:
        fields["priority"] = _int(meta.get("priority"), DEFAULT_PRIORITY, 1, 5)
        fields["tokens_on_completion"] = _int(meta.get("tokens_on_completion"), DEFAULT_TOKENS, 0)
        due = as_date(meta.get("due_date"))
        if due is not None:
            fields["due"] = due
    return Plan(rel, "activity" if as_activity else "task", name, fields, post.content, dropped)


def plan_all(vault_path: Path, index: CardIndex, skip: set[str], as_activity: set[str]) -> list[Plan]:
    plans: list[Plan] = []
    seen: set[str] = set()
    for path in sorted((vault_path / ACTIVE_FOLDER).glob("*.md")):
        try:
            plan = plan_file(path, vault_path, as_activity=False)
        except Exception as e:                  # an unreadable file is reported, never fatal
            rel = path.relative_to(vault_path).as_posix()
            plans.append(Plan(rel, "skip", path.stem, reason=f"unreadable: {e}"))
            continue
        wanted = {name_key(plan.name), name_key(path.stem)}
        if wanted & skip:
            plan.action, plan.reason = "skip", "--skip"
        elif wanted & as_activity:
            plan = plan_file(path, vault_path, as_activity=True)
        if plan.action != "skip" and (index.candidates(plan.name) or name_key(plan.name) in seen):
            plan.action, plan.reason = "skip", "a card of that name exists"
        if plan.action != "skip":
            seen.add(name_key(plan.name))
        plans.append(plan)
    return plans


def describe(plan: Plan) -> str:
    line = f"{plan.file} → {plan.action}  {plan.name}"
    if plan.action != "skip":
        due = plan.fields.get("due")
        line += (f"  due={due.isoformat() if due else '—'} priority={plan.fields.get('priority', '—')}"
                 f" tags={','.join(plan.fields['tags']) or '—'}")
    if plan.reason:
        line += f"  ({plan.reason})"
    if plan.dropped:
        line += f"  dropped: {', '.join(plan.dropped)}"
    return line


def _move_original(vault_path: Path, rel: str) -> str:
    source = vault_path / rel
    target_dir = vault_path / MIGRATED_FOLDER
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name
    n = 2
    while target.exists():
        target = target_dir / f"{source.stem}-{n}{source.suffix}"
        n += 1
    source.rename(target)
    return target.relative_to(vault_path).as_posix()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--skip", nargs="+", default=[], metavar="NAME", help="leave these files alone")
    ap.add_argument("--as-activity", nargs="+", default=[], metavar="NAME",
                    help="make these plain activity cards, not tasks")
    ap.add_argument("--vault", type=Path, default=None, help="vault root (default: VAULT_PATH)")
    args = ap.parse_args(argv)

    vault = VaultService(args.vault or settings.vault_path, settings.vault_timezone)
    index = CardIndex(vault.vault_path)
    plans = plan_all(vault.vault_path, index, {name_key(n) for n in args.skip},
                     {name_key(n) for n in args.as_activity})
    for plan in plans:
        print(describe(plan))
    if not args.write:
        return 0

    today = datetime.now(ZoneInfo(settings.vault_timezone)).date()
    store = CardStore(vault, index)
    wrote = kept = 0
    for plan in plans:
        if plan.action == "skip":
            kept += 1
            continue
        try:
            store.create("activity", plan.name, plan.fields, plan.body, today=today)
        except CardWriteError as e:
            print(f"not migrated {plan.file}: {e.message}")
            kept += 1
            continue
        print(f"{plan.file} → {_move_original(vault.vault_path, plan.file)}")
        wrote += 1
    print(f"wrote {wrote} cards, left {kept} files in {ACTIVE_FOLDER}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
