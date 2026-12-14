import { describe, it, expect } from "vitest";
import { breadcrumbs as drawCrumbs, longDay } from "../../src/formatters/breadcrumbs.js";
import { plain } from "../helpers/plain.js";

const breadcrumbs = (...a: Parameters<typeof drawCrumbs>) => plain(drawCrumbs(...a));

const buttons = (h: string) =>
  [...h.matchAll(/<tg-button type="callback_data" data="([^"]*)"([^>]*)>([^<]*)<\/tg-button>/g)]
    .map((m) => ({ data: m[1], attrs: m[2], label: m[3] }));

describe("breadcrumbs (look b, owner 2026-12-10)", () => {
  it("draws each step but the last as a pill ending in ›, in one row in one cell, then the last in bold", () => {
    const h = breadcrumbs([
      { label: "Sun 6 Dec", data: "day:2026-12-06" },
      { label: "Bike ride", data: "tc:x" },
      { label: "Sauna" },
    ]);
    expect(buttons(h)).toEqual([
      { data: "day:2026-12-06", attrs: "", label: "Sun 6 Dec ›" },
      { data: "tc:x", attrs: "", label: "Bike ride ›" },
    ]);
    expect(h.match(/<tg-button-row>/g)).toHaveLength(1);
    expect(h).toMatch(/<td><tg-button-row>.*<\/tg-button-row><\/td><td><b>Sauna<\/b><\/td>/);
  });

  it("one step is only the bold label, with no button row", () => {
    const h = breadcrumbs([{ label: "Sun 6 Dec" }]);
    expect(h).not.toContain("tg-button");
    expect(h).toContain("<b>Sun 6 Dec</b>");
  });

  it("escapes a label and cuts one over 18 characters to 17 plus …", () => {
    const h = breadcrumbs([{ label: "<Dog & cat> walk around the long park", data: "tc:y" }, { label: "A & B" }]);
    expect(buttons(h)[0]!.label).toBe("&lt;Dog &amp; cat&gt; walk… ›");
    expect(h).toContain("<b>A &amp; B</b>");
    expect(h).not.toContain("<Dog");
  });

  it("names a day as Sun 6 Dec", () => {
    expect(longDay("2026-12-06")).toBe("Sun 6 Dec");
    expect(longDay("2026-01-05")).toBe("Mon 5 Jan");
    expect(longDay("2026-09-10")).toBe("Thu 10 Sep");
  });
});
