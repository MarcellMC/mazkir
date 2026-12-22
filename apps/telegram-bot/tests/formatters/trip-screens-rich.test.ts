import { describe, it, expect } from "vitest";
import type { TripCard, TripCardPart } from "@mazkir/shared-types";
import {
  stopScreen, stopEditScreen, renameScreen, timesScreen, splitScreen, tripMenu, notRightScreen, tripNameGuesses, prevStopIndex,
  logicalDay,
} from "../../src/formatters/trip-screens-rich.js";
import { plain } from "../helpers/plain.js";

function part(over: Partial<TripCardPart> = {}): TripCardPart {
  return {
    id: "s1", kind: "stop", name: "Cafe", state: "pending",
    start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T11:00:00+02:00",
    depth: 1, guesses: ["Bakery", "Market"],
    places: [{ letter: "a", label: "Corner shop", distance_m: 20 }, { letter: "b", label: "Park", distance_m: 40 }],
    open: false, ...over,
  };
}
function card(over: Partial<TripCard> = {}): TripCard {
  return {
    id: "abcdef1234567890", version: 3, name: "Errand run", state: "pending",
    left: "2026-01-05T09:30:00+02:00", back: "2026-01-05T12:00:00+02:00",
    open: false, km: 3.2, can_undo: false, has_map: true,
    parts: [part(), part({ id: "s2", name: null, state: "asked", start: "2026-01-05T11:10:00+02:00", end: "2026-01-05T11:40:00+02:00" })],
    ...over,
  };
}
const cbs = (h: string) => [...h.matchAll(/data="([^"]*)"/g)].map((m) => m[1]!);
const all = (c: TripCard) => [
  stopScreen(c, 0), stopScreen(c, 1), stopEditScreen(c, 1), renameScreen(c), timesScreen(c, 0, 0, 0), timesScreen(c, 1, 5, -5),
  splitScreen(c, 0), tripMenu(c), notRightScreen(c),
];

/** The breadcrumbs, the last row of a screen (owner, 2026-12-21): the back steps' labels. */
function pathOf(raw: string): string[] {
  const h = plain(raw);
  const t = h.slice(h.lastIndexOf("<tr>"));
  // The stop screen shares the row with its pager (‹, n of N, ›): only the steps back.
  return [...t.matchAll(/<tg-button[^>]*>([^<]*)<\/tg-button>/g)].map((m) => m[1]!).filter((l) => l.startsWith("‹ "));
}

