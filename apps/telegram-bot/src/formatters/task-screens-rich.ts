/** /tasks (memory cards spec §9.6; anatomy in docs/plans/notes/2026-12-21-tasks-ui-spike.md):
 *  a list in sections with compact rows, and the screens under it (a task, a
 *  linked note), each drawn in the same message with its way back at the bottom.
 *
 *  Callback grammar, `tb:<op>[:<arg>]:<ref>`. A ref is the task's slug (its
 *  card's filename stem), or `/` and a 12-hex key of the slug when the slug
 *  would pass Telegram's 64 bytes; `/` cannot be in a filename, so the two never
 *  collide, and the key names one task where a cut slug could name two.
 *   tb:l               the list (⟲, and the breadcrumbs' ‹ Tasks)
 *   tb:o:<ref>         the task screen
 *   tb:d:<ref>         ✓ done           → list
 *   tb:x:<ref>         ✕ drop (retire)  → list
 *   tb:u:<l|o>         ↶ undo the chat's last ✓/✕, then redraw the list (l) or the task (o)
 *   tb:r:<ref>         ↶ on a DROPPED row: bring the task back
 *   tb:k:<i>:<ref>     the note the task's i-th distinct wikilink names
 *  The pager's `n of N` pill is the shared `noop`. */
import { createHash } from "node:crypto";
import type { InputFile } from "grammy";
import type { InputRichMessage } from "@grammyjs/types";
import type { BoardDoneItem, BoardItem, TaskBoard, TaskDetail, TaskNote, TaskUndo } from "@mazkir/shared-types";
import { escapeHtml, userText } from "./telegram.js";
import { button } from "./rich-buttons.js";
import { breadcrumbCell, breadcrumbRow, longDay } from "./breadcrumbs.js";
import { markdownExcerpt, markdownToRich, stripFrontmatter } from "./md-rich.js";

type Rich = InputRichMessage<InputFile>;

/** The chat's last ✓ or ✕, offered back as ↶ Undo: the decide response's `undo`,
 *  with the task it was on. */
export interface LastAction extends TaskUndo {
  slug: string;
  name: string;
}

const CALLBACK_MAX_BYTES = 64;
const WIDE_OPEN = " › ";

// --- callback refs -------------------------------------------------------------

/** A slug's short key, for a slug too long for the callback data. */
function refKey(slug: string): string {
  return `/${createHash("sha256").update(slug).digest("hex").slice(0, 12)}`;
}

/** `tb:<op>[:<arg>]:<ref>`, at most 64 bytes in UTF-8. */
export function tb(op: string, slug: string, arg?: string): string {
  const prefix = arg === undefined ? `tb:${op}:` : `tb:${op}:${arg}:`;
  const whole = prefix + slug;
  return Buffer.byteLength(whole, "utf8") <= CALLBACK_MAX_BYTES ? whole : prefix + refKey(slug);
}

function names(slug: string, ref: string): boolean {
  return ref.startsWith("/") ? refKey(slug) === ref : slug === ref;
}

/** Every pending row once, in the list's order: coming up, needs a decision,
 *  everything else, repeating. The task screen's pager steps through this. */
export function boardOrder(board: TaskBoard): BoardItem[] {
  return [...board.coming_up, ...board.needs_decision, ...board.by_priority, ...board.repeating];
}

/** The pending row a ref names. */
export function findPending(board: TaskBoard, ref: string): BoardItem | undefined {
  return boardOrder(board).find((t) => names(t.slug, ref));
}

/** A row whose screen can open: a pending one, or one done today. */
export function findShown(board: TaskBoard, ref: string): BoardItem | BoardDoneItem | undefined {
  return findPending(board, ref) ?? board.done_today.find((t) => names(t.slug, ref));
}

/** A DROPPED row a ref names. */
export function findDropped(board: TaskBoard, ref: string): BoardDoneItem | undefined {
  return board.dropped.find((t) => names(t.slug, ref));
}

