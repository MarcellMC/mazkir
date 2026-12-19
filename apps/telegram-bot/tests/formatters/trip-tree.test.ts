import { describe, it, expect } from "vitest";
import type { TripCard, TripCardPart } from "@mazkir/shared-types";
import { treeRows, cb } from "../../src/formatters/trip-tree.js";

function part(over: Partial<TripCardPart>): TripCardPart {
  return {
    id: "s1", kind: "stop", name: "Cafe", state: "approved",
    start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T10:20:00+02:00",
    depth: 1, guesses: [], places: [], ...over,
  };
}

function card(over: Partial<TripCard> = {}): TripCard {
  return {
    id: "abcdef1234567890", version: 7, name: "Errand run", state: "pending",
    left: "2026-01-05T09:30:00+02:00", back: "2026-01-05T11:00:00+02:00",
    open: false, km: 3.2, can_undo: false, has_map: false,
    parts: [
      part({ id: "s1", state: "pending" }),
      part({ id: "s2", name: null, state: "asked" }),
      part({ id: "s3", state: "approved" }),
      part({ id: "s4", state: "dismissed", name: "Gone" }),
    ],
    ...over,
  };
}

describe("cb", () => {
  it("builds tc:<id8>:<version>:<op>[:<part>[:<arg>]]", () => {
    expect(cb(card(), "ok", "p0")).toBe("tc:abcdef12:7:ok:p0");
    expect(cb(card(), "tt", "p1", "-15.10")).toBe("tc:abcdef12:7:tt:p1:-15.10");
    expect(cb(card(), "all")).toBe("tc:abcdef12:7:all");
  });
  it("refuses anything outside the grammar or over 64 bytes", () => {
    expect(cb(card(), "OK", "p0")).toBe("");
    expect(cb(card(), "ok", "leg:s1-s2")).toBe("");
    expect(cb(card(), "ok", "p0", "a b")).toBe("");
    expect(cb(card({ version: -1 }), "ok", "p0")).toBe("");
    expect(cb(card({ id: "x".repeat(90) }), "ok", "p0")).toBe("tc:xxxxxxxx:7:ok:p0");
  });
});

