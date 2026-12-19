import type { DailyResponse, DailyBlock, DailyGap, TripCard, TripCardPart } from "@mazkir/shared-types";
import { describe, it, expect } from "vitest";
import { buildDayTreeRich } from "../../src/formatters/day-rich.js";
import { plain } from "../helpers/plain.js";

const base: DailyResponse = {
  date: "2026-08-29", tokens_today: 0, tokens_total: 0, blocks: [], gaps: [],
  coverage: { covered_minutes: 0, unaccounted_minutes: 0, elapsed_minutes: 1440, confirmed_minutes: 0, pending_minutes: 0, incomplete_minutes: undefined },
  incomplete: [], todos: [], notes: [],
} as never;

const day = (over: Partial<DailyResponse> = {}): DailyResponse => ({ ...base, ...over });
const html = (d: DailyResponse, trips: TripCard[] = []) => buildDayTreeRich(d, trips).html ?? "";

function block(over: Partial<DailyBlock> = {}): DailyBlock {
  return {
    id: "e1", start: "09:00", end: "10:00", title: "Standup", source: "calendar", type: "event",
    completed: false, activity: null, category: null, state: "pending", habit_progress: null, ...over,
  } as DailyBlock;
}
function part(over: Partial<TripCardPart> = {}): TripCardPart {
  return {
    id: "s1", kind: "stop", name: "Cafe", state: "pending",
    start: "2026-08-29T10:00:00+03:00", end: "2026-08-29T10:20:00+03:00",
    depth: 1, guesses: [], places: [], ...over,
  };
}
function trip(over: Partial<TripCard> = {}): TripCard {
  return {
    id: "abcdef1234567890", version: 4, name: "Errand run", state: "pending",
    left: "2026-08-29T09:30:00+03:00", back: "2026-08-29T11:00:00+03:00", open: false,
    km: 3.2, can_undo: false, has_map: false, parts: [part()], ...over,
  };
}
function gap(over: Partial<DailyGap> = {}): DailyGap {
  return { start: "13:00", end: "14:30", minutes: 90, proposal: null, ...over };
}

