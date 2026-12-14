// /day in plain words (owner, 2026-12-14): a Hebrew title keeps the row
// left-to-right, and no "?" stands in for something missing: a gap's guess is
// highlighted, not asked, and a block with a missing time says so with ⏱.
import type { DailyResponse, DailyBlock, DailyGap } from "@mazkir/shared-types";
import { describe, it, expect } from "vitest";
import { buildDayRich, buildDayTreeRich } from "../../src/formatters/day-rich.js";

const LRM = "‎";
const FSI = "⁨";
const PDI = "⁩";
const HE = "סיור חנוכיות";

const base: DailyResponse = {
  date: "2026-08-29", tokens_today: 0, tokens_total: 0, blocks: [], gaps: [],
  coverage: { covered_minutes: 0, unaccounted_minutes: 0, elapsed_minutes: 1440, confirmed_minutes: 0, pending_minutes: 0 },
  incomplete: [], todos: [], notes: [],
} as never;
const day = (over: Partial<DailyResponse> = {}): DailyResponse => ({ ...base, ...over });
const block = (over: Partial<DailyBlock> = {}): DailyBlock => ({
  id: "e1", start: "09:00", end: "10:00", title: HE, source: "manual", type: "event",
  completed: false, activity: null, category: null, state: "approved", habit_progress: null, ...over,
} as DailyBlock);
const gap = (over: Partial<DailyGap> = {}): DailyGap =>
  ({ start: "00:00", end: "06:30", minutes: 390, proposal: { name: "Sleep", days_seen: 4 }, ...over });

const both = (d: DailyResponse) => [buildDayRich(d).html ?? "", buildDayTreeRich(d, []).html ?? ""];

describe("/day in plain words", () => {
  it("isolates a block's title in both /day layouts", () => {
    for (const h of both(day({ blocks: [block()] }))) expect(h).toContain(`${LRM}${FSI}${HE}${PDI}`);
  });

  it("draws a gap's guess without a question mark", () => {
    for (const h of both(day({ gaps: [gap()] }))) {
      expect(h).toContain("Sleep");
      expect(h).not.toContain("Sleep?");
    }
  });

  it("marks a block with a missing time with ⏱, never ⁇", () => {
    const h = buildDayRich(day({
      incomplete: [{ id: "e2", title: "Reading", start: "21:00", end: null, missing: ["end_time"] }] as never,
    })).html ?? "";
    expect(h).toContain("⏱");
    expect(h).not.toContain("⁇");
  });
});
