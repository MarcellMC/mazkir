import { describe, it, expect } from "vitest";
import { breadcrumbs as drawCrumbs, breadcrumbCell, breadcrumbRow, longDay } from "../../src/formatters/breadcrumbs.js";
import { plain } from "../helpers/plain.js";

const breadcrumbs = (...a: Parameters<typeof drawCrumbs>) => plain(drawCrumbs(...a));

const buttons = (h: string) =>
  [...h.matchAll(/<tg-button type="callback_data" data="([^"]*)"([^>]*)>([^<]*)<\/tg-button>/g)]
    .map((m) => ({ data: m[1], attrs: m[2], label: m[3] }));

describe("breadcrumbs (look b, owner 2026-12-10)", () => {
  it("breadcrumbs render back steps only", () => {
    // Each step but the last is a pill starting with ‹ (it goes back), all in
    // one left-aligned row in one cell; the last, the screen you are on, is
    // not drawn, since the screen's title says where you are (owner, 2026-12-21).
    const h = breadcrumbs([
      { label: "Sun 6 Dec", data: "day:2026-12-06" },
      { label: "Bike ride", data: "tc:x" },
      { label: "Sauna" },
    ]);
    expect(buttons(h)).toEqual([
      { data: "day:2026-12-06", attrs: "", label: "‹ Sun 6 Dec" },
      { data: "tc:x", attrs: "", label: "‹ Bike ride" },
    ]);
    expect(h.match(/<tg-button-row>/g)).toHaveLength(1);
    expect(h).toBe(`<table><tr><td><tg-button-row>${h.match(/<tg-button .*<\/tg-button>/)![0]}</tg-button-row></td></tr></table>`);
    expect(h).not.toContain("Sauna");
  });

  it("breadcrumbRow is the same row without its table, and breadcrumbCell the cell alone, for a row shared with other cells", () => {
    const path = [{ label: "Sun 6 Dec", data: "day:2026-12-06" }, { label: "Sauna" }];
    const cell = breadcrumbCell(path);
    // The LRM leads the label, ahead of the ‹, so a Hebrew label cannot flip it.
    expect(cell).toMatch(/^<td><tg-button-row><tg-button [^>]*data="day:2026-12-06"[^>]*>\u200e‹ /);
    expect(plain(cell)).toBe('<td><tg-button-row><tg-button type="callback_data" data="day:2026-12-06">‹ Sun 6 Dec</tg-button></tg-button-row></td>');
    expect(breadcrumbRow(path)).toBe(`<tr>${cell}</tr>`);
    expect(drawCrumbs(path)).toBe(`<table><tr>${cell}</tr></table>`);
    expect(breadcrumbRow([{ label: "Sauna" }])).toBe("");
    expect(breadcrumbCell([{ label: "Sauna" }])).toBe("");
  });

  it("a step without data is not a way back, so it is left out", () => {
    expect(buttons(breadcrumbs([{ label: "A" }, { label: "B", data: "x:b" }, { label: "C" }])).map((b) => b.label)).toEqual(["‹ B"]);
  });

  it("one step has no way back, so nothing is drawn", () => {
    expect(breadcrumbs([{ label: "Sun 6 Dec" }])).toBe("");
  });

  it("escapes a label and cuts one over 18 characters to 17 plus …", () => {
    const h = breadcrumbs([{ label: "<Dog & cat> walk around the long park", data: "tc:y" }, { label: "A & B" }]);
    expect(buttons(h)[0]!.label).toBe("‹ &lt;Dog &amp; cat&gt; walk…");
    expect(h).not.toContain("<Dog");
  });

  it("names a day as Sun 6 Dec", () => {
    expect(longDay("2026-12-06")).toBe("Sun 6 Dec");
    expect(longDay("2026-01-05")).toBe("Mon 5 Jan");
    expect(longDay("2026-09-10")).toBe("Thu 10 Sep");
  });
});
