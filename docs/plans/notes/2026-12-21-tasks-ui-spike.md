# /tasks UI spike: what was settled (2026-12-21)

The throwaway prototype on `spike/tasks-board`, iterated with the owner in the sandbox bot over ten
rounds. It runs on today's legacy task files (`40-tasks/active/*.md`, `due_date`), not cards. This
lists the UI as finally built, so that step 4 (`docs/plans/2026-12-16-memory-cards-step4.md`, Task 7)
can follow it. Code: `apps/telegram-bot/src/formatters/task-screens-rich.ts`,
`apps/telegram-bot/src/formatters/md-rich.ts`, `apps/telegram-bot/src/callbacks/task-screens.ts`,
the `SPIKE` routes in `apps/vault-server/src/api/routes/tasks.py`. To preview screens without the bot, run
`apps/telegram-bot/scripts/try-task-variants.ts` (`list`, `screen <slug>`, or variant letters).

## List (`/tasks`; variant F, the default)

- Every screen is one rich message, edited in place. `reply_markup` keeps the cross-view nav keyboard
  (`buildNavKeyboard("tasks")`).
- Header: `<h2>Tasks</h2>`, then a one-row table: `<sub>N active · N coming up · N need(s) a decision</sub>`,
  where zero counts are left out, with `[⟲]` right-aligned. ⟲ redraws the list.
- Optional undo banner (below).
- Sections in this order. Each label is `<p><sub><b>LABEL</b></sub></p>` (caps, no emoji), followed
  by a `<table compact>`. An empty section is left out.
  1. `COMING UP`: tasks inside their heads-up window, `today ≥ due − lead` and `today ≤ due`, with lead
     by priority `{5:7, 4:5, 3:3, 2:2, 1:1}` days. Sorted by due date.
  2. `NEEDS A DECISION`: overdue tasks (`due < today`), then idle tasks (no due date, `updated`, or
     else `created`, 30+ days ago). Overdue tasks come first, most days first.
  3. `EVERYTHING ELSE`: every other active task, by priority, highest first. The label is
     `BY PRIORITY` when the two sections above are both empty.
  4. `DONE TODAY`: archived with `status: done` and `completed_date == today`.
  5. `DROPPED`: archived with `status: archived` and `dropped_date == today`, or `updated == today`
     when `dropped_date` is missing.
- A task appears once. A past-due task appears only under NEEDS A DECISION. Paused tasks
  (`status: paused`) are not listed.
- Row anatomy: three cells, `<tr><td>bullet</td><td>title<br/><sub>details</sub></td><td align="right">buttons</td></tr>`.
  The bullet has its own cell, so the details line starts under the title, not under the bullet.
  - Pending rows (sections 1–3): the bullet is `○`, and the buttons are pills `[✓]` (success),
    `[✕]` (danger) and a wide `[ › ]` (the label is padded with em spaces, U+2003).
  - DONE TODAY rows: the bullet is `●`, the name is plain with no details line, and the only button is
    `[ › ]`. In the spike that › leads nowhere, because a done task has no screen.
  - DROPPED rows: the bullet is `✕` (U+2715, a text symbol), the name is struck (`<s>`) with no
    details line, and the only button is `[↶]`, which restores the task.
- Details line (`<sub>`): `22 Dec · tomorrow`, `19 Nov · 32 days overdue` or `idle 78 days`, with the
  priority in words appended when it is not normal: `· top priority` (5), `· high priority` (4),
  `· low priority` (2), `· someday` (1). Priority 3 says nothing. The relative wording is
  `today`/`tomorrow`/`in N days`, `N day(s) overdue` and `idle N day(s)`. A row with nothing to say
  has no second line.
- Rejected along the way:
  - emoji glyphs in `<sub>` stay full size, and Android ignores U+FE0E on ⚠;
  - coloured priority dots;
  - /day-style `date  name <sub>count</sub>` rows;
  - name-only rows;
  - details placed after the name on the same line, which wraps badly.

## Undo banner

- After ✓ or ✕ from the list or the task screen, the list is redrawn with a toast. ✓ toasts
  `✓ <name> done (+N tokens)`; ✕ toasts `Dropped — ↶ Undo to bring it back`.
