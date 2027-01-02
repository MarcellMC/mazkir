from pathlib import Path
from datetime import datetime
import os
import uuid
import frontmatter
import pytz
import re
from typing import Dict, List, Optional

from src.tracing_setup import fs_span


def _replace_atomically(file_path: Path, text: str) -> None:
    """Write `text` to a hidden temp file beside `file_path`, then rename it over the target.

    A reader (the card index, Obsidian) sees the old file or the new one, never
    a truncated one. The temp name starts with a dot, which the card index and
    Obsidian skip. An existing file keeps its permissions; a symlink keeps
    pointing where it did.
    """
    target = file_path.resolve() if file_path.is_symlink() else file_path
    tmp = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            f.write(text)
        if target.exists():
            os.chmod(tmp, target.stat().st_mode & 0o7777)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class VaultService:
    """Service for reading and writing to Obsidian vault"""

    def __init__(self, vault_path: Path, timezone: str = "Asia/Jerusalem"):
        self.vault_path = Path(vault_path)
        self.tz = pytz.timezone(timezone)

        # Verify vault exists
        if not self.vault_path.exists():
            raise FileNotFoundError(f"Vault not found: {vault_path}")

        # Verify AGENTS.md exists
        agents_md = self.vault_path / "AGENTS.md"
        if not agents_md.exists():
            raise FileNotFoundError("AGENTS.md not found in vault")

        # With a TaskBook attached, tasks are cards and 40-tasks/active/ is never read or written.
        self.task_book = None
        # With a HabitBook attached, habits are cards; 20-habits/ files list only until migrated.
        self.habit_book = None
        # The owner's tag list (tags spec §5): with one attached, a category becomes a tag only
        # when it is listed. None, or no list in the vault, keeps the category as a tag.
        self.tag_list = None

    def attach_task_book(self, book) -> None:
        """Hold tasks as cards from now on (memory cards step 4, spec §9)."""
        self.task_book = book

    def attach_habit_book(self, book) -> None:
        """Hold habits as cards from now on (memory cards step 2)."""
        self.habit_book = book

    def attach_tag_list(self, tag_list) -> None:
        """Write categories as tags only through the owner's tag list (tags spec §5)."""
        self.tag_list = tag_list

    def category_tags(self, category: Optional[str]) -> list:
        """The tag a category becomes when no owner's message is at hand: only a listed one
        (`tag_questions.listed_only`); with no list, the category as given."""
        from src.services.tag_questions import listed_only
        return listed_only([category] if category else [], self.tag_list)

    def _habit_path(self, habit_name: str) -> str:
        if self.habit_book is None:
            return f"20-habits/{habit_name}.md"
        habit = self.habit_book.find(habit_name)
        if habit is None:
            raise FileNotFoundError(f"No active habit named {habit_name!r}")
        return habit["path"]

    def _today(self):
        return datetime.now(self.tz).date()

    def _task_card_at(self, task_path: str):
        card = self.task_book.at_path(task_path)
        if card is None:
            raise FileNotFoundError(f"No task card at {task_path}")
        return card

    def read_file(self, relative_path: str) -> Dict:
        """Read a markdown file and parse frontmatter

        Args:
            relative_path: Path relative to vault root (e.g., "10-daily/2026-01-07.md")

        Returns:
            Dict with 'metadata' (frontmatter) and 'content' (body)
        """
        file_path = self.vault_path / relative_path

        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {relative_path}")

        with open(file_path, 'r', encoding='utf-8') as f:
            post = frontmatter.load(f)

        return {
            'metadata': dict(post.metadata),
            'content': post.content,
            'path': relative_path
        }

    def write_file(self, relative_path: str, metadata: Dict, content: str):
        """Write a markdown file with frontmatter

        Args:
            relative_path: Path relative to vault root
            metadata: Dictionary of frontmatter fields
            content: Markdown body content
        """
        file_path = self.vault_path / relative_path

        # Ensure directory exists
        file_path.parent.mkdir(parents=True, exist_ok=True)

        # Always update 'updated' timestamp
        metadata['updated'] = datetime.now(self.tz).strftime('%Y-%m-%d')

        # Create frontmatter post
        post = frontmatter.Post(content, **metadata)

        # Write to file
        rendered = frontmatter.dumps(post)
        with fs_span("write", relative_path, "vault") as span:
            span.set_attribute("fs.bytes", len(rendered.encode("utf-8")))
            _replace_atomically(file_path, rendered)

    def update_file(self, relative_path: str, metadata_updates: Dict):
        """Update frontmatter of existing file

        Args:
            relative_path: Path relative to vault root
            metadata_updates: Dictionary of fields to update
        """
        # Read existing
        file_data = self.read_file(relative_path)

        # Update metadata
        file_data['metadata'].update(metadata_updates)

        # Write back
        self.write_file(relative_path, file_data['metadata'], file_data['content'])

    def append_history_line(self, body: str, summary: str) -> str:
        """Append a timestamped event line to the ## History section of `body`.

        Creates the section if absent. Used by typed mutators to record schema
        changes inline so the audit log lives next to the data in Obsidian.

        Args:
            body: Current markdown body (without frontmatter).
            summary: Free-text description of what changed.

        Returns:
            Updated body with the new history line appended.
        """
        from datetime import datetime
        ts = datetime.now(self.tz).strftime("%Y-%m-%d %H:%M")
        line = f"- {ts} — {summary}"

        if "## History" in body:
            return body.rstrip() + "\n" + line + "\n"

        return body.rstrip() + "\n\n## History\n" + line + "\n"

    def list_files(self, directory: str, pattern: str = "*.md") -> List[Path]:
        """List files in a directory

        Args:
            directory: Directory relative to vault root
            pattern: Glob pattern for files

        Returns:
            List of Path objects relative to vault root
        """
        dir_path = self.vault_path / directory

        if not dir_path.exists():
            return []

        files = list(dir_path.glob(pattern))

        # Return paths relative to vault root
        return [f.relative_to(self.vault_path) for f in files]

    # Convenience methods for common operations

    def get_daily_note_path(self, date: Optional[datetime] = None) -> str:
        """Get path to daily note for given date"""
        if date is None:
            date = datetime.now(self.tz)
        return f"10-daily/{date.strftime('%Y-%m-%d')}.md"

    def read_daily_note(self, date=None) -> Dict:
        """Read daily note for given date.

        Args:
            date: datetime object, YYYY-MM-DD string, or None for today.
        """
        if isinstance(date, str):
            from datetime import datetime as _dt
            path = f"10-daily/{date}.md"
        else:
            path = self.get_daily_note_path(date)
        try:
            return self.read_file(path)
        except FileNotFoundError:
            return {"path": path, "metadata": {"type": "daily", "date": date or ""}, "content": ""}

    def write_daily_note(self, date_str: str, content: str) -> Dict:
        """Write body content to a daily note, preserving or creating frontmatter.

        Args:
            date_str: YYYY-MM-DD string
            content: Markdown body (without frontmatter)
        """
        path = f"10-daily/{date_str}.md"
        try:
            existing = self.read_file(path)
            metadata = existing["metadata"]
        except FileNotFoundError:
            metadata = {"type": "daily", "date": date_str}
        self.write_file(path, metadata, content)
        return {"path": path}

    def append_to_daily_section(
        self,
        section: str = "Notes",
        content: str = "",
        date: Optional[datetime] = None,
    ) -> Dict:
        """Append content to a section of today's daily note.

        Creates the daily note if it doesn't exist.
        Finds the section heading (## Section) and appends content after it.
        """
        try:
            daily = self.read_daily_note(date)
        except FileNotFoundError:
            daily = self.create_daily_note(date)

        daily_content = daily["content"]
        section_header = f"## {section}"

        if section_header in daily_content:
            # Find the section and append after existing content
            idx = daily_content.index(section_header)
            after_header = idx + len(section_header)

            # Find the next ## heading
            next_section = daily_content.find("\n## ", after_header)
            if next_section == -1:
                # No next section — append at end
                new_content = daily_content.rstrip() + "\n\n" + content + "\n"
            else:
                # Insert before next section
                before = daily_content[:next_section].rstrip()
                after = daily_content[next_section:]
                new_content = before + "\n\n" + content + "\n" + after
        else:
            # Section not found — append at end with heading
            new_content = daily_content.rstrip() + f"\n\n{section_header}\n\n{content}\n"

        path = self.get_daily_note_path(date)
        self.write_file(path, daily["metadata"], new_content)

        return {"path": path, "section": section}

    def read_daily_section(self, section: str, date: Optional[datetime] = None) -> str:
        """Read content of a daily note section as raw text.

        Returns text between `## {section}` and the next `## ` heading.
        Returns empty string if section or daily note doesn't exist.
        """
        try:
            daily = self.read_daily_note(date)
        except FileNotFoundError:
            return ""

        content = daily.get("content", "")
        header = f"## {section}"
        if header not in content:
            return ""

        idx = content.index(header) + len(header)
        next_section = content.find("\n## ", idx)
        if next_section == -1:
            return content[idx:]
        return content[idx:next_section]

    def replace_daily_section(
        self,
        section: str,
        new_content: str,
        date: Optional[datetime] = None,
    ) -> Dict:
        """Replace the content of a daily note section.

        Finds `## {section}` and replaces everything between it and
        the next `## ` heading (or end of file) with new_content.
        Creates the daily note if it doesn't exist.
        """
        try:
            daily = self.read_daily_note(date)
        except FileNotFoundError:
            daily = self.create_daily_note(date)

        content = daily["content"]
        header = f"## {section}"

        if header in content:
            idx = content.index(header) + len(header)
            next_section = content.find("\n## ", idx)
            if next_section == -1:
                updated = content[:idx] + "\n\n" + new_content + "\n"
            else:
                updated = content[:idx] + "\n\n" + new_content + "\n" + content[next_section:]
        else:
            updated = content.rstrip() + f"\n\n{header}\n\n{new_content}\n"

        path = self.get_daily_note_path(date)
        self.write_file(path, daily["metadata"], updated)
        return {"path": path, "section": section}

    def get_daily_notes_section(self, date=None) -> list[str]:
        """Parse ## Notes section from daily note into a list of entries."""
        try:
            daily = self.read_daily_note(date)
        except FileNotFoundError:
            return []

        content = daily.get("content", "")
        section_header = "## Notes"
        if section_header not in content:
            return []

        idx = content.index(section_header) + len(section_header)
        next_section = content.find("\n## ", idx)
        if next_section == -1:
            notes_text = content[idx:]
        else:
            notes_text = content[idx:next_section]

        # Split into non-empty entries (paragraphs separated by blank lines)
        entries = []
        current = []
        for line in notes_text.strip().split("\n"):
            stripped = line.strip()
            if stripped == "" and current:
                entries.append("\n".join(current))
                current = []
            elif stripped:
                current.append(stripped)
        if current:
            entries.append("\n".join(current))

        return entries

    def read_habit(self, habit_name: str) -> Dict:
        """Read habit file

        Args:
            habit_name: Name of habit (e.g., 'gym-workout'); with a habit book,
                its name, an alias or the old slug
        """
        return self.read_file(self._habit_path(habit_name))

    def update_habit(self, habit_name: str, updates: Dict) -> Dict:
        """Update habit file and return updated data"""
        path = self._habit_path(habit_name)
        self.update_file(path, updates)
        return self.read_file(path)

    def list_active_habits(self) -> List[Dict]:
        """Get all active habits with their data"""
        if self.habit_book is not None:
            return self.habit_book.list_active()
        habit_files = self.list_files("20-habits")
        habits = []

        for file_path in habit_files:
            data = self.read_file(str(file_path))
            if data['metadata'].get('status') == 'active':
                habits.append(data)

        return habits

    def list_active_tasks(self) -> List[Dict]:
        """Get all active tasks"""
        if self.task_book is not None:
            return self.task_book.list_active()
        task_files = self.list_files("40-tasks/active")
        tasks = []

        for file_path in task_files:
            data = self.read_file(str(file_path))
            tasks.append(data)

        # Sort by priority (high to low) then due_date
        def sort_key(task):
            from datetime import date
            priority = task['metadata'].get('priority', 3)
            due_date = task['metadata'].get('due_date')

            # Convert due_date to comparable format
            if due_date is None:
                due_date_sort = date(9999, 12, 31)  # Far future for tasks without due dates
            elif isinstance(due_date, str):
                from dateutil import parser
                due_date_sort = parser.parse(due_date).date()
            elif isinstance(due_date, date):
                due_date_sort = due_date
            else:
                due_date_sort = date(9999, 12, 31)

            return (-priority, due_date_sort)

        return sorted(tasks, key=sort_key)

    def list_active_goals(self) -> List[Dict]:
        """Get all active goals (not completed or archived)"""
        # Every year's folder: a goal stays in the year it was made, and 1 January does
        # not end it. `30-goals/archive/` is not a year.
        goals_dir = self.vault_path / "30-goals"
        years = sorted(p.name for p in goals_dir.iterdir() if p.is_dir() and p.name.isdigit()) if goals_dir.exists() else []
        goal_files = [f for year in years for f in self.list_files(f"30-goals/{year}")]
        goals = []

        for file_path in goal_files:
            data = self.read_file(str(file_path))
            status = data['metadata'].get('status', '').lower()

            # Include goals that are in-progress or not-started
            if status in ['in-progress', 'not-started', 'active', 'planning']:
                goals.append(data)

        # Sort by priority (high to low) then progress (low to high)
        def sort_key(goal):
            priority_map = {'high': 3, 'medium': 2, 'low': 1}
            priority = priority_map.get(goal['metadata'].get('priority', 'medium').lower(), 2)
            progress = goal['metadata'].get('progress', 0)
            return (-priority, progress)

        return sorted(goals, key=sort_key)

    def read_token_ledger(self) -> Dict:
        """Read motivation tokens ledger"""
        return self.read_file("00-system/motivation-tokens.md")

    def update_tokens(self, tokens_earned: int, activity: str, date: str | None = None) -> Dict:
        """Award (or, with a negative amount, take back) tokens and update the ledger.

        Args:
            tokens_earned: Amount of tokens; negative when a completion is undone.
            activity: Description of activity.
            date: YYYY-MM-DD of the day the tokens belong to. The transaction
                goes on that day's note; None means today. A backdated
                completion used to credit today's note (fast-lane spec §9.3).

        Returns:
            Updated token data
        """
        ledger = self.read_token_ledger()
        metadata = ledger['metadata']

        today = datetime.now(self.tz).strftime('%Y-%m-%d')
        last_updated = str(metadata.get('updated', ''))
        prior_today = metadata.get('tokens_today', 0) if last_updated == today else 0

        old_total = metadata.get('total_tokens', 0)
        new_total = old_total + tokens_earned

        self.update_file("00-system/motivation-tokens.md", {
            'total_tokens': new_total,
            'tokens_today': max(0, prior_today + tokens_earned),
            'all_time_tokens': metadata.get('all_time_tokens', 0) + tokens_earned,
        })

        note_path = f"10-daily/{date}.md" if date else self.get_daily_note_path()
        try:
            daily_metadata = self.read_file(note_path)['metadata']
            self.update_file(note_path, {
                'tokens_earned': max(0, daily_metadata.get('tokens_earned', 0) + tokens_earned),
                'tokens_total': new_total,
            })
        except FileNotFoundError:
            # That day's note doesn't exist yet - that's okay
            pass

        return {
            'tokens_earned': tokens_earned,
            'old_total': old_total,
            'new_total': new_total,
            'activity': activity
        }

    # =========================================================================
    # Template-based creation methods
    # =========================================================================

    def _load_template(self, template_name: str) -> Dict:
        """Load a template file and return metadata and content

        Args:
            template_name: Template filename (e.g., '_task_.md')

        Returns:
            Dict with 'metadata' and 'content'
        """
        template_path = f"00-system/templates/{template_name}"
        return self.read_file(template_path)

    def _process_template(self, template: Dict, substitutions: Dict) -> Dict:
        """Process template by replacing placeholders

        Args:
            template: Dict with 'metadata' and 'content'
            substitutions: Dict of placeholder -> value mappings

        Returns:
            Dict with processed 'metadata' and 'content'
        """
        metadata = template['metadata'].copy()
        content = template['content']

        # Process content placeholders
        for key, value in substitutions.items():
            placeholder = "{{" + key + "}}"
            content = content.replace(placeholder, str(value) if value else "")

            # Also process metadata string values
            for meta_key, meta_value in metadata.items():
                if isinstance(meta_value, str) and placeholder in meta_value:
                    metadata[meta_key] = meta_value.replace(placeholder, str(value) if value else "")

        return {
            'metadata': metadata,
            'content': content
        }

    def _sanitize_filename(self, name: str, max_length: int = 50) -> str:
        """Convert a name to a valid filename

        Args:
            name: Original name
            max_length: Maximum filename length

        Returns:
            Sanitized filename (without extension)
        """
        # Remove special characters
        filename = re.sub(r'[^\w\s-]', '', name)
        # Replace spaces with hyphens
        filename = re.sub(r'[-\s]+', '-', filename)
        # Lowercase
        filename = filename.lower().strip('-')
        # Limit length
        return filename[:max_length]

    def create_task(
        self,
        name: str,
        priority: int = 3,
        due_date: Optional[str] = None,
        category: str = "personal",
        tokens_on_completion: int = 5,
        scheduled_at: Optional[str] = None,
        duration_minutes: Optional[int] = None,
        due_soft: Optional[str] = None,
        created: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Dict:
        """Create a new task using template

        Args:
            name: Task name/description
            priority: 1-5 (5=highest)
            due_date: Optional hard due date (YYYY-MM-DD)
            category: work, personal, health, learning
            tokens_on_completion: Tokens awarded when done
            scheduled_at: Optional ISO datetime when the task is scheduled to start
            duration_minutes: Optional estimated duration in minutes
            due_soft: Optional soft/target due date (YYYY-MM-DD)
            description: Optional body text for the ## Description section

        Returns:
            Dict with created task data and path
        """
        if self.task_book is not None:
            return self._create_task_card(
                name, priority, due_date, category, tokens_on_completion,
                scheduled_at=scheduled_at, duration_minutes=duration_minutes,
                due_soft=due_soft, description=description, created=created,
            )
        today = datetime.now(self.tz).strftime('%Y-%m-%d')

        # Load and process template
        template = self._load_template('_task_.md')
        processed = self._process_template(template, {
            'title': name,
            'date': today
        })

        if description:
            body = description.strip()
            content = processed['content']
            if '## Description\n' in content:
                content = content.replace(
                    '## Description\n', f'## Description\n\n{body}\n', 1
                )
            else:
                content = f"{content.rstrip()}\n\n## Description\n\n{body}\n"
            processed['content'] = content

        # Override metadata with provided values
        metadata = processed['metadata']
        metadata['type'] = 'task'
        metadata['name'] = name
        metadata['status'] = 'active'
        metadata['priority'] = priority
        metadata['due_date'] = due_date
        metadata['category'] = category
        metadata['tokens_on_completion'] = tokens_on_completion
        metadata['tags'] = ['task', *[t for t in self.category_tags(category) if t != 'task']]
        metadata['created'] = created or today
        metadata['updated'] = today
        metadata['completed'] = None

        # Optional scheduling fields — omit from frontmatter when not provided
        if scheduled_at is not None:
            metadata['scheduled_at'] = scheduled_at
        if duration_minutes is not None:
            metadata['duration_minutes'] = duration_minutes
        if due_soft is not None:
            metadata['due_soft'] = due_soft

        # Generate filename and path
        filename = self._sanitize_filename(name)
        task_path = f"40-tasks/active/{filename}.md"

        # Write file
        self.write_file(task_path, metadata, processed['content'])

        return {
            'path': task_path,
            'metadata': metadata,
            'content': processed['content']
        }

    def _create_task_card(
        self, name, priority, due_date, category, tokens_on_completion, *,
        scheduled_at, duration_minutes, due_soft, description, created=None,
    ) -> Dict:
        """`create_task` on cards: `category` becomes a tag and `due_date` the card's `due`.

        `created` is stamped by the card store from the day it is given, so a
        promoted todo keeps the day it was first seen. A planned time is a block in the
        ledger, never a field on the task, so the planning fields are refused.
        """
        from src.services.cards.store import CardWriteError
        from src.services.cards.task_rules import as_date
        from src.services.tool_response import ErrorCode

        planning = [f for f, v in (("scheduled_at", scheduled_at), ("duration_minutes", duration_minutes),
                                   ("due_soft", due_soft)) if v is not None]
        if planning:
            raise CardWriteError(
                ErrorCode.SCHEMA_INVALID,
                f"{', '.join(planning)} is not a task field: a planned time is a block, "
                "made with create_event with `card` set to the task.",
            )
        card = self.task_book.create(
            name,
            priority=priority,
            due=due_date or None,
            tags=self.category_tags(category),
            tokens_on_completion=tokens_on_completion,
            body=description.strip() if description else "",
            today=as_date(created) or self._today(),
        )
        return self.task_book.legacy(card)

    def create_habit(
        self,
        name: str,
        frequency: str = "daily",
        category: str = "personal",
        difficulty: str = "medium",
        tokens_per_completion: int = 5,
        scheduled_at: Optional[str] = None,
        duration_minutes: Optional[int] = None,
        tags: Optional[list] = None,
    ) -> Dict:
        """Create a new habit using template

        Args:
            name: Habit name
            frequency: daily, 3x/week, weekly, etc.
            category: health, learning, productivity, personal
            difficulty: easy, medium, hard
            tokens_per_completion: Tokens per completion
            scheduled_at: Optional HH:MM time when the habit is scheduled
            duration_minutes: Optional estimated duration in minutes
            tags: The category's tags, already through the tag list (the agent's
                `apply_tags`, which knows the owner's message). None derives them from
                `category`, listed only (`category_tags`).

        Returns:
            Dict with created habit data and path
        """
        if tags is None:
            tags = self.category_tags(category)
        if self.habit_book is not None:
            return self.habit_book.create(
                name,
                frequency=frequency,
                tags=tags,
                difficulty=difficulty,
                tokens_per_completion=tokens_per_completion,
                scheduled_at=scheduled_at,
                duration_minutes=duration_minutes,
                today=self._today(),
            )
        today = datetime.now(self.tz).strftime('%Y-%m-%d')

        # Load and process template
        template = self._load_template('_habit_.md')
        processed = self._process_template(template, {
            'title': name,
            'date': today
        })

        # Override metadata
        metadata = processed['metadata']
        metadata['type'] = 'habit'
        metadata['name'] = name
        metadata['frequency'] = frequency
        metadata['streak'] = 0
        metadata['longest_streak'] = 0
        metadata['last_completed'] = None
        metadata['status'] = 'active'
        metadata['category'] = category
        metadata['difficulty'] = difficulty
        metadata['tokens_per_completion'] = tokens_per_completion
        metadata['tags'] = ['habit', *[t for t in tags if t != 'habit']]
        metadata['created'] = today
        metadata['updated'] = today

        # Optional scheduling fields — omit from frontmatter when not provided
        if scheduled_at is not None:
            metadata['scheduled_at'] = scheduled_at
        if duration_minutes is not None:
            metadata['duration_minutes'] = duration_minutes

        # Generate filename and path
        filename = self._sanitize_filename(name)
        habit_path = f"20-habits/{filename}.md"

        # Write file
        self.write_file(habit_path, metadata, processed['content'])

        return {
            'path': habit_path,
            'metadata': metadata,
            'content': processed['content']
        }

    def create_goal(
        self,
        name: str,
        priority: str = "medium",
        target_date: Optional[str] = None,
        category: str = "personal",
        start_date: Optional[str] = None,
        tags: Optional[list] = None,
    ) -> Dict:
        """Create a new goal using template

        Args:
            name: Goal name
            priority: high, medium, low (or integer 1-5)
            target_date: Optional target completion date (YYYY-MM-DD)
            category: career, health, learning, finance, personal
            start_date: Optional start date (YYYY-MM-DD); defaults to today
            tags: More tags after the category's, already through the tag list (the
                owner's message hashtags, ruling R11).

        Returns:
            Dict with created goal data and path
        """
        now = datetime.now(self.tz)
        today = now.strftime('%Y-%m-%d')
        current_year = now.year

        # Load and process template
        template = self._load_template('_goal_.md')
        processed = self._process_template(template, {
            'title': name,
            'date': today
        })

        # Override metadata
        metadata = processed['metadata']
        metadata['type'] = 'goal'
        metadata['name'] = name
        metadata['status'] = 'not-started'
        metadata['priority'] = priority
        metadata['start_date'] = start_date if start_date is not None else today
        metadata['target_date'] = target_date
        metadata['progress'] = 0
        metadata['category'] = category
        # An unlisted category stays in the field alone (tags spec §10 call 3).
        goal_tags = ['goal']
        for t in [*self.category_tags(category), *(tags or [])]:
            if str(t).casefold() not in {g.casefold() for g in goal_tags}:
                goal_tags.append(t)
        metadata['tags'] = goal_tags
        metadata['milestones'] = []
        metadata['related_tasks'] = []
        metadata['created'] = today
        metadata['updated'] = today
        metadata['completed'] = None

        # Generate filename and path
        filename = self._sanitize_filename(name)
        goal_path = f"30-goals/{current_year}/{filename}.md"

        # Write file
        self.write_file(goal_path, metadata, processed['content'])

        return {
            'path': goal_path,
            'metadata': metadata,
            'content': processed['content']
        }

    def create_daily_note(self, date: datetime = None) -> Dict:
        """Create a daily note using template

        Args:
            date: Date for the note (defaults to today)

        Returns:
            Dict with created daily note data and path
        """
        if date is None:
            date = datetime.now(self.tz)

        date_str = date.strftime('%Y-%m-%d')
        day_name = date.strftime('%A')
        date_formatted = date.strftime('%B %d, %Y')

        # Load and process template
        template = self._load_template('_daily_.md')
        processed = self._process_template(template, {
            'date': date_str,
            'day': day_name[:3],  # Mon, Tue, etc.
            'day_full': day_name,
            'date_formatted': date_formatted
        })

        # Get current token balance
        try:
            ledger = self.read_token_ledger()
            tokens_total = ledger['metadata'].get('total_tokens', 0)
        except FileNotFoundError:
            tokens_total = 0

        # Override metadata
        metadata = processed['metadata']
        metadata['type'] = 'daily'
        metadata['date'] = date_str
        metadata['day_of_week'] = day_name
        metadata['tokens_earned'] = 0
        metadata['tokens_total'] = tokens_total
        metadata['mood'] = None
        metadata['energy'] = None
        metadata['completed_habits'] = []
        metadata['tags'] = ['daily']
        metadata['created'] = date_str
        metadata['updated'] = date_str

        # Update content with token total
        content = processed['content']
        content = content.replace('**Total Bank:** 0 tokens', f'**Total Bank:** {tokens_total} tokens')

        # Generate path
        daily_path = f"10-daily/{date_str}.md"

        # Write file
        self.write_file(daily_path, metadata, content)

        return {
            'path': daily_path,
            'metadata': metadata,
            'content': content
        }

    def complete_task(self, task_path: str, award_tokens: bool = True) -> Dict:
        """Mark a task as complete and move to archive

        Args:
            task_path: Path to task file (relative to vault)
            award_tokens: Whether to award tokens for completion

        Returns:
            Dict with completion info
        """
        if self.task_book is not None:
            if not award_tokens:
                raise ValueError("A task card always pays its tokens on completion.")
            card = self._task_card_at(task_path)
            done = self.task_book.complete(card.name, today=self._today())
            return {
                'task_name': done['name'],
                'tokens_earned': done['tokens_earned'],
                'archive_path': card.path,
            }

        # Read task
        task = self.read_file(task_path)
        metadata = task['metadata']

        # Get task name
        task_name = metadata.get('name', 'Task')

        # Award tokens if requested
        tokens_earned = 0
        if award_tokens:
            tokens_earned = metadata.get('tokens_on_completion', 5)
            self.update_tokens(tokens_earned, f"Completed: {task_name}")

        # Update metadata
        today = datetime.now(self.tz).strftime('%Y-%m-%d')
        metadata['status'] = 'done'
        metadata['completed_date'] = today
        metadata['updated'] = today

        # Generate archive path
        filename = Path(task_path).name
        archive_path = f"40-tasks/archive/{filename}"

        # Write to archive
        self.write_file(archive_path, metadata, task['content'])

        # Delete from active
        active_file = self.vault_path / task_path
        if active_file.exists():
            active_file.unlink()

        return {
            'task_name': task_name,
            'tokens_earned': tokens_earned,
            'archive_path': archive_path
        }

    def find_task_by_name(self, name: str) -> Optional[Dict]:
        """Find a task by name (fuzzy match)

        Args:
            name: Task name to search for

        Returns:
            Task dict if found, None otherwise
        """
        if self.task_book is not None:
            card = self.task_book.find(name)
            if card is not None and card.status == "active":
                return self.task_book.legacy(card)
        tasks = self.list_active_tasks()
        name_lower = name.lower()

        for task in tasks:
            # Collect all possible names for this task
            candidates = []

            meta_name = task['metadata'].get('name', '')
            if meta_name:
                candidates.append(meta_name)

            # Check content heading
            content = task.get('content', '')
            for line in content.split('\n'):
                if line.startswith('#'):
                    candidates.append(line.lstrip('#').strip())
                    break

            # Check filename-derived name
            file_name = Path(task['path']).stem.replace('-', ' ').replace('_', ' ')
            candidates.append(file_name)

            for candidate in candidates:
                if candidate and (name_lower in candidate.lower() or candidate.lower() in name_lower):
                    return task

        return None

    def delete_file(self, relative_path: str):
        """Delete a vault file."""
        file_path = self.vault_path / relative_path
        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {relative_path}")
        with fs_span("delete", relative_path, "vault"):
            file_path.unlink()

    def archive_task(self, task_path: str) -> Dict:
        """Move a task to archive without awarding tokens."""
        if self.task_book is not None:
            card = self._task_card_at(task_path)
            self.task_book.decide(card.name, "drop", today=self._today())
            return {"task_name": card.name, "archive_path": card.path}

        task = self.read_file(task_path)
        metadata = task["metadata"]
        task_name = metadata.get("name", "Task")

        today = datetime.now(self.tz).strftime('%Y-%m-%d')
        metadata["status"] = "archived"
        metadata["updated"] = today

        filename = Path(task_path).name
        archive_path = f"40-tasks/archive/{filename}"
        self.write_file(archive_path, metadata, task["content"])

        active_file = self.vault_path / task_path
        if active_file.exists():
            active_file.unlink()

        return {"task_name": task_name, "archive_path": archive_path}

    def find_habit_by_name(self, name: str) -> Optional[Dict]:
        """Find a habit by name (fuzzy match)."""
        habits = self.list_active_habits()
        name_lower = name.lower()
        for habit in habits:
            habit_name = habit["metadata"].get("name", "").lower()
            if name_lower in habit_name or habit_name in name_lower:
                return habit
        return None

    def find_goal_by_name(self, name: str) -> Optional[Dict]:
        """Find a goal by name (fuzzy match)."""
        goals = self.list_active_goals()
        name_lower = name.lower()
        for goal in goals:
            goal_name = goal["metadata"].get("name", "").lower()
            if name_lower in goal_name or goal_name in name_lower:
                return goal
        return None

    # =========================================================================
    # Calendar sync helper methods
    # =========================================================================

    def get_habits_needing_sync(self) -> List[Dict]:
        """Get all active habits without a google_event_id

        Returns:
            List of habit dicts needing calendar sync
        """
        if self.habit_book is not None:
            return self.habit_book.needs_sync()
        habits = self.list_active_habits()
        return [h for h in habits if not h['metadata'].get('google_event_id')]

    def get_tasks_needing_sync(self) -> List[Dict]:
        """Get all active tasks with due_date but no google_event_id

        Returns:
            List of task dicts needing calendar sync
        """
        if self.task_book is not None:
            return self.task_book.needs_sync()
        tasks = self.list_active_tasks()
        return [
            t for t in tasks
            if t['metadata'].get('due_date') and not t['metadata'].get('google_event_id')
        ]

    def update_google_event_id(self, file_path: str, event_id: str):
        """Store Google Calendar event ID in file frontmatter

        Args:
            file_path: Path to file (relative to vault)
            event_id: Google Calendar event ID
        """
        if self.habit_book is not None and self.habit_book.at_path(file_path) is not None:
            self.habit_book.set_google_event_id(file_path, event_id, today=self._today())
            return
        if self.task_book is not None and file_path.startswith("20-cards/"):
            self.task_book.set_google_event_id(file_path, event_id, today=self._today())
            return
        self.update_file(file_path, {'google_event_id': event_id})
