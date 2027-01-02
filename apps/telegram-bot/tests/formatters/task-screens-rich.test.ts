import { describe, it, expect } from "vitest";
import type { BoardItem, TaskBoard, TaskDetail } from "@mazkir/shared-types";
import {
  buildTaskListRich, buildTaskScreenRich, buildNoteRich, findPending, findShown, tb,
} from "../../src/formatters/task-screens-rich.js";
import { plain } from "../helpers/plain.js";

const item = (o: Partial<BoardItem>): BoardItem => ({
  name: "Task", slug: "Task", priority: 3, due: null, reason: null, kind: "other", days: null,
  repeating: false, task: true, ...o,
});

const emptyBoard = (o: Partial<TaskBoard> = {}): TaskBoard => ({
  today: "2026-12-21", coming_up: [], needs_decision: [], by_priority: [], repeating: [],
  done_today: [], dropped: [], ...o,
});

const PASSPORT = item({
  name: "Renew passport", slug: "Renew passport", priority: 5, due: "2026-12-22",
  reason: "due", kind: "coming_up", days: 1,
});
const TAXES = item({
  name: "File taxes", slug: "File taxes", priority: 4, due: "2026-11-19",
  reason: "overdue", kind: "overdue", days: 32,
});
const GUITAR = item({ name: "Learn guitar", slug: "Learn guitar", kind: "idle", reason: "idle", days: 78 });
const BIKE = item({ name: "Fix the bike", slug: "Fix the bike", priority: 2 });

const FULL = emptyBoard({
  coming_up: [PASSPORT],
  needs_decision: [TAXES, GUITAR],
  by_priority: [BIKE],
  done_today: [{ name: "Buy milk", slug: "Buy milk", priority: 3 }],
  dropped: [{ name: "Old idea", slug: "Old idea", priority: 3 }],
});

const html = (r: { html?: string }) => plain(r.html ?? "");
const buttons = (h: string) =>
  [...h.matchAll(/<tg-button type="callback_data" data="([^"]*)"(?: style="([^"]*)")?>([^<]*)<\/tg-button>/g)]
    .map((m) => ({ data: m[1]!, style: m[2], label: m[3]! }));
/** callback_data as Telegram gets it: the attribute with its entities decoded. */
const decoded = (data: string) => data.replaceAll("&quot;", '"').replaceAll("&lt;", "<").replaceAll("&gt;", ">").replaceAll("&amp;", "&");

const detail = (o: Partial<TaskDetail> = {}): TaskDetail => ({
  name: "File taxes", slug: "File taxes", status: "active", priority: 4, due_date: "2026-11-19",
  path: "20-cards/activities/File taxes.md", content: "", state: null, links: [], ...o,
});