/** Callback data quoted for the attribute it sits in (a slug may hold `&` or `"`). */
function attr(data: string): string {
  return escapeHtml(data).replaceAll('"', "&quot;");
}

function btn(label: string, data: string, style?: string): string {
  return button(label, attr(data), style);
}

// --- words -----------------------------------------------------------------------

/** Text symbols, never emoji: they shrink with `<sub>`, where an emoji keeps its
 *  size (Android draws ⚠ full size even with U+FE0E). */
const GLYPH: Record<BoardItem["kind"], string> = {
  coming_up: "◷", // ◷
  overdue: "▲", // ▲
  missed: "▲",
  idle: "○", // ○
  other: "",
};

/** Priority in words; normal (3) says nothing. */
const PRIORITY_WORDS: Record<number, string> = { 5: "top priority", 4: "high priority", 2: "low priority", 1: "someday" };

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** `tomorrow`, `in 3 days`, `32 days overdue`, `idle 78 days`, `follow up`, or "". */
function count(t: BoardItem): string {
  if (t.reason === "follow_up") return "follow up";
  const d = t.days ?? 0;
  switch (t.kind) {
    case "coming_up": return d === 0 ? "today" : d === 1 ? "tomorrow" : `in ${d} days`;
    case "overdue":
    case "missed": return `${plural(d, "day")} overdue`;
    case "idle": return `idle ${plural(d, "day")}`;
    default: return "";
  }
}

/** `22 Dec`. */
function shortDay(iso: string): string {
  return longDay(iso).split(" ").slice(1).join(" ");
}

/** The row's small line: `22 Dec · tomorrow · top priority`, `idle 78 days`. */
function details(t: BoardItem): string {
  const date = t.kind === "idle" || !t.due ? "" : shortDay(t.due);
  return [date, count(t), PRIORITY_WORDS[t.priority] ?? ""].filter(Boolean).join(" · ");
}

/** A repeating task before its heads-up: ✓ would be refused as too early. */
function completable(t: BoardItem): boolean {
  return t.task && !(t.repeating && t.kind === "other");
}

// --- the list ----------------------------------------------------------------------

/** The bullet in its own cell, so the details line starts under the title. */
function bulletRow(bullet: string, title: string, sub: string, buttons: string[]): string {
  const text = `${title}${sub ? `<br/><sub>${escapeHtml(sub)}</sub>` : ""}`;
  return `<tr><td>${bullet}</td><td>${text}</td>`
    + `<td align="right"><tg-button-row>${buttons.join("")}</tg-button-row></td></tr>`;
}

/** `[✓] [✕] [ › ]`; a row that cannot be done now (a card that is not a task, a
 *  repeating task before its heads-up) offers › alone, and its screen says the rest. */
function pendingRow(t: BoardItem): string {
  const buttons = completable(t)
    ? [btn("✓", tb("d", t.slug), "success"), btn("✕", tb("x", t.slug), "danger"), btn(WIDE_OPEN, tb("o", t.slug))]
    : [btn(WIDE_OPEN, tb("o", t.slug))];
  return bulletRow("○", userText(t.name), details(t), buttons);
}

function section(label: string, rows: string[]): string[] {
  return rows.length ? [`<p><sub><b>${label}</b></sub></p>`, `<table compact>${rows.join("")}</table>`] : [];
}

function undoLine(last: LastAction, from: "l" | "o"): string {
  const what = last.action === "done" ? "✓ Done" : "✕ Dropped";
  return "<table><tr>"
    + `<td><sub>${what}: ${userText(last.name)}</sub></td>`
    + `<td align="right"><tg-button-row>${btn("↶ Undo", `tb:u:${from}`)}</tg-button-row></td>`
    + "</tr></table>";
}

