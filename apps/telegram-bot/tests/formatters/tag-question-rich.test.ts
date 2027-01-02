import { describe, it, expect } from "vitest";
import {
  buildTagQuestionRich,
  buildTagSettledRich,
  tagQuestionData,
} from "../../src/formatters/tag-question-rich.js";

/** The words as a reader sees them: tags dropped, the bidi marks around user text removed. */
function words(html: string): string {
  return html
    .replace(/<tg-button[^>]*>([^<]*)<\/tg-button>/g, " [$1] ")
    .replace(/<[^>]+>/g, " ")
    .replace(/[‎⁨⁩]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function data(html: string): string[] {
  return [...html.matchAll(/data="([^"]*)"/g)].map((m) => m[1]!);
}

const q = { id: "0a1b2c3d", refs: [] };

describe("tag question line", () => {
  it("line copy per kind", () => {
    const fresh = buildTagQuestionRich({ ...q, kind: "new", tag: "piano", closest: null }).html!;
    expect(words(fresh)).toBe("#piano is new [✓ Add] [✕]");
    expect(data(fresh)).toEqual(["tq:0a1b2c3d:a", "tq:0a1b2c3d:x"]);

    const near = buildTagQuestionRich({ ...q, kind: "new", tag: "pianoo", closest: "piano" }).html!;
    expect(words(near)).toBe("did you mean #piano? [#piano] [✓ Add #pianoo] [✕]");
    expect(data(near)).toEqual(["tq:0a1b2c3d:s", "tq:0a1b2c3d:a", "tq:0a1b2c3d:x"]);

    const proposed = buildTagQuestionRich({ ...q, kind: "propose", tag: "cooking", closest: "food" }).html!;
    expect(words(proposed)).toBe("tag this #cooking? It's not on your list [✓] [✕]");
    expect(data(proposed)).toEqual(["tq:0a1b2c3d:a", "tq:0a1b2c3d:x"]);
  });

  it("buttons sit in a table cell, so they draw as pills", () => {
    const html = buildTagQuestionRich({ ...q, kind: "new", tag: "piano", closest: null }).html!;
    expect(html).toMatch(/<td><tg-button-row>.*<\/tg-button-row><\/td>/);
  });

  it("a tag the owner wrote is escaped and kept left-to-right", () => {
    const html = buildTagQuestionRich({ ...q, kind: "new", tag: "<b>&", closest: null }).html!;
    expect(html).toContain("&lt;b&gt;&amp;");
    expect(html).not.toContain("<b>&");
    expect(html).toContain("⁨");
  });

  it("callback data fits 64 bytes for a long Hebrew tag", () => {
    const tag = "מוזיקה/פסנתר/תרגול-יומי-ארוך-מאוד-מאוד-מאוד";
    const html = buildTagQuestionRich({ ...q, kind: "new", tag, closest: "מוזיקה/פסנתר" }).html!;
    const all = data(html);
    expect(all).toHaveLength(3);
    for (const d of all) expect(Buffer.byteLength(d, "utf8")).toBeLessThanOrEqual(64);
    expect(tagQuestionData("0a1b2c3d", "remove")).toBe("tq:0a1b2c3d:x");
  });

  it("a question id the server could not have made draws no buttons", () => {
    const html = buildTagQuestionRich({ ...q, id: 'x" onclick', kind: "new", tag: "piano", closest: null }).html!;
    expect(html).not.toContain("tg-button");
    expect(words(html)).toBe("#piano is new");
  });

  it("the settled line says what was done", () => {
    const asked = { id: "0a1b2c3d", kind: "new" as const, tag: "pianoo", closest: "piano" };
    expect(words(buildTagSettledRich(asked, "add").html!)).toBe("✓ #pianoo added");
    expect(words(buildTagSettledRich(asked, "swap").html!)).toBe("#piano");
    expect(words(buildTagSettledRich(asked, "remove").html!)).toBe("✕");
    expect(buildTagSettledRich(asked, "add").html!).not.toContain("tg-button");
  });
});