describe("treeRows", () => {
  const rows = treeRows(card(), { withButtons: true });

  it("opens with the trip glyph, name and time", () => {
    expect(rows[0]).toContain("┌ ●");
    expect(rows[0]).toContain("Errand run");
    expect(rows[0]).toContain('format="t"');
    expect(rows[0]).toMatch(/<b><tg-time[^>]*>[^<]*<\/tg-time><\/b>/);
    expect(rows.slice(1, -1).join("")).not.toContain("<b>");
  });
  it("draws a dismissed trip struck out, with only an edit button", () => {
    const r = treeRows(card({ state: "dismissed" }), { withButtons: true, tripButtons: true });
    expect(r).toHaveLength(2);
    expect(r[0]).toContain("┌ ✕ <s>");
    expect(r[0]).toContain(">〉<");
    expect(r[0]).not.toContain("✓");
    expect(r[1]).toContain("<i>not a trip</i>");
  });
  it("draws an open part as ending now, and a nameless leg with times only", () => {
    const r = treeRows(card({ open: true, back: null, parts: [
      part({ open: true }), part({ id: "leg:s1-s2", kind: "leg", name: null }),
    ] }), { withButtons: false });
    expect(r[1]).toContain("<sub>now</sub>");
    expect(r[1]).not.toContain("–");
    expect(r[2]).toContain("↝");
    expect(r[2]).not.toContain("Walk");
    expect(r[2]).not.toContain("unnamed");
  });
  it("gives every rail its own narrow cell, and the text cell spans the rest (R28)", () => {
    expect(rows[1]).toMatch(/^<tr><td>│<\/td><td>● /);
    expect(rows[0]).toMatch(/^<tr><td colspan="2">┌ /);
    const deep = treeRows(card({ parts: [part({ depth: 2 })] }), { withButtons: false });
    expect(deep[0]).toMatch(/^<tr><td colspan="3">┌ /);
    expect(deep[1]).toMatch(/^<tr><td>│<\/td><td><\/td><td>✓ /);
    expect(deep[1].match(/│/g)).toHaveLength(1);
    expect(deep[2]).toMatch(/^<tr><td colspan="3">└ /);
    expect(deep.join("")).not.toContain("│&nbsp;");
  });
  it("a shared table depth widens every row of a shallower trip", () => {
    const r = treeRows(card(), { withButtons: false, depth: 2 });
    expect(r[0]).toMatch(/^<tr><td colspan="3">┌ /);
    expect(r[1]).toMatch(/^<tr><td>│<\/td><td colspan="2">● /);
  });
  it("in /day: ✓/✕/↶ and a part's › are td: with the viewed date; the trip's 〉 is tc:", () => {
    const r = treeRows(card({ parts: [
      part({ state: "pending" }), part({ id: "s2", state: "dismissed" }), part({ id: "s3", name: null, state: "asked" }),
    ] }), { withButtons: true, tripButtons: true, day: "2026-01-05" });
    expect(r[0]).toContain('data="td:abcdef12:7:ok:trip:2026-01-05" style="success"');
    expect(r[0]).toContain('data="td:abcdef12:7:no:trip:2026-01-05"');
    expect(r[0]).toContain('data="tc:abcdef12:7:ed:trip"');
    expect(r[1]).toContain("td:abcdef12:7:ok:p0:2026-01-05");
    expect(r[1]).toContain("td:abcdef12:7:ed:p0:2026-01-05");
    expect(r[2]).toContain("td:abcdef12:7:rs:p1:2026-01-05");
    expect(r[3]).toContain("td:abcdef12:7:rm:p2:2026-01-05");
    expect(r[3]).toContain("td:abcdef12:7:ed:p2:2026-01-05");
    for (const m of r.join("").matchAll(/data="(td:[^"]+)"/g)) expect(Buffer.byteLength(m[1]!)).toBeLessThanOrEqual(64);
  });
  const tripBtns = (c: TripCard) =>
    [...treeRows(c, { withButtons: true, tripButtons: true, day: "2026-01-05" })[0]!.matchAll(/data="t[cd]:[^:]+:\d+:([a-z]+):trip/g)].map((m) => m[1]);
  it("in /day the trip row follows its state (§6.3)", () => {
    expect(tripBtns(card({ state: "pending" }))).toEqual(["ok", "no", "ed"]);
    expect(tripBtns(card({ state: "asked" }))).toEqual(["no", "ed"]);
    expect(tripBtns(card({ state: "approved" }))).toEqual(["ed"]);
    expect(tripBtns(card({ state: "dismissed" }))).toEqual(["rs"]);
    expect(tripBtns(card({ state: "pending", open: true, back: null }))).toEqual(["ed"]);
  });
  it("closes with home or still out", () => {
    // ⌂ alone: "home" written out repeated several times a day (owner, 2026-12-15).
    expect(rows[rows.length - 1]).toMatch(/└ ⌂ <b><tg-time[^>]*>[^<]*<\/tg-time><\/b><\/td>/);
    expect(rows[rows.length - 1]).not.toContain("home");
    const open = treeRows(card({ open: true, back: null }), { withButtons: true });
    expect(open[open.length - 1]).toContain("└ <i>still out</i>");
  });
  it("calls a stop nobody named simply a stop, with its length (owner 2026-12-14)", () => {
    expect(rows[2]).toContain("○");
    expect(rows[2]).toContain("<i>20 min stop</i>");
    expect(rows[2]).not.toContain("unnamed");
  });
  it("gives each state its buttons, never primary", () => {
    expect(rows[1]).toContain('data="tc:abcdef12:7:ok:p0" style="success">✓');
    expect(rows[1]).toContain('style="danger">✕');
    expect(rows[1]).toContain(">›<");
    expect(rows[1]).not.toContain("✎");
    expect(rows[2]).toContain("tc:abcdef12:7:rm:p1");
    expect(rows[2]).not.toContain("✓");
    expect(rows[2]).toContain("tc:abcdef12:7:ed:p1");
    expect(rows[3]).toContain("tc:abcdef12:7:ed:p2");
    expect(rows[3]).not.toContain("✕");
    expect(rows[4]).toContain("<s>");
    expect(rows[4]).toContain("tc:abcdef12:7:rs:p3");
    expect(rows[4]).toContain("↶");
    expect(rows.join("")).not.toContain("primary");
  });
  it("shows the pending ✕ as no", () => {
    expect(rows[1]).toContain("tc:abcdef12:7:no:p0");
  });
  it("draws no buttons when withButtons is false", () => {
    expect(treeRows(card(), { withButtons: false }).join("")).not.toContain("tg-button");
  });
  it("escapes names", () => {
    const r = treeRows(card({ name: "<b>x</b>", parts: [part({ name: "A & B" })] }), { withButtons: false });
    expect(r[0]).toContain("&lt;b&gt;x&lt;/b&gt;");
    expect(r[1]).toContain("A &amp; B");
  });
  it("drops a button whose data is too long", () => {
    const r = treeRows(card({ version: -1 }), { withButtons: true });
    expect(r.join("")).not.toContain("tg-button ");
  });

  it("a leg row carries no stop-only buttons (no ✎ name/stop screen, no remove)", () => {
    const c = card({ parts: [
      part({ id: "leg:a-b", kind: "leg", name: null, state: "pending" }),
      part({ id: "leg:b-c", kind: "leg", name: null, state: "asked" }),
      part({ id: "leg:c-d", kind: "leg", name: "Walk", state: "approved" }),
      part({ id: "leg:d-e", kind: "leg", name: null, state: "dismissed" }),
    ] });
    const html = treeRows(c, { withButtons: true }).join("");
    const ops = [...html.matchAll(/data="tc:[^:]+:\d+:([a-z0-9]+):(p\d+)/g)].map((m) => `${m[1]}:${m[2]}`);
    expect(ops).toEqual(["ok:p0", "no:p0", "rs:p3"]);
  });
});