export function buildTaskListRich(board: TaskBoard, last?: LastAction): Rich {
  const pending = boardOrder(board);
  const undo = last ? undoLine(last, "l") : "";
  const decide = board.coming_up.length + board.needs_decision.length;
  const summary = [
    pending.length ? `${pending.length} active` : "",
    board.coming_up.length ? `${board.coming_up.length} coming up` : "",
    board.needs_decision.length
      ? `${board.needs_decision.length} need${board.needs_decision.length === 1 ? "s" : ""} a decision`
      : "",
  ].filter(Boolean).join(" · ");
  const done = board.done_today.map((d) =>
    bulletRow("●", userText(d.name), "", [btn(WIDE_OPEN, tb("o", d.slug))]));
  const dropped = board.dropped.map((d) =>
    bulletRow("✕", `<s>${userText(d.name)}</s>`, "", [btn("↶", tb("r", d.slug))]));
  const parts = [
    "<h2>Tasks</h2>",
    "<table><tr>"
      + `<td><sub>${summary}</sub></td>`
      + `<td align="right"><tg-button-row>${btn("⟲", "tb:l")}</tg-button-row></td>`
      + "</tr></table>",
    undo,
    ...(pending.length ? [] : ["<p>No active tasks. Enjoy the calm!</p>"]),
    ...section("COMING UP", board.coming_up.map(pendingRow)),
    ...section("NEEDS A DECISION", board.needs_decision.map(pendingRow)),
    ...section(decide ? "EVERYTHING ELSE" : "BY PRIORITY", board.by_priority.map(pendingRow)),
    ...section("REPEATING", board.repeating.map(pendingRow)),
    ...section("DONE TODAY", done),
    ...section("DROPPED", dropped),
    // A rich message is only as wide as its widest content, so one short task
    // made a narrow bubble. A closing rule spans the width, as in /day.
    "<p>&nbsp;</p><hr>",
  ];
  return { html: parts.filter(Boolean).join("\n") };
}

// --- the task screen -------------------------------------------------------------------

function str(v: unknown): string {
  return v === null || v === undefined ? "" : String(v).trim();
}

/** Cut to `max` characters, with …. */
function clip(s: string, max = 40): string {
  const chars = [...s];
  return chars.length > max ? `${chars.slice(0, max - 1).join("").trimEnd()}…` : s;
}

/** The essentials of the card's `state`: Waiting on and Next, at most two small
 *  rows; nothing when both are empty. */
function stateBlock(state: Record<string, unknown> | null): string {
  if (!state) return "";
  const rows = [
    ["Waiting on", str(state.waiting_on)],
    ["Next", clip(str(state.next).split("\n")[0] ?? "", 60)],
  ].filter(([, v]) => v);
  if (!rows.length) return "";
  return `<table compact>${rows.map(([k, v]) => `<tr><td><sub>${k}</sub></td><td>${userText(v!)}</td></tr>`).join("")}</table>`;
}

/** The notes without their wikilinks (those are the Links buttons). A line left
 *  with only "See", "and" or punctuation is dropped. */
function withoutLinks(content: string): string {
  return content
    .split("\n")
    .map((line) => {
      if (!/(?<!!)\[\[/.test(line)) return line;
      const cut = line.replace(/(?<!!)\[\[[^\]]*\]\]/g, "").replace(/\s+([.,;:!?)])/g, "$1").replace(/\s{2,}/g, " ");
      const rest = cut.replace(/\b(see|also|and|or|in|at|the)\b/gi, "").replace(/[\s\p{P}]/gu, "");
      return rest ? cut.trimEnd() : null;
    })
    .filter((l): l is string => l !== null)
    .join("\n");
}

/** `▲ due Thu 19 Nov · 32 days overdue · high priority · follow up Thu 24 Dec`;
 *  for a task no longer pending, `● done` or `✕ dropped`. */