describe("buildDayTreeRich", () => {
  it("draws a trip as its tree, with the trip's own ✓ ✕ ✎", () => {
    const out = html(day(), [trip()]);
    expect(out).toContain("┌ ●");
    expect(out).toContain("└ ⌂");
    expect(out).toContain("Errand run");
    expect(out).toContain('data="td:abcdef12:4:ok:trip:2026-08-29"');
    expect(out).toContain('data="td:abcdef12:4:no:trip:2026-08-29"');
    expect(out).toContain('data="tc:abcdef12:4:ed:trip"');
  });

  it("does not draw a trip's blocks again", () => {
    const d = day({ blocks: [
      block({ id: "t0", title: "Errand run", trip: { id: "abcdef1234567890", part: "trip" } } as never),
      block({ id: "t1", title: "Cafe block", trip: { id: "abcdef1234567890", part: "s1" } } as never),
      block({ id: "e2", title: "Standup" }),
    ] });
    const out = html(d, [trip()]);
    expect(out).not.toContain("block:approve:2026-08-29:t0");
    expect(out).not.toContain("Cafe block");
    expect(out).toContain("block:approve:2026-08-29:e2");
  });

  it("draws a trip's block as a plain block when the trip list is empty", () => {
    const d = day({ blocks: [block({ id: "t1", title: "Cafe block", trip: { id: "abcdef1234567890", part: "s1" } } as never)] });
    const out = html(d, []);
    expect(out).toContain("Cafe block");
    expect(out).not.toContain("┌");
  });

  it("puts a trip among blocks in time order", () => {
    const d = day({ blocks: [block({ start: "08:00", end: "08:30", title: "Early" }), block({ id: "e3", start: "12:00", end: "12:30", title: "Late" })] });
    const out = html(d, [trip()]);
    expect(out.indexOf("Early")).toBeLessThan(out.indexOf("┌"));
    expect(out.indexOf("┌")).toBeLessThan(out.indexOf("Late"));
  });

  it("uses the same row style for blocks: glyph, time, name, icon buttons", () => {
    const out = html(day({ blocks: [block()] }));
    // Its start, its name and its length; no end (owner, 2026-12-08).
    expect(out).toMatch(/<td>● <tg-time[^>]*>[^<]*<\/tg-time>&nbsp;&nbsp;[^<]*Standup[^<]*<sub>\d/);
    expect(out).toContain("Standup");
    expect(out).toContain('data="block:approve:2026-08-29:e1" style="success">✓');
    expect(out).toContain('data="block:dismiss:2026-08-29:e1" style="danger">✕');
    expect(out).toContain('data="block:edit:2026-08-29:e1">›');
  });

  it("aligns block rows with trip rows when a trip widens the table", () => {
    const out = html(day({ blocks: [block()] }), [trip()]);
    expect(out).toMatch(/<td colspan="2">● <tg-time/);
  });

  it("draws the sleep proposal in <mark><i>", () => {
    const out = html(day({ gaps: [gap({ start: "00:00", end: "06:30", minutes: 390, proposal: { name: "Sleep", days_seen: 0 } as never })] }));
    expect(plain(out)).toContain("<mark><i>Sleep</i></mark>");
    expect(out).toContain("a guess");
    expect(out).toContain("prop:approve:2026-08-29:0:390");
  });

  it("draws an unfilled gap with a + button", () => {
    const out = html(day({ gaps: [gap()] }));
    expect(out).toContain("░");
    expect(out).toContain("gap:fill:2026-08-29:780:870");
  });

  it("has the week bar « ‹ today › » around the selected date", () => {
    const out = html(day({ date: "2026-03-02" }));
    const nav = out.slice(out.lastIndexOf('<tg-button-row align="center">'));
    const data = [...nav.matchAll(/data="day:([^"]+)"[^>]*>([^<]+)</g)].map((m) => [m[2], m[1]]);
    expect(data).toEqual([["«", "2026-02-23"], ["‹", "2026-03-01"], ["today", "today"], ["›", "2026-03-03"], ["»", "2026-03-09"]]);
  });

  it("does the week arithmetic across month and year boundaries", () => {
    const nav = (date: string) => {
      const out = html(day({ date }));
      const tail = out.slice(out.lastIndexOf('<tg-button-row align="center">'));
      return [...tail.matchAll(/data="day:([^"]+)"/g)].map((m) => m[1]);
    };
    expect(nav("2026-12-30")).toEqual(["2026-12-23", "2026-12-29", "today", "2026-12-31", "2027-01-06"]);
    expect(nav("2027-01-02")).toEqual(["2026-12-26", "2027-01-01", "today", "2027-01-03", "2027-01-09"]);
    expect(nav("2028-02-28")).toEqual(["2028-02-21", "2028-02-27", "today", "2028-02-29", "2028-03-06"]);
  });

  it("keeps the shared tail: approve-all, todos, notes, refresh", () => {
    const out = html(day({ blocks: [block()], todos: [{ text: "Buy milk", done: false, scheduled_at: null } as never], notes: [{ text: "hello" } as never] }));
    expect(out).toContain("approve all 1");
    expect(out).toContain("Buy milk");
    expect(out).toContain("hello");
    expect(out).toContain("day:refresh:2026-08-29");
  });

  it("splits at the now divider only on today", () => {
    const d = day({ blocks: [block({ start: "08:00", end: "09:00" }), block({ id: "e2", start: "15:00", end: "16:00", title: "Later" })],
      coverage: { ...base.coverage, elapsed_minutes: 720 } });
    expect(html(d)).toContain(" now ");
  });

  describe("trip placement (R30)", () => {
    it("does not draw a trip that left after midnight on the next day", () => {
      const t = trip({ left: "2026-08-30T01:30:00+03:00", back: "2026-08-30T02:30:00+03:00" });
      expect(html(day(), [t])).not.toContain("┌");
      const next = html(day({ date: "2026-08-30" }), [t]);
      expect(next).toContain("┌");
    });
    it("places a trip at its left time, among blocks", () => {
      const t = trip({ left: "2026-08-30T01:30:00+03:00", back: "2026-08-30T02:30:00+03:00" });
      const d = day({ date: "2026-08-30", blocks: [block({ start: "01:00", end: "01:10", title: "Before" }), block({ id: "e9", start: "03:00", end: "03:10", title: "After" })] });
      const out = html(d, [t]);
      expect(out.indexOf("Before")).toBeLessThan(out.indexOf("┌"));
      expect(out.indexOf("┌")).toBeLessThan(out.indexOf("After"));
    });
    it("draws a trip that crossed midnight, named by D's blocks, at 00:00", () => {
      const t = trip({ left: "2026-08-28T23:30:00+03:00", back: "2026-08-29T00:40:00+03:00" });
      const d = day({ blocks: [block({ start: "00:10", end: "00:20", title: "Later" }), block({ id: "t9", title: "Trip block", start: "00:00", end: "00:40", trip: { id: "abcdef1234567890", part: "trip" } } as never)] });
      const out = html(d, [t]);
      expect(out).toContain("┌");
      expect(out).not.toContain("Trip block");
      expect(out.indexOf("┌")).toBeLessThan(out.indexOf("Later"));
    });
    it("does not draw the same trip twice when both lists carry it", () => {
      expect(html(day(), [trip(), trip()]).match(/┌/g)).toHaveLength(1);
    });
  });
});