describe("trip screen breadcrumbs", () => {
  it("each screen ends with its path", () => {
    const c = card();
    expect(pathOf(stopScreen(c, 0).html)).toEqual(["‹ Mon 5 Jan", "‹ Errand run"]);
    expect(pathOf(stopScreen(c, 1).html)).toEqual(["‹ Mon 5 Jan", "‹ Errand run"]);
    expect(pathOf(stopEditScreen(c, 1).html)).toEqual(["‹ Mon 5 Jan", "‹ Errand run", "‹ Stop 2"]);
    expect(pathOf(renameScreen(c).html)).toEqual(["‹ Mon 5 Jan", "‹ Errand run"]);
    expect(pathOf(timesScreen(c, 0, 0, 0).html)).toEqual(["‹ Mon 5 Jan", "‹ Errand run", "‹ Cafe"]);
    expect(pathOf(splitScreen(c, 0).html)).toEqual(["‹ Mon 5 Jan", "‹ Errand run", "‹ Cafe"]);
    expect(pathOf(tripMenu(c).html)).toEqual(["‹ Mon 5 Jan", "‹ Errand run"]);
    expect(pathOf(notRightScreen(c).html)).toEqual(["‹ Mon 5 Jan", "‹ Errand run"]);
    expect(pathOf(stopScreen(c, 9).html)).toEqual(["‹ Mon 5 Jan", "‹ Errand run"]);
    expect(pathOf(stopScreen(card({ name: null }), 0).html)).toEqual(["‹ Mon 5 Jan", "‹ Trip"]);
  });
  it("stop screen: hr then one nav row with crumbs left and pager right", () => {
    const h = plain(stopScreen(card(), 1).html);
    // The map stays on top; then what, answer and edit as ONE single-cell table;
    // then a rule; then the navigation, last (owner, 2026-12-21).
    expect(h.startsWith('<img src="tg://photo?id=map"/><table>')).toBe(true);
    const [body, nav] = h.split("<hr/>");
    expect(h.split("<hr/>")).toHaveLength(2);
    expect(body!.match(/<table>/g)).toHaveLength(1);
    expect(body).not.toContain("<p>");
    expect([...body!.matchAll(/<tr>(.*?)<\/tr>/g)].every((m) => m[1]!.match(/<td/g)!.length === 1)).toBe(true);
    // Edit is centred on its own row, apart from the navigation.
    expect(body).toMatch(/<tr><td align="center"><tg-button-row><tg-button [^>]*data="tc:abcdef12:3:se:s2"[^>]*>Edit stop ›<\/tg-button><\/tg-button-row><\/td><\/tr><\/table>$/);
    // ONE row of two cells: the way back on the left, the pager right-aligned.
    expect(nav!.match(/<tr>/g)).toHaveLength(1);
    const cells = [...nav!.matchAll(/<td([^>]*)>(.*?)<\/td>/g)];
    expect(cells.map((c) => c[1])).toEqual(["", ' align="right"']);
    const labelsIn = (x: string) => [...x.matchAll(/<tg-button[^>]*>([^<]*)<\/tg-button>/g)].map((m) => m[1]);
    expect(labelsIn(cells[0]![2]!)).toEqual(["‹ Mon 5 Jan", "‹ Errand run"]);
    expect(labelsIn(cells[1]![2]!)).toEqual(["‹", "2 of 2"]);
    expect(cbs(cells[1]![2]!)).toEqual(["tc:abcdef12:3:ed:s1", "noop"]);
    expect(nav!.endsWith("</table>")).toBe(true);
  });
  it("the stop screen cuts a long trip name to 14 characters in its back step, so the nav row fits a phone", () => {
    const h = plain(stopScreen(card({ name: "Errands around the old city" }), 0).html);
    expect(h.split("<hr/>")[1]).toContain(">‹ Errands aroun…</tg-button>");
  });
  it("the stop screen's back step cuts the trip name by grapheme, never inside an emoji or a letter's marks", () => {
    const backStep = (name: string) => {
      const nav = plain(stopScreen(card({ name }), 0).html).split("<hr/>")[1]!;
      return [...nav.matchAll(/<tg-button[^>]*>([^<]*)<\/tg-button>/g)].map((m) => m[1]!)[1]!;
    };
    // A family emoji is one grapheme of five code points (👨 ZWJ 👩 ZWJ 👧), the 11th of 16.
    expect(backStep("Walk with 👨‍👩‍👧 kids")).toBe("‹ Walk with 👨‍👩‍👧 k…");
    // שָׁ is one grapheme of three code points (a letter and two marks), the 13th.
    expect(backStep("Walk to the שָׁלוֹם park")).toBe("‹ Walk to the שָׁ…");
  });
  it("a dismissed stop offers ↶ It was a stop, centred, and keeps the nav row", () => {
    const c = card({ parts: [part({ state: "dismissed" }), part({ id: "s2" })] });
    const [body, nav] = plain(stopScreen(c, 0).html).split("<hr/>");
    expect(body).toContain("Not counted: it was marked ✕.");
    expect(body).toMatch(/<td align="center"><tg-button-row><tg-button [^>]*>↶ It was a stop<\/tg-button>/);
    expect([...nav!.matchAll(/<tg-button[^>]*>([^<]*)<\/tg-button>/g)].map((m) => m[1])).toEqual(["‹ Mon 5 Jan", "‹ Errand run", "1 of 2", "›"]);
  });
  it("the trip step is the card and the stop step its screen, at the card's version", () => {
    const h = stopEditScreen(card(), 1).html;
    const t = h.slice(h.lastIndexOf("<table>"));
    expect(cbs(t)).toEqual(["day:2026-01-05", "tc:abcdef12:3:bk", "tc:abcdef12:3:ed:s2"]);
  });
  it("a stop's screens address it by its id, so a tap still lands after the trip moves on", () => {
    const c = card();
    const ops = (h: string) => cbs(h).filter((d) => d.startsWith("tc:"));
    for (const h of [stopScreen(c, 1).html, stopEditScreen(c, 1).html, timesScreen(c, 1, 0, 0).html, splitScreen(c, 1).html]) {
      const scoped = ops(h).filter((d) => d.split(":").length > 4);
      expect(scoped.length).toBeGreaterThan(0);
      // ‹ and › go to the stops either side; everything else is this stop's.
      for (const d of scoped) if (d.split(":")[3] !== "ed" || d.endsWith(":s2")) expect(d.split(":")[4]).toBe("s2");
    }
  });
  it("no screen keeps the old ↑ buttons", () => {
    for (const s of all(card())) expect(s.html).not.toContain("↑");
  });
});