describe("the /tasks list", () => {
  it("list renders the five sections in order and omits empty ones", () => {
    const h = html(buildTaskListRich(FULL));
    const labels = [...h.matchAll(/<p><sub><b>([A-Z ]+)<\/b><\/sub><\/p>/g)].map((m) => m[1]);
    expect(labels).toEqual(["COMING UP", "NEEDS A DECISION", "EVERYTHING ELSE", "DONE TODAY", "DROPPED"]);
    expect(h.indexOf("<h2>Tasks</h2>")).toBe(0);

    const only = html(buildTaskListRich(emptyBoard({ by_priority: [BIKE] })));
    expect([...only.matchAll(/<p><sub><b>([A-Z ]+)<\/b><\/sub><\/p>/g)].map((m) => m[1])).toEqual(["BY PRIORITY"]);
  });

  it("a repeating task before its heads-up is listed under REPEATING, after everything else", () => {
    const rent = item({ name: "Pay rent", slug: "Pay rent", due: "2026-12-31", repeating: true });
    const h = html(buildTaskListRich(emptyBoard({ by_priority: [BIKE], repeating: [rent], done_today: FULL.done_today })));
    const labels = [...h.matchAll(/<p><sub><b>([A-Z ]+)<\/b><\/sub><\/p>/g)].map((m) => m[1]);
    expect(labels).toEqual(["BY PRIORITY", "REPEATING", "DONE TODAY"]);
    // Done before its heads-up would be refused, so it offers › alone.
    const row = h.slice(h.indexOf("Pay rent"));
    expect(buttons(row.slice(0, row.indexOf("</tr>"))).map((b) => b.data)).toEqual(["tb:o:Pay rent"]);
    expect(row).toContain("<sub>31 Dec</sub>");
  });

  it("ends with a full-width rule, so a short list does not shrink the message", () => {
    // A rich message is as wide as its widest content: one short task made the
    // bubble narrow when the nav redrew /day as /tasks (owner, 25 Dec).
    for (const board of [FULL, emptyBoard({ coming_up: [BIKE] }), emptyBoard()]) {
      expect(html(buildTaskListRich(board)).endsWith("<p>&nbsp;</p><hr>")).toBe(true);
    }
  });

  it("the summary counts what is pending, and leaves zero counts out", () => {
    expect(html(buildTaskListRich(FULL))).toContain("<sub>4 active · 1 coming up · 2 need a decision</sub>");
    expect(html(buildTaskListRich(emptyBoard({ by_priority: [BIKE] })))).toContain("<sub>1 active</sub>");
    const h = html(buildTaskListRich(FULL));
    expect(buttons(h).find((b) => b.label === "⟲")?.data).toBe("tb:l");
  });

  it("row has bullet cell, title with aligned details, and ✓ ✕ › pills", () => {
    const h = html(buildTaskListRich(FULL));
    expect(h).toContain(
      '<tr><td>○</td><td>Renew passport<br/><sub>22 Dec · tomorrow · top priority</sub></td>'
      + '<td align="right"><tg-button-row>'
      + '<tg-button type="callback_data" data="tb:d:Renew passport" style="success">✓</tg-button>'
      + '<tg-button type="callback_data" data="tb:x:Renew passport" style="danger">✕</tg-button>'
      + '<tg-button type="callback_data" data="tb:o:Renew passport"> › </tg-button>'
      + "</tg-button-row></td></tr>",
    );
    expect(h).toContain("<td>File taxes<br/><sub>19 Nov · 32 days overdue · high priority</sub></td>");
    expect(h).toContain("<td>Learn guitar<br/><sub>idle 78 days</sub></td>");
    expect(h).toContain("<td>Fix the bike<br/><sub>low priority</sub></td>");
    // Done rows: ● and › only; dropped rows: ✕, a struck name and ↶.
    expect(h).toContain('<tr><td>●</td><td>Buy milk</td><td align="right"><tg-button-row><tg-button type="callback_data" data="tb:o:Buy milk"> › </tg-button></tg-button-row></td></tr>');
    expect(h).toContain('<tr><td>✕</td><td><s>Old idea</s></td><td align="right"><tg-button-row><tg-button type="callback_data" data="tb:r:Old idea">↶</tg-button></tg-button-row></td></tr>');
  });

  it("a row with nothing to say has no second line", () => {
    const h = html(buildTaskListRich(emptyBoard({ by_priority: [item({ name: "Plain", slug: "Plain" })] })));
    expect(h).toContain("<td>Plain</td>");
  });

  it("a card under COMING UP for its follow-up offers › only when it is not a task", () => {
    const call = item({ name: "Call Robin", slug: "Call Robin", reason: "follow_up", kind: "coming_up", task: false });
    const chase = item({ name: "Chase invoice", slug: "Chase invoice", reason: "follow_up", kind: "coming_up" });
    const h = html(buildTaskListRich(emptyBoard({ coming_up: [call, chase] })));
    expect(h).toContain("<td>Call Robin<br/><sub>follow up</sub></td>");
    expect(buttons(h).filter((b) => b.data.includes("Call Robin")).map((b) => b.data)).toEqual(["tb:o:Call Robin"]);
    // A task listed for its follow-up can still be done or dropped.
    expect(buttons(h).filter((b) => b.data.includes("Chase invoice")).map((b) => b.data))
      .toEqual(["tb:d:Chase invoice", "tb:x:Chase invoice", "tb:o:Chase invoice"]);
  });

  it("no emoji glyph in any details or small line", () => {
    const missed = item({ name: "Pay rent", slug: "Pay rent", due: "2026-11-30", reason: "missed", kind: "missed", days: 21, repeating: true });
    const board = { ...FULL, needs_decision: [TAXES, missed, GUITAR] };
    const screens = [
      html(buildTaskListRich(board)),
      html(buildTaskScreenRich(board, detail())),
      html(buildTaskScreenRich(board, detail({ name: "Renew passport", slug: "Renew passport", due_date: "2026-12-22" }))),
      html(buildTaskScreenRich(board, detail({ name: "Learn guitar", slug: "Learn guitar", due_date: null }))),
      html(buildTaskScreenRich(board, detail({ name: "Pay rent", slug: "Pay rent", due_date: "2026-11-30" }))),
    ];
    for (const h of screens) {
      for (const glyph of ["⚠", "⏰", "🔴", "️", "︎"]) expect(h).not.toContain(glyph);
    }
    expect(screens[1]).toContain("<sub>▲ due Thu 19 Nov · 32 days overdue · high priority</sub>");
    expect(screens[2]).toContain("<sub>◷ due Tue 22 Dec · tomorrow · top priority</sub>");
    expect(screens[3]).toContain("<sub>○ idle 78 days</sub>");
    expect(screens[4]).toContain("<sub>▲ due Mon 30 Nov · 21 days overdue</sub>");
  });

  it("callback data fits 64 bytes for a long Hebrew name", () => {
    // Two tasks sharing a long Hebrew prefix: a cut slug would name both.
    const stem = "לחדש את הדרכון של כל המשפחה לפני הנסיעה הגדולה לחו״ל";
    const a = item({ name: `${stem} באביב`, slug: `${stem} באביב`, kind: "coming_up", reason: "due", due: "2026-12-23", days: 2 });
    const b = item({ name: `${stem} בקיץ`, slug: `${stem} בקיץ` });
    const board = emptyBoard({ coming_up: [a], by_priority: [b], done_today: [{ name: `${stem} אז`, slug: `${stem} אז`, priority: 3 }] });
    const h = html(buildTaskListRich(board)) + html(buildTaskScreenRich(board, detail({
      name: a.name, slug: a.slug, links: [{ target: "x", label: "X" }, { target: "y", label: "Y" }],
    })));
    const all = buttons(h).map((x) => decoded(x.data));
    expect(all.length).toBeGreaterThan(8);
    for (const data of all) expect(Buffer.byteLength(data, "utf8")).toBeLessThanOrEqual(64);
    // Every button that names a task names the right one.
    const ref = (data: string) => data.replace(/^tb:[a-z]:(?:\d+:)?/, "");
    for (const d of all.filter((x) => /^tb:[dxk]:/.test(x))) {
      expect([a.slug, b.slug]).toContain(findPending(board, ref(d))?.slug);
    }
    expect(findPending(board, ref(tb("d", a.slug)))?.slug).toBe(a.slug);
    expect(findPending(board, ref(tb("d", b.slug)))?.slug).toBe(b.slug);
    expect(findPending(board, ref(tb("k", a.slug, "1")))?.slug).toBe(a.slug);
    expect(findShown(board, ref(tb("o", `${stem} אז`)))?.slug).toBe(`${stem} אז`);
    // A short slug is carried as itself.
    expect(tb("o", "Fix the bike")).toBe("tb:o:Fix the bike");
  });

  it("escapes names and quotes callback data", () => {
    const odd = item({ name: 'Email <boss> re "R&D"', slug: 'Email boss re "R&D"' });
    const h = html(buildTaskListRich(emptyBoard({ by_priority: [odd] })));
    expect(h).toContain("Email &lt;boss&gt; re \"R&amp;D\"");
    expect(h).toContain('data="tb:o:Email boss re &quot;R&amp;D&quot;"');
    expect(h).not.toContain("<boss>");
  });

  it("draws the undo banner it is given, above the sections", () => {
    const h = html(buildTaskListRich(FULL, { slug: "Buy milk", name: "Buy milk", action: "done" }));
    expect(h).toContain('<td><sub>✓ Done: Buy milk</sub></td><td align="right"><tg-button-row><tg-button type="callback_data" data="tb:u:l">↶ Undo</tg-button>');
    expect(h.indexOf("↶ Undo")).toBeLessThan(h.indexOf("COMING UP"));
    expect(html(buildTaskListRich(FULL, { slug: "Old idea", name: "Old idea", action: "drop" }))).toContain("<sub>✕ Dropped: Old idea</sub>");
  });

  it("an empty board says so", () => {
    expect(html(buildTaskListRich(emptyBoard()))).toContain("No active tasks");
  });
});