- The redrawn list has a banner row at the top: `<sub>✓ Done: <name></sub>` or
  `<sub>✕ Dropped: <name></sub>`, with `[↶ Undo]` right-aligned.
- Only one level of undo, per chat, held 10 minutes in bot memory. The `/tasks` command itself does not
  draw the banner; only redraws do.
- Undo puts the file back into `active/` with `status: active`. For a done task it also takes back the
  tokens it paid (`update_tokens(-N, "Undo: <name>")`). The toast is `↶ Undone`, and the screen the tap
  came from is redrawn.
- The task screen shows `[↶ Undo]` next to its actions when the chat's last action was on that task.

## Task screen (`›`)

From top to bottom:
1. The title, `<b>name</b>`.
2. One small line, `<sub>◷ due Tue 22 Dec · tomorrow · top priority</sub>`. It holds the glyph, the
   due date, the relative count, the priority words, and `· follow up Tue 22 Dec` when
   `state.follow_up` is set and differs from the due date. Anything missing is left out.
   - The glyphs are `◷` (coming up), `○` (idle) and `⚠︎` (overdue).
   - Open issue: ⚠︎ is still drawn as a full-size emoji on Android. The list moved away from it;
     this line has not.
3. A minimal state block, read generically from the card's `state` dict. It is a `<table compact>`
   of at most two rows, each `<td><sub>Label</sub></td><td>value</td>`:
   - `Waiting on`: `state.waiting_on`;
   - `Next`: `state.next`, first line only, cut to 60 characters with `…`.

   A row with an empty value is left out, and the block is left out when both are empty. Stage, refs
   and follow-up rows were tried and rejected as too much.
4. The notes quote: the first 3 meaningful lines of the body, rendered by `markdownExcerpt` and placed
   in a `<blockquote>`.
   - Headings, empty checkboxes, fences and rules are skipped.
   - Wikilinks are removed from the text, since they become buttons. A line left with only filler
     ("See .", "and", punctuation) is dropped.
   - When nothing is left, there is no quote.
5. Links: a normal-size bold `<b>Links</b>` row, with one left-aligned button per distinct wikilink
   (at most 3) right under it, each on its own row, all in one table. A blank line follows
   (`<p>&nbsp;</p>`) to set the links apart from the actions.
   - The label is the link's alias if it has one, else the note's frontmatter `name`, else the
     filename stem in words (sentence case). It is cut to 40 characters with `…`, followed by ` ›`.
   - There is no emoji on these buttons.
6. The actions, centred: `[✓ Done]` (success) and `[✕ Delete]` (danger). ✕ here is a drop to the
   archive, not a hard delete, and can be undone. `[↶ Undo]` is added when it applies. The cell is
   `colspan="2" align="center"`, in the same table as the nav row.
7. The bottom navigation, ONE row of two cells: `[‹ Tasks]` on the left (`breadcrumbCell`), and
   `[‹] [n of N] [›]` in a right-aligned cell (`<td align="right">`).
   - The counter is a pill that does nothing (`tb:z`), so it sits between the arrows.
   - An arrow with nowhere to go is left out.
   - It steps through tasks in the list's order: coming up, needs a decision, everything else.
- Removed from the screen along the way: the New date pad, Pause, the Drop confirmation screen, and the
  📄 prefix. Their server code (`decide` with `pause` and `new_date`) is still there.

## Arrows

- Breadcrumbs (the "top navigation") are drawn at the very bottom of every screen that has them,
  below any prev/next nav row (owner, 2026-12-21). They hold back steps only: the bold
  current-location label is gone, because the screen's title says where you are. The steps are one
  button row in one left-aligned cell, `<tr><td><tg-button-row>…</tg-button-row></td></tr>`
  (`breadcrumbRow`, so a screen can put it in the same table as its nav row). That covers:
  - the task and note screens;
  - the trip card and every trip and stop screen (`tripPath`);
  - /day's block edit view.

  A map image, and the trip card's ⟲ ◐ row under it, stay on top.
