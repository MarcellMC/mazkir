// Hebrew in a name must not turn the line around it (owner, 2026-12-14: "Hebrew
// in trip title breaks the markup"). Telegram picks a line's direction from its
// first strong letter, and `┌ ● 20:27 <name>` has none before the name, so a
// Hebrew name made the whole row right-to-left: ┌ jumped to the right edge and a
// crumb's › showed as ‹. Every user-written string is drawn as LRM + FSI…PDI:
// the mark keeps the line left-to-right, the isolate keeps the name's own
// direction inside it. The week bar's LRI…PDI proved isolates work on device.
import { describe, it, expect } from "vitest";
import type { TripCard, TripCardPart } from "@mazkir/shared-types";
import { userText } from "../../src/formatters/telegram.js";
import { treeRows } from "../../src/formatters/trip-tree.js";
import { breadcrumbs } from "../../src/formatters/breadcrumbs.js";
import { tripCardRich } from "../../src/formatters/trip-card-rich.js";
import { stopScreen } from "../../src/formatters/trip-screens-rich.js";
import { buildReceiptRich } from "../../src/formatters/receipt-rich.js";

const LRM = "‎";
const FSI = "⁨";
const PDI = "⁩";
const HE = "בריכה עירונית";
const ISOLATED = `${LRM}${FSI}${HE}${PDI}`;

function part(over: Partial<TripCardPart>): TripCardPart {
  return {
    id: "s1", kind: "stop", name: HE, state: "approved",
    start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T10:20:00+02:00",
    depth: 1, guesses: [], places: [], open: false, ...over,
  };
}

function card(over: Partial<TripCard> = {}): TripCard {
  return {
    id: "abcdef1234567890", version: 7, name: HE, state: "approved",
    left: "2026-01-05T09:30:00+02:00", back: "2026-01-05T11:00:00+02:00",
    open: false, km: 3.2, can_undo: false, has_map: false,
    parts: [part({})], ...over,
  };
}

describe("user text keeps the line left-to-right", () => {
  it("is a left-to-right mark, then the escaped text in a first-strong isolate", () => {
    expect(userText(HE)).toBe(ISOLATED);
    expect(userText("<a & b>")).toBe(`${LRM}${FSI}&lt;a &amp; b&gt;${PDI}`);
  });

  it("isolates the trip's name and a stop's name in the tree", () => {
    const rows = treeRows(card(), { withButtons: false });
    expect(rows[0]).toContain(ISOLATED);
    expect(rows[1]).toContain(ISOLATED);
  });

  it("isolates a crumb's label and marks the line LTR, so its ‹ stays a ‹", () => {
    const h = breadcrumbs([{ label: HE, data: "tc:x" }, { label: HE }]);
    expect(h).toContain(`‹ ${ISOLATED}`);
    expect(h).toContain(`\u200e‹ ${ISOLATED}`);
  });

  it("cuts a long crumb by whole characters, never inside an emoji", () => {
    const h = breadcrumbs([{ label: `${"a".repeat(16)}👩‍👩‍👧 park`, data: "tc:x" }, { label: "x" }]);
    expect(h).toContain(`${"a".repeat(16)}👩‍👩‍👧…`);
  });

  it("isolates the trip's name on the card and a stop's name on its screen", () => {
    expect(tripCardRich(card(), { hasMap: false })).toContain(ISOLATED);
    expect(stopScreen(card(), 0).html).toContain(ISOLATED);
  });

  it("starts each receipt line's text left-to-right", () => {
    const { html } = buildReceiptRich({
      turn_id: "t1", text: "", open_question: null, undo: null,
      lines: [{ id: 0, glyph: "✓", when: null, text: `${HE} 10:00–11:00`, buttons: [], depth: 0 }],
    } as never);
    expect(html).toContain(`<td>${LRM}${HE} 10:00–11:00`);
  });
});