describe("the task screen", () => {
  const screen = (d: Partial<TaskDetail>, last?: Parameters<typeof buildTaskScreenRich>[2]) =>
    html(buildTaskScreenRich(FULL, detail(d), last));

  it("task screen order: title, small line, state, quote, Links, actions, then one nav row (back left, pager right)", () => {
    const h = screen({
      content: "Gather the forms.\nSee [[Tax forms|the forms]].\n\nAsk [[Robin]] about the deduction.\n- [ ]\nThird line\nFourth line",
      state: { waiting_on: "Accountant", next: "Send receipts\nand more", follow_up: "2026-12-24" },
      links: [{ target: "Tax forms", label: "the forms" }, { target: "Robin", label: "Robin" }],
    });
    const at = (s: string) => {
      const i = h.indexOf(s);
      expect(i, s).toBeGreaterThanOrEqual(0);
      return i;
    };
    const order = [
      at("<b>File taxes</b>"),
      at("<sub>▲ due Thu 19 Nov · 32 days overdue · high priority · follow up Thu 24 Dec</sub>"),
      at("<td><sub>Waiting on</sub></td><td>Accountant</td>"),
      at("<td><sub>Next</sub></td><td>Send receipts</td>"),
      at("<blockquote>Gather the forms.<br/>Ask about the deduction.<br/>Third line</blockquote>"),
      at("<b>Links</b>"),
      at('data="tb:k:0:File taxes">the forms ›'),
      at('data="tb:k:1:File taxes">Robin ›'),
      at("<p>&nbsp;</p>"),
      at('<td colspan="2" align="center"><tg-button-row><tg-button type="callback_data" data="tb:d:File taxes" style="success">✓ Done</tg-button><tg-button type="callback_data" data="tb:x:File taxes" style="danger">✕ Delete</tg-button></tg-button-row></td>'),
      at('data="tb:l">‹ Tasks'),
      at('<td align="right"><tg-button-row>'),
    ];
    expect([...order].sort((x, y) => x - y)).toEqual(order);
    expect(h).not.toContain("Fourth line");
    // One nav row: ‹ Tasks on the left, then ‹ 2 of 4 › on the right.
    const nav = h.slice(h.lastIndexOf("<tr>"));
    expect(buttons(nav)).toEqual([
      { data: "tb:l", style: undefined, label: "‹ Tasks" },
      { data: "tb:o:Renew passport", style: undefined, label: "‹" },
      { data: "noop", style: undefined, label: "2 of 4" },
      { data: "tb:o:Learn guitar", style: undefined, label: "›" },
    ]);
    expect(nav).toMatch(/^<tr><td><tg-button-row>.*<\/tg-button-row><\/td><td align="right"><tg-button-row>.*<\/tg-button-row><\/td><\/tr><\/table>$/);
  });

  it("an arrow with nowhere to go is left out; empty state, notes and links draw nothing", () => {
    const h = screen({ name: "Renew passport", slug: "Renew passport", due_date: "2026-12-22" });
    const nav = buttons(h.slice(h.lastIndexOf("<tr>"))).map((b) => b.label);
    expect(nav).toEqual(["‹ Tasks", "1 of 4", "›"]);
    expect(h).not.toContain("<blockquote>");
    expect(h).not.toContain("Links");
    expect(h).not.toContain("Waiting on");
  });

  it("offers ↶ Undo beside the actions when the chat's last ✓/✕ was this task", () => {
    const h = screen({}, { slug: "File taxes", name: "File taxes", action: "drop" });
    expect(buttons(h).map((b) => b.data)).toContain("tb:u:o");
    expect(buttons(screen({}, { slug: "Other", name: "Other", action: "drop" })).map((b) => b.data)).not.toContain("tb:u:o");
  });

  it("a task done today has no actions and no pager", () => {
    const h = screen({ name: "Buy milk", slug: "Buy milk", status: "done", due_date: null });
    expect(h).toContain("<sub>● done</sub>");
    expect(buttons(h).map((b) => b.data)).toEqual(["tb:l"]);
  });

  it("a card listed for its follow-up has ✓ and ✕ only when it is a task", () => {
    const call = item({ name: "Call Robin", slug: "Call Robin", reason: "follow_up", kind: "coming_up", task: false });
    const chase = item({ name: "Chase invoice", slug: "Chase invoice", reason: "follow_up", kind: "coming_up" });
    const board = emptyBoard({ coming_up: [call, chase] });
    const h = html(buildTaskScreenRich(board, detail({ name: "Call Robin", slug: "Call Robin", due_date: null, priority: 3 })));
    expect(buttons(h).map((b) => b.data)).toEqual(["tb:l", "noop", "tb:o:Chase invoice"]);
    const t = html(buildTaskScreenRich(board, detail({ name: "Chase invoice", slug: "Chase invoice", due_date: null, priority: 3 })));
    expect(buttons(t).map((b) => b.data)).toEqual(["tb:d:Chase invoice", "tb:x:Chase invoice", "tb:l", "tb:o:Call Robin", "noop"]);
  });
});

describe("the note screen", () => {
  it("link button opens the note screen with Back to task", () => {
    const h = html(buildNoteRich({ name: "File taxes", slug: "File taxes" }, { name: "Tax forms", content: "Form **106** and 867." }));
    expect(h.indexOf("<p><b>Tax forms</b></p>")).toBe(0);
    expect(h).toContain("<b>106</b>");
    expect(buttons(h)).toEqual([
      { data: "tb:l", style: undefined, label: "‹ Tasks" },
      { data: "tb:o:File taxes", style: undefined, label: "‹ File taxes" },
    ]);
    expect(h.endsWith("</table>")).toBe(true);
  });

  it("a note that opens with a heading is titled once", () => {
    const h = html(buildNoteRich({ name: "File taxes", slug: "File taxes" }, { name: "Tax forms", content: "# Tax forms\nbody" }));
    expect(h.match(/Tax forms/g)).toHaveLength(1);
  });
});
