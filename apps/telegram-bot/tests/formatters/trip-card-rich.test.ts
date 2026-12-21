import { describe, it, expect } from "vitest";
import type { TripCard } from "@mazkir/shared-types";
import { tripCardRich } from "../../src/formatters/trip-card-rich.js";
import { plain } from "../helpers/plain.js";

function card(over: Partial<TripCard> = {}): TripCard {
  return {
    id: "abcdef1234567890", version: 3, name: "Errand run", state: "pending",
    left: "2026-01-05T09:30:00+02:00", back: "2026-01-05T11:00:00+02:00",
    open: false, km: 3.2, can_undo: false, has_map: true,
    parts: [{ id: "s1", kind: "stop", name: "Cafe", state: "pending",
      start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T10:20:00+02:00",
      depth: 1, guesses: [], places: [], open: false }],
    ...over,
  };
}

describe("tripCardRich", () => {
  it("starts with the map tag only when hasMap", () => {
    expect(tripCardRich(card(), { hasMap: true }).startsWith('<img src="tg://photo?id=map"/>')).toBe(true);
    expect(tripCardRich(card(), { hasMap: false })).not.toContain("<img");
  });
  it("heading uses wD and home uses r", () => {
    const h = tripCardRich(card(), { hasMap: false });
    expect(h).toContain('format="wD"');
    expect(h).toContain('format="r"');
    expect(h).toContain("3.2 km");
  });
  it("has the bottom menu right-aligned", () => {
    const h = tripCardRich(card(), { hasMap: false });
    expect(h).toMatch(/<td align="right"><tg-button-row>[^]*All right[^]*Not right[^]*<\/tg-button-row><\/td><\/tr><\/table><table><tr><td align="right"><tg-button-row>[^]*Rename ›[^]*Edit ›/);
    expect(h).toContain('style="success">✓ All right');
    expect(h).toContain('style="danger">✕ Not right');
    expect(h).not.toContain("primary");
    expect(h).not.toContain("💾");
  });
  it("shows undo only when can_undo", () => {
    expect(tripCardRich(card(), { hasMap: false })).not.toContain("↶");
    expect(tripCardRich(card({ can_undo: true }), { hasMap: false })).toContain("tc:abcdef12:3:un:trip");
  });
  it("offers no settle menu for a dismissed trip, but keeps edit", () => {
    const h = tripCardRich(card({ state: "dismissed" }), { hasMap: false });
    expect(h).not.toContain("All right");
    expect(h).not.toContain("Not right");
    expect(h).toContain("Edit ›");
  });
  it("renders the note and escapes the name", () => {
    const h = tripCardRich(card({ name: "A<B" }), { hasMap: false, note: "Saved & done" });
    expect(h).toContain("A&lt;B");
    expect(h).toContain("<i>Saved &amp; done</i>");
  });
  it("omits home when the trip is open", () => {
    const h = tripCardRich(card({ open: true, back: null }), { hasMap: false });
    expect(h).not.toContain('format="r"');
    expect(h).toContain("still out");
  });
  it("ends with its breadcrumbs, day / trip, and has no ↑ button", () => {
    const tables = (c: TripCard) => plain(tripCardRich(c, { hasMap: false })).split("</table>")
      .filter((t) => t.includes("<table"))
      .map((t) => [...t.matchAll(/<tg-button[^>]*>([^<]*)<\/tg-button>/g)].map((m) => m[1]));
    // ⟲ and ◐ sit right under the map (owner, 2026-12-15); the crumbs are last (owner, 2026-12-21).
    expect(tables(card())[0]).toEqual(["⟲", "◐"]);
    expect(tables(card()).at(-1)).toEqual(["‹ Mon 5 Jan"]);
    expect(tables(card({ has_map: false })).at(-1)).toEqual(["‹ Mon 5 Jan"]);
    const h = plain(tripCardRich(card(), { hasMap: false }));
    expect(h.split("</table>")[1]).toContain("<b>Errand run</b>");
    expect(h).not.toContain("↑");
  });

  it("ends with a crumb back to the /day the trip is drawn on, in the same message", () => {
    const h = plain(tripCardRich(card({ left: "2026-01-05T02:00:00+02:00" }), { hasMap: true }));
    expect(h).toContain('data="day:2026-01-05"');
    expect(h.indexOf('data="day:')).toBeGreaterThan(h.indexOf("<b>Errand run</b>"));
  });
});