function smallLine(item: BoardItem | undefined, task: TaskDetail): string {
  if (!item) return task.status === "done" ? "● done" : task.status === "retired" ? "✕ dropped" : "";
  const followUp = str(task.state?.follow_up).slice(0, 10);
  const follow = /^\d{4}-\d{2}-\d{2}$/.test(followUp) && followUp !== item.due ? `follow up ${longDay(followUp)}` : "";
  const bits = [
    item.due && item.kind !== "idle" ? `due ${longDay(item.due)}` : "",
    item.reason === "follow_up" ? "" : count(item),
    PRIORITY_WORDS[item.priority] ?? "",
    follow,
  ].filter(Boolean);
  const glyph = GLYPH[item.kind];
  return bits.length ? `${glyph ? `${glyph} ` : ""}${bits.join(" · ")}` : "";
}

function leftRow(buttons: string[]): string {
  return `<tr><td><tg-button-row>${buttons.join("")}</tg-button-row></td></tr>`;
}

/** `[‹] [n of N] [›]`, right-aligned; an arrow with nowhere to go is left out. */
function pagerCell(board: TaskBoard, item: BoardItem): string {
  const all = boardOrder(board);
  const at = all.findIndex((x) => x.slug === item.slug);
  const prev = at > 0 ? all[at - 1] : undefined;
  const next = at < all.length - 1 ? all[at + 1] : undefined;
  const steps = [
    prev ? btn("‹", tb("o", prev.slug)) : "",
    btn(`${at + 1} of ${all.length}`, "noop"),
    next ? btn("›", tb("o", next.slug)) : "",
  ].filter(Boolean).join("");
  return `<td align="right"><tg-button-row>${steps}</tg-button-row></td>`;
}

/** The task screen: title and small line, state, the notes' first lines, Links,
 *  the actions centred, then one row with the way back and the pager. */
export function buildTaskScreenRich(board: TaskBoard, task: TaskDetail, last?: LastAction): Rich {
  const item = boardOrder(board).find((t) => t.slug === task.slug);
  const meta = smallLine(item, task);
  let html = `<p><b>${userText(task.name)}</b>${meta ? `<br/><sub>${escapeHtml(meta)}</sub>` : ""}</p>`
    + stateBlock(task.state);
  const quote = markdownExcerpt(withoutLinks(task.content), 3);
  if (quote) html += `<blockquote>${quote}</blockquote>`;
  const links = task.links.slice(0, 3);
  if (links.length) {
    html += "<table><tr><td><b>Links</b></td></tr>"
      + links.map((l, i) => leftRow([btn(`${userText(clip(l.label))} ›`, tb("k", task.slug, String(i)))])).join("")
      + "</table><p>&nbsp;</p>";
  }
  const actions = [
    item && completable(item) ? btn("✓ Done", tb("d", task.slug), "success") : "",
    item?.task ? btn("✕ Delete", tb("x", task.slug), "danger") : "",
    last && last.slug === task.slug ? btn("↶ Undo", "tb:u:o") : "",
  ].filter(Boolean);
  const pager = item ? pagerCell(board, item) : "";
  const span = pager ? ' colspan="2"' : "";
  const actionRow = actions.length
    ? `<tr><td${span} align="center"><tg-button-row>${actions.join("")}</tg-button-row></td></tr>`
    : "";
  const back = breadcrumbCell([{ label: "Tasks", data: "tb:l" }, { label: task.name }]);
  return { html: `${html}<table>${actionRow}<tr>${back}${pager}</tr></table>` };
}

// --- the note screen ------------------------------------------------------------------

/** A linked note as rich text; its way back is `[‹ Tasks] [‹ <task>]`, last. */
export function buildNoteRich(task: { name: string; slug: string }, note: TaskNote): Rich {
  const body = markdownToRich(note.content, 3000);
  // A body that opens with a heading already titles the screen.
  const titled = /^#{1,6}\s/.test(stripFrontmatter(note.content).trimStart());
  const html = (titled ? "" : `<p><b>${userText(note.name)}</b></p>`)
    + (body || "<p><i>Empty note.</i></p>")
    + `<table>${breadcrumbRow([
      { label: "Tasks", data: "tb:l" },
      { label: task.name, data: attr(tb("o", task.slug)) },
      { label: note.name },
    ])}</table>`;
  return { html };
}
