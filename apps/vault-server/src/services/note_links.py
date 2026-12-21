"""Wikilinks in a note's body, the notes they name, and the labels to show for them.

Shared by the bot-facing routes that draw a note's links as buttons and open
them (`GET /tasks/{slug}` and `GET /tasks/{slug}/links/{i}`), so a button's label
and the note it opens are resolved by one rule.
"""
from __future__ import annotations

import re
from pathlib import Path

_WIKILINK = re.compile(r"(?<!!)\[\[([^\]]+?)\]\]")
# Folders whose notes may be named by their frontmatter `name` rather than their filename.
_NAMED_FOLDERS = ("60-knowledge", "20-cards", "40-tasks", "30-goals", "20-habits")


def wikilinks(content: str) -> list[dict]:
    """Distinct `[[target|alias]]` links in order of appearance; embeds (`![[…]]`) skipped.

    Each is `{target, alias}`, alias None when the link has none.
    """
    seen: set[str] = set()
    out: list[dict] = []
    for m in _WIKILINK.finditer(content or ""):
        target, _, alias = m.group(1).partition("|")
        target = target.strip()
        if target and target not in seen:
            seen.add(target)
            out.append({"target": target, "alias": alias.strip() or None})
    return out


def _stem(target: str) -> str:
    stem = target.split("#", 1)[0].strip().split("/")[-1]
    return stem[:-3] if stem.lower().endswith(".md") else stem


def _notes_in(vault) -> list[Path]:
    """Every note in the vault (hidden folders skipped), `60-knowledge` first."""
    root = Path(vault.vault_path)
    files = [
        p for p in root.rglob("*.md")
        if not any(part.startswith(".") for part in p.relative_to(root).parts)
    ]
    files.sort(key=lambda p: (p.relative_to(root).parts[0] != "60-knowledge", str(p)))
    return files


def _read(vault, path: Path) -> dict | None:
    try:
        return vault.read_file(str(path.relative_to(vault.vault_path)))
    except Exception:  # an unreadable file names nothing
        return None


def resolve_note(vault, target: str, *, notes: list[Path] | None = None) -> dict | None:
    """The note a link names, as `vault.read_file` gives it, or None.

    By filename first, anywhere in the vault with `60-knowledge` searched first (a
    name written with spaces also matches its hyphenated filename, as
    `read_knowledge` reads it); then by frontmatter `name` in the knowledge, card,
    task, goal and habit folders. `notes` is `_notes_in(vault)`, when the caller
    resolves several links at once.
    """
    stem = _stem(target)
    if not stem:
        return None
    want = stem.casefold()
    wanted_stems = {want, want.replace(" ", "-")}
    root = Path(vault.vault_path)
    files = _notes_in(vault) if notes is None else notes
    for p in files:
        if p.stem.casefold() in wanted_stems:
            note = _read(vault, p)
            if note is not None:
                return note
    for p in files:
        if p.relative_to(root).parts[0] not in _NAMED_FOLDERS:
            continue
        note = _read(vault, p)
        if note is not None and note_title(note).casefold() == want:
            return note
    return None


def stem_label(target: str) -> str:
    """A filename in words, sentence case: `some-unknown-note` → `Some unknown note`."""
    words = _stem(target).replace("-", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def note_title(note: dict | None) -> str:
    return str((note or {}).get("metadata", {}).get("name") or "").strip()


def link_labels(vault, content: str) -> list[dict]:
    """Each distinct wikilink as `{target, label}`: the link's alias, else the note's
    frontmatter `name`, else the filename in words."""
    links = wikilinks(content)
    notes = _notes_in(vault) if any(link["alias"] is None for link in links) else []
    out = []
    for link in links:
        label = (link["alias"]
                 or note_title(resolve_note(vault, link["target"], notes=notes))
                 or stem_label(link["target"]))
        out.append({"target": link["target"], "label": label})
    return out