describe("trip screens", () => {
  it("every callback is within 64 bytes and non-empty", () => {
    for (const s of all(card())) for (const d of cbs(s.html)) {
      expect(d.length).toBeGreaterThan(0);
      expect(Buffer.byteLength(d)).toBeLessThanOrEqual(64);
    }
  });
  it("every screen has both breadcrumbs", () => {
    for (const s of all(card())) {
      expect(s.html).toContain("tc:abcdef12:3:bk");
      expect(s.html).toContain('data="day:2026-01-05"');
    }
  });
  it("the day crumb is the calendar day /day draws the trip on (R30), not the 05:00 logical day", () => {
    const c = card({ left: "2026-01-05T02:00:00+02:00" });
    expect(stopScreen(c, 0).html).toContain('data="day:2026-01-05"');
  });
  it("stop screen carries the stop map first", () => {
    const s = stopScreen(card(), 0);
    expect(s.html.startsWith('<img src="tg://photo?id=map"/>')).toBe(true);
    expect(s.map).toEqual({ view: "stop", part: 0 });
    const n = stopScreen(card({ has_map: false }), 0);
    expect(n.map).toBeNull();
    expect(n.html).not.toContain("<img");
  });
  it("a stop nobody named is simply a stop, with its length (owner 2026-12-14)", () => {
    expect(stopScreen(card(), 1).html).toContain("<i>30 min stop</i>");
    expect(stopScreen(card(), 1).html).not.toMatch(/unnamed|<i>\?/);   // "What's this stop?" is a question and keeps its mark
  });
  it("Just a pause only on the stop screen, with its explanation", () => {
    expect(stopScreen(card(), 0).html).toContain("Just a pause");
    expect(stopScreen(card(), 0).html).toContain("tc:abcdef12:3:pz:s1");
    for (const s of [stopEditScreen(card(), 0), renameScreen(card()), timesScreen(card(), 0, 0, 0), splitScreen(card(), 0), tripMenu(card()), notRightScreen(card())])
      expect(s.html).not.toContain("Just a pause");
  });
  it("applies the R24 button rules", () => {
    const approved = card({ parts: [part({ state: "approved" }), part({ id: "s2" })] });
    expect(stopScreen(approved, 0).html).not.toContain(":ok:s1");
    expect(stopEditScreen(approved, 0).html).not.toContain("Join with previous");
    expect(stopEditScreen(approved, 1).html).toContain(":jn:s2");
    // "🏠 I was home from here" is gone (owner, 2026-12-09): the agent's end_trip_at stays.
    expect(stopScreen(approved, 0).html).not.toContain(":eh:");
    const open = card({ open: true, back: null, parts: [part(), part({ id: "s2", open: true })] });
    expect(stopScreen(open, 1).html).not.toContain(":eh:");
  });
  it("offers ✓ Right only on a named pending stop", () => {
    const c = card({ parts: [part(), part({ id: "s2", name: null, state: "asked" }), part({ id: "s3", state: "pause" }), part({ id: "s4", name: null, state: "pending" })] });
    expect(stopScreen(c, 0).html).toContain(":ok:s1");
    expect(stopScreen(c, 1).html).not.toContain(":ok:s2");
    expect(stopScreen(c, 2).html).not.toContain(":ok:s3");
    expect(stopScreen(c, 3).html).not.toContain(":ok:s4");
  });
  it("the day crumb is DST-safe around the spring change", () => {
    expect(stopScreen(card({ left: "2026-03-27T03:10:00+03:00" }), 0).html).toContain('data="day:2026-03-27"');
    expect(stopScreen(card({ left: "2026-03-26T23:50:00+02:00" }), 0).html).toContain('data="day:2026-03-26"');
  });
  it("times: no noop buttons, draft clamped, save only when valid", () => {
    expect(timesScreen(card(), 0, 0, 0).html).not.toContain("noop");
    expect(timesScreen(card(), 0, 0, 0).html).not.toContain(":ts:");
    expect(timesScreen(card(), 0, 178, 0).html).toContain(":tt:s1:180.0");
    expect(timesScreen(card(), 0, 500, 900).html).toContain(":ts:s1:180.180");
    expect(timesScreen(card(), 0, 0, -60).html).not.toContain(":ts:");
  });
  it("the stop screen's map letters match the part's places in order", () => {
    const h = stopScreen(card(), 0).html;
    const ops = cbs(h).map((d) => d.split(":")[3]).filter((o) => /^p[a-e]$/.test(o!));
    expect(ops).toEqual(["pa", "pb"]);
    expect(h).toContain(":a0:s1");
    expect(h).toContain(":ty:s1");
  });
  it("times draft accumulates and saves", () => {
    const h = timesScreen(card(), 0, 5, 0).html;
    expect(h).toContain("tc:abcdef12:3:tt:s1:10.0");
    expect(h).toContain("tc:abcdef12:3:tt:s1:-10.0");
    expect(h).toContain("tc:abcdef12:3:ts:s1:5.0");
    expect(h).not.toContain("💾");
  });
  it("no screen offers the whole trip's times (R25: the server has no op for them)", () => {
    for (const c of [card(), card({ open: true, back: null })]) {
      for (const s of [...all(c), timesScreen(c, "trip", 0, -15)]) {
        expect(cbs(s.html).filter((d) => /^tc:[^:]+:\d+:t[ts]:trip(:|$)/.test(d))).toEqual([]);
      }
    }
  });
  it("split offers quarter, half, three quarters rounded to 5 min", () => {
    const h = splitScreen(card(), 0).html;
    expect(h).toContain(":sa:s1:15");
    expect(h).toContain(":sa:s1:30");
    expect(h).toContain(":sa:s1:45");
  });
  it("Edit trip holds the structure: split, join, not a trip; Rename and the theme are elsewhere", () => {
    const h = tripMenu(card(), { hasNextTrip: true }).html;
    expect(h).toContain(":st:p1");
    expect(h).toContain(":jn:trip");
    expect(h).toContain(":no:trip");
    expect(h).not.toContain(":a0:trip");
    expect(h).not.toContain(":th:trip");
  });
  it("Rename offers the built name, the suggestions and ✎", () => {
    const c = card({ built: "Cafe", suggested: ["Morning out"] });
    expect(tripNameGuesses(c)).toEqual(["Cafe", "Morning out"]);
    const h = renameScreen(c).html;
    expect(h).toContain(":a0:trip");
    expect(h).toContain(":a1:trip");
    expect(h).toContain(":ty:trip:r");
  });
  it("not-right screen leads to screens and dismiss", () => {
    const h = notRightScreen(card()).html;
    expect(h).toContain(":no:trip");
    expect(h).toContain(":rn:trip");
    expect(h).toContain(":tm:trip");
  });
  it("no coordinates leak", () => {
    for (const s of all(card())) expect(s.html).not.toMatch(/\d+\.\d{3,}/);
  });

  it("offers Join with next trip only on a closed trip that has a next trip", () => {
    expect(tripMenu(card()).html).not.toContain(":jn:trip");
    expect(tripMenu(card(), { hasNextTrip: false }).html).not.toContain(":jn:trip");
    expect(tripMenu(card({ open: true, back: null }), { hasNextTrip: true }).html).not.toContain(":jn:trip");
    expect(tripMenu(card(), { hasNextTrip: true }).html).toContain(":jn:trip");
  });
  it("logical day ends at 05:00 and is DST-safe (used to find the next trip)", () => {
    expect(logicalDay("2026-03-27T05:10:00+03:00")).toBe("2026-03-27");
    expect(logicalDay("2026-03-27T04:50:00+03:00")).toBe("2026-03-26");
  });
  it("joins only with the immediately previous stop, never across a ✕'d one", () => {
    const leg = part({ id: "leg:s1-s2", kind: "leg", name: null });
    const c = card({ parts: [part(), leg, part({ id: "s2" })] });
    expect(prevStopIndex(c, 2)).toBe(0);
    expect(stopEditScreen(c, 2).html).toContain(":jn:s2");
    const d = card({ parts: [part(), part({ id: "s2", state: "dismissed" }), part({ id: "s3" })] });
    expect(prevStopIndex(d, 2)).toBe(-1);
    expect(stopEditScreen(d, 2).html).not.toContain(":jn:s3");
  });
  it("a leg gets no stop-only screen: no stop map, no stop buttons", () => {
    const c = card({ parts: [part(), part({ id: "leg:s1-s2", kind: "leg", name: null, state: "pending" })] });
    for (const s of [stopScreen(c, 1), stopEditScreen(c, 1), timesScreen(c, 1, 5, 0), splitScreen(c, 1)]) {
      expect(s.map).toBeNull();
      const ops = cbs(s.html).filter((d) => d.startsWith("tc:")).map((d) => d.split(":")[3]);
      expect(ops).toEqual(["bk"]);
    }
  });
});
