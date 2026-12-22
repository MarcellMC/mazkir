import { describe, it, expect } from "vitest";
import { buildBlockEditRich, NUDGES } from "../../src/formatters/block-edit-rich.js";
import { plain } from "../helpers/plain.js";
import type { DailyBlock } from "@mazkir/shared-types";

const block: DailyBlock = {
  id: "e1", start: "09:05", end: "10:00", title: "Standup",
  source: "calendar", type: "event", completed: false,
  activity: null, category: null, state: "pending", habit_progress: null,
};

describe("the nudge pad", () => {
  it("offers 30, 15 and 5 minute steps, largest first", () => {
    expect(NUDGES).toEqual([30, 15, 5]);
  });

  it("puts the minus row above the plus row, magnitudes aligned", () => {
    const html = buildBlockEditRich(block, "2026-09-10", 0, 0).html!;
    // Two explicit rows per field: a single row of six wraps to 3+3 on its
    // own, so pinning the arrangement means emitting the rows ourselves.
    expect(html.indexOf("−30")).toBeLessThan(html.indexOf("+30"));
    expect(html.indexOf("−30")).toBeLessThan(html.indexOf("−15"));
    expect(html.indexOf("−15")).toBeLessThan(html.indexOf("−5"));
  });

  it("carries the running draft in the callback data", () => {
    const html = buildBlockEditRich(block, "2026-09-10", -15, 30).html!;
    // Each button adds its own step to what is already accumulated.
    expect(html).toContain('data="adj:2026-09-10:e1:-45:30"');  // start −15 then −30
    expect(html).toContain('data="adj:2026-09-10:e1:-10:30"');  // start −15 then +5
    expect(html).toContain('data="adj:2026-09-10:e1:-15:60"');  // end 30 then +30
  });

  it("keeps every callback inside the 64-byte budget", () => {
    const html = buildBlockEditRich(block, "2026-09-10", -120, 120).html!;
    for (const m of html.matchAll(/data="([^"]+)"/g)) {
      expect(new TextEncoder().encode(m[1]!).length).toBeLessThanOrEqual(64);
    }
  });

  it("shows the drafted times, not the stored ones", () => {
    const html = buildBlockEditRich(block, "2026-09-10", 10, -20).html!;
    expect(html).toContain("09:15");
    expect(html).toContain("09:40");
  });

  it("puts the nudge rows inside <td> elements", () => {
    const html = buildBlockEditRich(block, "2026-09-10", 0, 0).html!;
    expect(html).toMatch(/<td><tg-button-row>[\s\S]*?−30[\s\S]*?<\/tg-button-row>/);
  });
});

describe("save and back", () => {
  it("saves with the accumulated deltas", () => {
    const html = buildBlockEditRich(block, "2026-09-10", -15, 30).html!;
    expect(html).toContain('data="adjsave:2026-09-10:e1:-15:30"');
  });

  it("block edit view ends with its back row", () => {
    // The way back is the last thing on the screen (owner, 2026-12-21): one
    // left-aligned row, `‹ Thu 10 Sep`, and no bold "you are here" step.
    for (const confirm of [false, true]) {
      const html = plain(buildBlockEditRich(block, "2026-09-10", 0, 0, confirm).html!);
      expect(html.endsWith(
        '<table><tr><td><tg-button-row><tg-button type="callback_data" data="day:2026-09-10">‹ Thu 10 Sep</tg-button></tg-button-row></td></tr></table>',
      )).toBe(true);
      expect(html).not.toContain("← back");
    }
    expect(plain(buildBlockEditRich(block, "2026-09-10", 0, 0).html!)).not.toContain("<b>Standup</b>");
  });

  it("goes back to the day it came from", () => {
    const html = buildBlockEditRich(block, "2026-09-10", 0, 0).html!;
    expect(html).toContain('data="day:2026-09-10"');
  });

  it("offers one save button, not a separate save and approve", () => {
    const html = buildBlockEditRich(block, "2026-09-10", 0, 0).html!;
    expect((html.match(/data="adjsave:/g) ?? []).length).toBe(1);
  });
});

describe("the event actions", () => {
  it("renders cancel and delete, delete styled as dangerous", () => {
    const html = buildBlockEditRich(block, "2026-09-10", 0, 0).html!;
    expect(html).toContain("cancel in calendar");
    expect(html).toMatch(/data="evdel:ask:2026-09-10:e1"[^>]*style="danger"/);
  });

  it("gives cancel the date too, so it acts on the day it was drawn for", () => {
    const html = buildBlockEditRich(block, "2026-09-10", 0, 0).html!;
    expect(html).toContain('data="cal:cancel:2026-09-10:e1"');
  });

  it("does not delete on the first tap — it asks", () => {
    const html = buildBlockEditRich(block, "2026-09-10", 0, 0).html!;
    expect(html).not.toContain("evdel:yes");
  });

  it("the confirmation offers delete or keep, and nothing else destructive", () => {
    const html = buildBlockEditRich(block, "2026-09-10", 0, 0, true).html!;
    expect(html).toMatch(/data="evdel:yes:2026-09-10:e1"[^>]*style="danger"/);
    expect(html).toContain('data="block:edit:2026-09-10:e1"');
    expect(html).not.toContain("evdel:ask");
  });

  it("keeps the delete callbacks inside the 64-byte budget for a Google-length id", () => {
    const googleId = { ...block, id: "evt_" + "x".repeat(26) };
    for (const confirm of [false, true]) {
      const html = buildBlockEditRich(googleId, "2026-09-10", 0, 0, confirm).html!;
      for (const m of html.matchAll(/data="([^"]+)"/g)) {
        expect(new TextEncoder().encode(m[1]!).length).toBeLessThanOrEqual(64);
      }
    }
  });
});

describe("no rename button", () => {
  it("does not offer one", () => {
    // Ship 4 already renames by talking, and a button whose only power is to
    // open a text prompt is not an improvement on saying it.
    const html = buildBlockEditRich(block, "2026-09-10", 0, 0).html!;
    expect(html.toLowerCase()).not.toContain("rename");
  });
});
