// An unknown stop is called simply a "stop": "5 min stop near Corner Café" (owner,
// 2026-12-14: no "?" and no "unnamed" anywhere in the UI).
import { describe, it, expect } from "vitest";
import type { TripCardPart } from "@mazkir/shared-types";
import { stopLabelHtml, stopTitle } from "../../src/formatters/stop-label.js";

const LRM = "‎";
const FSI = "⁨";
const PDI = "⁩";

function part(over: Partial<TripCardPart>): TripCardPart {
  return {
    id: "s1", kind: "stop", name: null, state: "asked",
    start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T10:05:00+02:00",
    depth: 1, guesses: [], places: [], open: false, ...over,
  };
}

const places = [
  { letter: "b", label: "Bank", distance_m: 40 },
  { letter: "a", label: "Corner Café", distance_m: 10 },
];

describe("the name of a stop", () => {
  it("an unknown stop is its length, the word stop, and the nearest place", () => {
    expect(stopTitle(part({ places }))).toBe("5 min stop near Corner Café");
    expect(stopLabelHtml(part({ places }))).toBe(`<i>5 min stop</i> near ${LRM}${FSI}Corner Café${PDI}`);
  });

  it("with no place nearby it is only its length and the word stop", () => {
    expect(stopTitle(part({}))).toBe("5 min stop");
    expect(stopLabelHtml(part({}))).toBe("<i>5 min stop</i>");
  });

  it("an hour or more reads in hours", () => {
    expect(stopTitle(part({ end: "2026-01-05T11:00:00+02:00" }))).toBe("1 h stop");
    expect(stopTitle(part({ end: "2026-01-05T11:25:00+02:00" }))).toBe("1 h 25 min stop");
  });

  it("a stop still going on has no length yet", () => {
    expect(stopTitle(part({ open: true, places }))).toBe("stop near Corner Café");
  });

  it("a named stop is its name", () => {
    expect(stopTitle(part({ name: "Sauna", places }))).toBe("Sauna");
    expect(stopLabelHtml(part({ name: "Sauna" }))).toBe(`${LRM}${FSI}Sauna${PDI}`);
  });

  it("never draws a question mark or the word unnamed", () => {
    for (const p of [part({}), part({ places }), part({ open: true })]) {
      expect(stopTitle(p)).not.toMatch(/\?|unnamed/);
      expect(stopLabelHtml(p)).not.toMatch(/\?|unnamed/);
    }
  });
});
