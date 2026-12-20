import { describe, it, expect } from "vitest";
import { gapQuestion, parseGapQuestion } from "../../src/bot-utils/gap-question.js";

describe("gap question", () => {
  it("reads back the interval it asked about, as full timestamps", () => {
    const text = gapQuestion("2026-12-18", "04:35", "14:06");
    expect(text).toBe("04:35–14:06 on 2026-12-18 is unaccounted — what was it?");
    expect(parseGapQuestion(text)).toEqual({
      start: "2026-12-18T04:35:00",
      end: "2026-12-18T14:06:00",
    });
  });

  it("reads the longer wording, with its hint, the same way", () => {
    const text = `${gapQuestion("2026-12-18", "04:35", "14:06")} ` +
      "Just the activity is enough, or say different times to change them.";
    expect(parseGapQuestion(text)?.start).toBe("2026-12-18T04:35:00");
  });

  it("puts a gap running to midnight at 00:00 the next day", () => {
    expect(parseGapQuestion(gapQuestion("2026-12-31", "22:10", "24:00"))).toEqual({
      start: "2026-12-31T22:10:00",
      end: "2027-01-01T00:00:00",
    });
  });

  it("is null for anything else", () => {
    expect(parseGapQuestion("Logged Sleep 04:35 → 14:06")).toBeNull();
  });
});
