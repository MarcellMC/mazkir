"""Service for managing conversation history, knowledge, and graph index."""

import datetime
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import frontmatter
import pytz

from src.services.turn_trace import attach_traces, read_turn_records
from src.services.vault_service import VaultService

logger = logging.getLogger(__name__)


@dataclass
class ConversationContext:
    """Assembled context for the agent loop."""
    messages: list[dict[str, str]]
    summary: str
    vault_snapshot: str
    knowledge: str
    # The tool record for the newest reply, which has no following user
    # message in history; `handle_message` prefixes it to the incoming one.
    trailing_trace: str = ""
    # Memory cards the code chose for this message, rendered for the prompt.
    cards: str = ""
    # Paths of the cards in `cards`, so a later pick does not load one twice.
    card_paths: tuple[str, ...] = ()


class MemoryService:
    """Manages three-tier memory: conversations, vault state, and knowledge."""

    def __init__(
        self,
        vault: VaultService,
        vault_path: Path,
        timezone: str = "Asia/Jerusalem",
        logs_dir: Path | None = None,
    ):
        self.vault = vault
        self.vault_path = Path(vault_path)
        self.tz = pytz.timezone(timezone)
        # Where agent-turns.jsonl lives. None disables per-turn tool traces,
        # which is what every caller that predates Ship 3 gets.
        self.logs_dir = Path(logs_dir) if logs_dir else None
        self.window_size = 20  # messages before decay
        self.graph: dict[str, dict] = {}
        self._claude: Any = None  # Set after init for summarization

    def initialize(self) -> None:
        """Called at startup. Builds graph index."""
        self._rebuild_graph()

    # -- Conversation Management -----------------------------------------------

    def _get_conversation_path(self, chat_id: int) -> Path:
        """Get path to today's conversation file for a chat."""
        today = datetime.datetime.now(self.tz).strftime("%Y-%m-%d")
        return self.vault_path / "00-system" / "conversations" / today / f"{chat_id}.md"

    def load_conversation(self, chat_id: int) -> dict[str, Any]:
        """Load conversation history for a chat.

        Returns dict with: messages (list), summary (str), message_count (int).
        Note: items_referenced retired in P3 — no longer returned.
        """
        path = self._get_conversation_path(chat_id)

        if not path.exists():
            return {
                "messages": [],
                "summary": "",
                "message_count": 0,
            }

        post = frontmatter.load(str(path))
        metadata = dict(post.metadata)
        content = post.content

        messages = self._parse_messages(content)
        message_count = metadata.get("message_count", len(messages))
        summary = metadata.get("summary", "")

        # Apply sliding window -- return only last N messages
        if len(messages) > self.window_size:
            windowed = messages[-self.window_size:]
        else:
            windowed = messages

        return {
            "messages": windowed,
            "summary": summary,
            "message_count": message_count,
        }

    def save_turn(
        self,
        chat_id: int,
        user_msg: str,
        assistant_msg: str,
        items_referenced: list[str],
    ) -> None:
        """Append a user/assistant exchange to the conversation file."""
        path = self._get_conversation_path(chat_id)
        now = datetime.datetime.now(self.tz)
        time_str = now.strftime("%H:%M")

        # items_referenced retired in P3 — kwarg kept for back-compat, ignored
        if path.exists():
            post = frontmatter.load(str(path))
            metadata = dict(post.metadata)
            existing_content = post.content
            # Drop items_referenced from existing metadata on next write
            metadata.pop("items_referenced", None)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            metadata = {
                "type": "conversation",
                "chat_id": chat_id,
                "date": now.strftime("%Y-%m-%d"),
                "started": now.isoformat(),
                "last_active": now.isoformat(),
                "message_count": 0,
                "summary": "",
                "tags": [],
            }
            existing_content = ""

        # Append messages
        new_content = existing_content
        if new_content and not new_content.endswith("\n"):
            new_content += "\n"
        new_content += f"\n### {time_str} [user]\n{user_msg}\n"
        new_content += f"\n### {time_str} [assistant]\n{assistant_msg}\n"

        # Update metadata
        metadata["last_active"] = now.isoformat()
        metadata["message_count"] = metadata.get("message_count", 0) + 2

        # Write file
        post = frontmatter.Post(new_content, **metadata)
        path.write_text(frontmatter.dumps(post), encoding="utf-8")

    def _parse_messages(self, content: str, with_time: bool = False) -> list[dict[str, str]]:
        """Parse conversation markdown into message dicts; `with_time` adds each one's "HH:MM"."""
        messages = []
        pattern = r"### (\d{2}:\d{2}) \[(user|assistant)\]\n(.*?)(?=\n### \d{2}:\d{2} \[|$)"
        for match in re.finditer(pattern, content, re.DOTALL):
            role = match.group(2)
            text = match.group(3).strip()
            if text:
                messages.append({"role": role, "content": text, **({"time": match.group(1)} if with_time else {})})
        return messages

    # -- Conversation Decay (Task 10) ------------------------------------------

    def summarize_and_decay(self, chat_id: int) -> None:
        """If conversation exceeds window, summarize oldest messages."""
        path = self._get_conversation_path(chat_id)
        if not path.exists():
            return

        post = frontmatter.load(str(path))
        metadata = dict(post.metadata)
        content = post.content

        messages = self._parse_messages(content, with_time=True)
        if len(messages) <= self.window_size:
            return

        # Split: oldest half gets summarized, newest half stays
        cutoff = len(messages) // 2
        old_messages = messages[:cutoff]
        keep_messages = messages[cutoff:]

        # Summarize old messages
        existing_summary = metadata.get("summary", "")
        new_summary = self._summarize_messages(existing_summary, old_messages)

        # Rebuild content with only kept messages, each at the time it was
        # said: stamping them with now (2026-12-02) put a whole day's kept
        # messages at 16:49, and the location context reads these times.
        lines = []
        for msg in keep_messages:
            lines.append(f"\n### {msg['time']} [{msg['role']}]\n{msg['content']}\n")

        metadata["summary"] = new_summary
        post = frontmatter.Post("\n".join(lines), **metadata)
        path.write_text(frontmatter.dumps(post), encoding="utf-8")

    def _summarize_messages(
        self, existing_summary: str, messages: list[dict],
    ) -> str:
        """Summarize messages into a compact summary string."""
        if not self._claude:
            # Fallback: concatenate message contents
            parts = []
            if existing_summary:
                parts.append(existing_summary)
            for msg in messages:
                parts.append(f"[{msg['role']}] {msg['content']}")
            return "; ".join(parts)[:500]

        msg_text = "\n".join(
            f"[{m['role']}]: {m['content']}" for m in messages
        )
        prompt = (
            "Summarize this conversation concisely in 2-3 sentences. "
            "Preserve key facts: what items were discussed, created, completed, or modified.\n\n"
            f"Previous summary: {existing_summary or 'None'}\n\n"
            f"Messages to summarize:\n{msg_text}"
        )

        return self._claude.complete(prompt)

    # -- Knowledge CRUD (Task 3) -----------------------------------------------

    def save_knowledge(
        self,
        name: str,
        content: str,
        tags: list[str],
        links: list[str],
        source: str,
        source_ref: str = "",
    ) -> dict[str, Any]:
        """Create a knowledge note in the vault.

        Args:
            name: Title for the knowledge note.
            content: Body content of the note.
            tags: List of tags for categorisation.
            links: List of Obsidian wiki-links (e.g. ``[[gym]]``).
            source: Origin of the knowledge — ``"conversation"`` or ``"inferred"``.
            source_ref: Optional reference back to source (e.g. conversation path).

        Returns:
            Dict with ``path`` and ``metadata``.
        """
        now = datetime.datetime.now(self.tz)
        today = now.strftime("%Y-%m-%d")

        # Choose sub-directory based on source
        subdir = "insights" if source == "inferred" else "notes"
        filename = self.vault._sanitize_filename(name)
        rel_path = f"60-knowledge/{subdir}/{filename}.md"

        metadata: dict[str, Any] = {
            "type": "knowledge",
            "name": name,
            "tags": tags,
            "links": links,
            "source": source,
            "source_ref": source_ref,
            "created": today,
            "updated": today,
        }

        self.vault.write_file(rel_path, metadata, content)

        # Keep graph index up to date (no-op until Task 4)
        self._update_graph_for_file(rel_path, metadata, content)

        return {"path": rel_path, "metadata": metadata}

    def search_knowledge(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Phase-1 keyword search over knowledge notes and insights.

        Splits *query* into lowercase terms and scores each file by how many
        terms appear in the file's name, tags, or filename.

        Args:
            query: Space-separated search terms.
            limit: Maximum number of results to return.

        Returns:
            Sorted list of dicts ``{path, name, tags, score}`` (highest first).
        """
        terms = query.lower().split()
        if not terms:
            return []

        scored: list[dict[str, Any]] = []

        for subdir in ("60-knowledge/notes", "60-knowledge/insights"):
            files = self.vault.list_files(subdir)
            for file_path in files:
                rel_path = str(file_path)
                try:
                    data = self.vault.read_file(rel_path)
                except FileNotFoundError:
                    continue

                meta = data["metadata"]
                name_lower = meta.get("name", "").lower()
                tags_lower = " ".join(t.lower() for t in meta.get("tags", []))
                filename_lower = file_path.stem.lower() if hasattr(file_path, "stem") else rel_path.lower()

                searchable = f"{name_lower} {tags_lower} {filename_lower}"

                score = sum(1 for t in terms if t in searchable)
                if score > 0:
                    scored.append({
                        "path": rel_path,
                        "name": meta.get("name", ""),
                        "tags": meta.get("tags", []),
                        "score": score,
                    })

        scored.sort(key=lambda r: r["score"], reverse=True)
        return scored[:limit]

    def update_preference(self, name: str, observation: str) -> None:
        """Create or update a user-preference file.

        On first call for a given *name*, creates the file with
        ``observations=1`` and ``confidence=0.5``.  On subsequent calls,
        increments *observations* and appends the new observation text
        to the note body.

        Args:
            name: Human-readable preference name (e.g. ``"Task defaults"``).
            observation: A single observation sentence to record.
        """
        now = datetime.datetime.now(self.tz)
        today = now.strftime("%Y-%m-%d")
        filename = self.vault._sanitize_filename(name)
        rel_path = f"00-system/preferences/{filename}.md"

        abs_path = self.vault_path / rel_path

        if abs_path.exists():
            # Update existing preference
            data = self.vault.read_file(rel_path)
            metadata = data["metadata"]
            metadata["observations"] = metadata.get("observations", 1) + 1
            metadata["updated"] = today

            content = data["content"]
            if content and not content.endswith("\n"):
                content += "\n"
            content += f"- {observation}\n"

            self.vault.write_file(rel_path, metadata, content)
        else:
            # Create new preference
            metadata: dict[str, Any] = {
                "type": "preference",
                "name": name,
                "observations": 1,
                "confidence": 0.5,
                "created": today,
                "updated": today,
            }
            content = f"# {name}\n\n- {observation}\n"
            self.vault.write_file(rel_path, metadata, content)

    # -- Context Assembly (Task 5) ------------------------------------------------

    def assemble_context(self, chat_id: int) -> ConversationContext:
        """Build the full context for an agent loop call.

        Combines: conversation history (short-term), vault state snapshot
        (mid-term), and relevant knowledge + preferences (long-term).

        Each turn's tool calls are attached to the user message after the
        reply that turn produced, so the agent reads what it actually did
        rather than inferring it from the tools its *current* skill happens
        to hold.
        """
        conversation = self.load_conversation(chat_id)
        messages = conversation["messages"]
        trailing_trace = ""

        if self.logs_dir is not None:
            # NOTE (timezone coupling): `today` here is filtered against
            # self.tz (VAULT_TIMEZONE), but the `ts` field on each record was
            # stamped by emit_agent_turn (logging_setup.py) using
            # time.strftime -- the *process's* local time, not VAULT_TIMEZONE.
            # They agree only when the two happen to match, which they do on
            # this host. If the process runs with TZ=UTC while
            # VAULT_TIMEZONE=Asia/Jerusalem, every turn between 00:00 and
            # 03:00 local falls on the "wrong" date for this filter and
            # silently gets no trace attached -- degrading safely (a missing
            # trace, never a wrong one), but silently.
            today = datetime.datetime.now(self.tz).strftime("%Y-%m-%d")
            # turn_trace is documented as never-raising, but that contract
            # lives in a module this method doesn't own -- a malformed log
            # line must cost this chat's traces for one turn, never the
            # whole reply, so the guarantee is structural here too.
            try:
                records = read_turn_records(self.logs_dir, chat_id, today)
                messages, trailing_trace = attach_traces(messages, records)
            except Exception:
                logger.warning(
                    "turn trace attach failed for chat_id=%s; "
                    "falling back to untraced messages",
                    chat_id,
                    exc_info=True,
                )

        vault_snapshot = self._build_vault_snapshot(conversation)
        knowledge = self._gather_relevant_knowledge(conversation)

        return ConversationContext(
            trailing_trace=trailing_trace,
            messages=messages,
            summary=conversation["summary"],
            vault_snapshot=vault_snapshot,
            knowledge=knowledge,
        )

    def _build_vault_snapshot(self, conversation: dict | None = None) -> str:
        """B2 (P3) — one-line summary of vault state.

        Agent uses list_* tools for detail. The dynamic counts go into the
        "dynamic tail" of the cached prompt; the per-item listing was bloat.
        """
        try:
            tasks = self.vault.list_active_tasks()
            habits = self.vault.list_active_habits()
            goals = self.vault.list_active_goals()
        except Exception:
            return "Vault: unavailable"

        from datetime import date
        today_str = date.today().isoformat()

        overdue = 0
        try:
            overdue = sum(
                1 for t in tasks
                if (t["metadata"].get("due_date") or "") < today_str
                and t["metadata"].get("status") == "active"
                and t["metadata"].get("due_date")  # don't count "no due date" as overdue
            )
        except Exception:
            pass

        habits_done_today = 0
        try:
            # "Done" means the day's target is met — `last_completed` is set
            # on partial completions as well.
            from src.services.habit_completion import is_complete_today
            habits_done_today = sum(
                1 for h in habits if is_complete_today(h, date.today())
            )
        except Exception:
            pass

        tokens_today = 0
        tokens_total = 0
        try:
            ledger = self.vault.read_token_ledger()
            tokens_today = ledger["metadata"].get("tokens_today", 0)
            tokens_total = ledger["metadata"].get("total_tokens", 0)
        except Exception:
            pass

        return (
            f"Vault: {len(tasks)} active tasks ({overdue} overdue), "
            f"{len(habits)} habits ({habits_done_today} done today), "
            f"{len(goals)} active goals, "
            f"{tokens_today} tokens today / {tokens_total} total"
        )

    def _gather_relevant_knowledge(self, conversation: dict) -> str:
        """B1 (P3) — auto-dumping retired.

        The agent calls `search_knowledge` explicitly when it needs notes. Preferences
        will get their own list_preferences tool in a later P when populated.
        """
        return ""

    # -- Graph Index (Task 4) --------------------------------------------------

    def _rebuild_graph(self) -> None:
        """Scan all vault markdown files and build in-memory adjacency map."""
        self.graph = {}

        for md_file in self.vault_path.rglob("*.md"):
            rel = md_file.relative_to(self.vault_path)
            if str(rel).startswith("."):
                continue

            try:
                post = frontmatter.load(str(md_file))
            except Exception:
                continue

            metadata = dict(post.metadata)
            content = post.content
            node_id = md_file.stem

            wiki_links = set(re.findall(r'\[\[([^\]|]+)(?:\|[^\]]+)?\]\]', content))

            fm_links = set()
            for link in metadata.get("links", []):
                match = re.match(r'\[\[([^\]|]+)(?:\|[^\]]+)?\]\]', str(link))
                if match:
                    fm_links.add(match.group(1))

            # items_referenced retired in P3 — no longer harvested as graph edges
            all_links = wiki_links | fm_links

            self.graph[node_id] = {
                "path": str(rel),
                "type": metadata.get("type", "unknown"),
                "tags": metadata.get("tags", []),
                "links_to": all_links,
                "linked_from": set(),
            }

        # Second pass: populate backlinks
        for node_id, node in self.graph.items():
            for target in node["links_to"]:
                if target in self.graph:
                    self.graph[target]["linked_from"].add(node_id)

    def _update_graph_for_file(self, rel_path: str, metadata: dict, content: str) -> None:
        """Update graph index for a single file without full rebuild."""
        node_id = Path(rel_path).stem

        wiki_links = set(re.findall(r'\[\[([^\]|]+)(?:\|[^\]]+)?\]\]', content))
        fm_links = set()
        for link in metadata.get("links", []):
            match = re.match(r'\[\[([^\]|]+)(?:\|[^\]]+)?\]\]', str(link))
            if match:
                fm_links.add(match.group(1))

        all_links = wiki_links | fm_links

        if node_id in self.graph:
            for old_target in self.graph[node_id]["links_to"]:
                if old_target in self.graph:
                    self.graph[old_target]["linked_from"].discard(node_id)

        self.graph[node_id] = {
            "path": rel_path,
            "type": metadata.get("type", "unknown"),
            "tags": metadata.get("tags", []),
            "links_to": all_links,
            "linked_from": self.graph.get(node_id, {}).get("linked_from", set()),
        }

        for target in all_links:
            if target in self.graph:
                self.graph[target]["linked_from"].add(node_id)

    def get_related(self, topic: str, depth: int = 2) -> list[dict]:
        """Get nodes within N hops of topic via BFS."""
        if topic not in self.graph:
            topic = self._fuzzy_find_node(topic)
            if not topic:
                return []

        visited: set[str] = set()
        queue: list[tuple[str, int]] = [(topic, 0)]
        results: list[dict] = []

        while queue:
            node_id, d = queue.pop(0)
            if node_id in visited or d > depth:
                continue
            visited.add(node_id)

            if node_id not in self.graph:
                continue

            node = self.graph[node_id]
            results.append({
                "id": node_id,
                "path": node["path"],
                "type": node["type"],
                "tags": node["tags"],
                "depth": d,
            })

            for neighbor in node["links_to"] | node["linked_from"]:
                if neighbor not in visited:
                    queue.append((neighbor, d + 1))

        return results

    def get_most_connected(self, tag: str | None = None, limit: int = 5) -> list[dict]:
        """Get nodes with the most connections, optionally filtered by tag."""
        candidates = []
        for node_id, node in self.graph.items():
            if tag and tag not in node.get("tags", []):
                continue
            degree = len(node["links_to"]) + len(node["linked_from"])
            candidates.append({
                "id": node_id,
                "path": node["path"],
                "type": node["type"],
                "tags": node["tags"],
                "degree": degree,
            })

        candidates.sort(key=lambda c: c["degree"], reverse=True)
        return candidates[:limit]

    def _fuzzy_find_node(self, topic: str) -> str | None:
        """Find a graph node by fuzzy matching on ID."""
        topic_lower = topic.lower().replace(" ", "-")
        if topic_lower in self.graph:
            return topic_lower
        for node_id in self.graph:
            if topic_lower in node_id or node_id in topic_lower:
                return node_id
        return None