- A button that goes back puts `‹` before its label: breadcrumb steps (`‹ Tasks`, `‹ Sun 6 Dec`),
  and the nav row's `‹`. This is the shared `breadcrumbs()` helper, so /day's block
  edit view and the trip and stop screens draw their back steps this way too. An LRM goes in front, so
  a Hebrew label cannot flip the arrow.
- A button that opens or goes forward keeps `›` after its label: the list's wide `[ › ]`, LINKS
  buttons, `Edit ›`, `Stop 3 ›`, and the nav row's `›`.

## Alignment constructs

- Compact pills need a table cell: a `<tg-button-row>` at top level stretches to full width.
- A single-cell row spans the width, and the cell's `align` places the pills:
  - centred: `<tr><td align="center"><tg-button-row>…</tg-button-row></td></tr>` (actions, nav rows);
  - left: `<tr><td><tg-button-row>…</tg-button-row></td></tr>` (breadcrumbs, Links buttons);
  - right: `<td align="right">` (the trip card's menus, the task screen's `‹ n of N ›`);
  - two cells in one row split it: left cell, right cell (the task screen's bottom navigation).
- Rows meant to sit tight are rows of one table. Separate tables, and `<p>` labels between them, open
  vertical gaps. Where a gap is wanted, `<p>&nbsp;</p>` gives one blank line.
- The stop screen's navigation is set out in its own section, below.

## Stop screen (trip card, `stopScreen`; owner, 2026-12-21)

The map image stays on top. Then four sections.
- Sections 1–3 are rows of ONE single-cell table, so their text and pills share one left edge and no
  gaps open between them. The ✎ note is a blockquote, which cannot sit in a cell, so the table breaks
  around it.
- A thin `<hr/>` separates the navigation, with no spacer paragraphs. Round 15's `<p>&nbsp;</p>`
  spacers plus each separate table's own margin made gaps about two lines tall.
1. What: the stop's label as the title in `<b>`, and one small line under it,
   `<sub>✓ 17:36 · 40m</sub>`. The line holds the state glyph, the start, and the length ("now" while
   the stop is open). This is the same pattern as the task screen's title and small line.
2. Answer:
   - the bold question when it is asking;
   - the answer row, left-aligned and compact, e.g. `[★ Coffee] [Just a pause] [✎ Type it]`, with
     `✓ Right` added for a named pending stop;
   - the typing note when ✎ is active;
   - then, when there are map options, a bold `Not <place>?` label with the options right under it,
     two per row and left-aligned, all in one table.
3. Edit: `[Edit stop ›]` centred in its own row. It opens the stop's Edit screen. Editing is kept apart
   from moving between stops. A dismissed stop shows `[↶ It was a stop]` here instead.
4. Navigation, last, under the rule: ONE row of two cells.
   - left: the way back, `[‹ Sat 19 Dec] [‹ <trip>]`, with the trip's name cut to 14 characters so
     the row fits a phone;
   - right (`align="right"`): `[‹] [n of N] [›]`. ‹ and › go to the stops on either side, the
     counter is a `noop` pill (answered by the catch-all), and an arrow with nowhere to go is left out.

   Two back steps and three pager pills come to about 35 characters of labels, so they stay on one line.

## Note screen (a LINKS button)

- The note's name in `<b>`, but only when the body does not open with a heading. A leading `# …`
  heading is the title, so the name would say it twice. Then the body as rich text from
  `markdownToRich` (at most ~3000 source characters).
- Then the way back, the last element: `[‹ Tasks] [‹ <task>]` on one left-aligned row. Each pill
  redraws in place. There is no separate Back button.
- When the note cannot be found, the bot toasts `Note not found` and keeps the current screen.

## md converter (`md-rich.ts`, with tests in `tests/formatters/md-rich.test.ts`)

- Frontmatter is stripped. Rich HTML ignores `\n`, so every break is a tag: `<p>` between blocks and
  `<br/>` inside one.
- Blocks:
  - `#` becomes `<h3>`, and `##` to `######` become `<h4>`;
  - fenced code becomes `<pre>`;
  - `>` lines become a `<blockquote>`;
  - `---`, `***` and `___` become `<hr/>`;
  - `-`, `*`, `+` and `1.`/`1)` lists become `<ul>`/`<ol>`, with one nested level and continuation lines;
  - `[ ]` and `[x]` become ☐ and ☑;
  - other lines become paragraphs.
- Inline:
  - `` `code` `` becomes `<code>`, and nothing inside it is formatted;
  - `**b**`/`__b__` → `<b>`, `*i*`/`_i_` → `<i>`, with word boundaries, so snake_case is safe;
  - `~~s~~` becomes `<s>`;
  - `[text](url)` becomes `<a href>` for http(s) only, and anything else becomes the plain text;
  - `[[target|label]]` becomes `<i>label</i>`, using a supplied label map when there is no alias;
  - `![[embed]]` becomes `🖼 name`.
- Everything else is escaped (`&`, `<`, `>`, and `"` in href).
- `markdownToRich(md, max)` cuts on a block boundary and adds `<p>…</p>`.
- `markdownExcerpt(md, n, labels?)` renders the first n meaningful lines inline, with `•` for bullets
  and ☐/☑ for checkboxes.

## Callback data

All callback data is `tb:<op>[:<arg>]:<slug>`, at most 64 bytes in UTF-8. The slug is the filename stem,
cut on a character boundary to fit. The server and the bot resolve an exact match first, then a unique
prefix.

| Data | Effect |
|---|---|
| `tb:l` | the list (⟲, and the breadcrumbs' ‹ Tasks step) |
| `tb:o:<slug>` | the task screen; ‹ › in the nav row; the note screen's `‹ <task>` step |
| `tb:d:<slug>` | ✓ done, then the list |
| `tb:x:<slug>` | ✕ drop (archive), then the list |
| `tb:u:<l\|o>` | ↶ undo the chat's last ✓/✕, then redraw the list (`l`) or the task (`o`) |
| `tb:r:<slug>` | ↶ on a DROPPED row: restore, then the list |
| `tb:k:<i>:<slug>` | the note named by the i-th distinct wikilink in the task body |
| `tb:z` | the nav row's `n of N` pill: answered silently, does nothing |

Older ops (`tk:`, and `tb:n`/`tb:s`/`tb:t` for the new-date pad) were removed. The legacy `task:view`,
`task:done` and `nav:tasks` callbacks still work, and redraw this list.

## Server routes added by the spike (`apps/vault-server/src/api/routes/tasks.py`, marked `SPIKE`)

- `GET /tasks/board` →
  `{today, done_today: [{name, slug, priority}], dropped_today: [{name, slug}], coming_up: [Item], needs_decision: [Item], by_priority: [Item]}`.
  - `Item` is `{name, slug, priority, due, reason, kind, days}`.
  - `kind` is one of `coming_up`, `overdue`, `idle` or `other`.
  - `days` is the number of days until due, days overdue or days idle, depending on `kind`, and
    `null` for `other`.
  - `reason` is `overdue`, `idle` or `null`.
  - Paused tasks are left out.
- `POST /tasks/{slug}/decide`, with body `{action: done|pause|drop|new_date, new_due?}` →
  `{ok, toast}`.
  - `done` goes through the existing completion path: tokens, archive, Google mark-complete.
  - `drop` calls `archive_task` and stamps `dropped_date`.
  - `pause` sets `status: paused`.
  - `new_date` writes `due_date`.
  - The last done or drop is remembered in server memory, for undo.
- `POST /tasks/{slug}/undo` → `{ok, toast: "↶ Undone"}`. It moves the file back from the archive to
  active, sets `status: active`, and clears `completed_date` and `dropped_date`. For a done task it
  also takes back the tokens. 404 when there is nothing to undo.
- `POST /tasks/{slug}/restore` → `{ok, toast: "↶ Back"}`. Restores a dropped (`status: archived`)
  task. 409 when the task was not dropped.
- `GET /tasks/{slug}/links/{i}` → `{name, content}` for the i-th distinct wikilink. Embeds are
  skipped. The target is resolved by filename stem anywhere in the vault, with `60-knowledge` first,
  then by frontmatter `name` in the knowledge, task, goal and habit folders. 404 when it is missing.
- `GET /tasks/{slug}` (existing) gains `state` (the frontmatter `state` dict, or null) and
  `links: [{target, label}]`, with the label resolved as for the LINKS buttons.
