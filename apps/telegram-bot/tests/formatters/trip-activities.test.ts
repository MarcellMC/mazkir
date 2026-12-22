/** The trip screens as the owner approved them in the sandbox (trip activities spec, "Built from
 *  the prototype", 2026-12-19): lengths not end times, › and 〉, the ✎ toggle, the card's rows,
 *  the stop screen, Edit trip, Not right and Rename. */
import { describe, it, expect } from "vitest";
import type { TripCard, TripCardPart } from "@mazkir/shared-types";
import { shortDur } from "../../src/formatters/stop-label.js";
import { treeRows, typeToggle, withTyping } from "../../src/formatters/trip-tree.js";
import { tripCardRich } from "../../src/formatters/trip-card-rich.js";
import {
  stopScreen, stopEditScreen, renameScreen, tripMenu, notRightScreen, tripNameGuesses,
} from "../../src/formatters/trip-screens-rich.js";
import { plain } from "../helpers/plain.js";

function part(over: Partial<TripCardPart> = {}): TripCardPart {
  return {
    id: "s1", kind: "stop", name: "Sauna", state: "pending",
    start: "2026-01-05T20:38:00+02:00", end: "2026-01-05T22:06:00+02:00",
    depth: 1, guesses: ["Sauna", "Gym"], places: [{ letter: "a", label: "Spa", distance_m: 20 }],
    open: false, activity: "Sauna", place: "Sports club", place_how: "at", default: null, defaulted: false, ...over,
  };
}
function asked(id: string, start: string): TripCardPart {
  return part({ id, name: null, activity: null, state: "asked", start, end: start.replace(/T(\d\d)/, (_m, h) => `T${String(Number(h) + 1).padStart(2, "0")}`), guesses: [] });
}
function card(over: Partial<TripCard> = {}): TripCard {
  return {
    id: "abcdef1234567890", version: 3, name: "Coffee and Sauna", state: "pending",
    left: "2026-01-05T20:00:00+02:00", back: "2026-01-05T23:10:00+02:00",
    open: false, km: 4.1, can_undo: false, has_map: true,
    parts: [part(), asked("s2", "2026-01-05T22:10:00+02:00")],
    built: "Coffee and Sauna", source: "built", mode: "Drive", suggested: [],
    ...over,
  };
}
type Btn = { label: string; data: string; style?: string };
const buttons = (h: string): Btn[] => [...plain(h).matchAll(/<tg-button([^>]*)>([^<]*)<\/tg-button>/g)].map((m) => ({
  label: m[2]!, data: /data="([^"]*)"/.exec(m[1]!)?.[1] ?? "", style: /style="([^"]*)"/.exec(m[1]!)?.[1],
}));
const labels = (h: string) => buttons(h).map((b) => b.label);
const ops = (h: string) => buttons(h).map((b) => b.data.split(":")[3]);

describe("lengths, not end times", () => {
  it("writes a length short", () => {
    expect(shortDur(28)).toBe("28m");
    expect(shortDur(88)).toBe("1h 28m");
    expect(shortDur(120)).toBe("2h");
  });

  it("a row is its start, its name and its length; the trip closes on ⌂", () => {
    const rows = treeRows(card(), { withButtons: true }).map(plain);
    const s1 = rows[1]!;
    expect(s1).toContain("Sauna");
    expect(s1).toContain("<sub>1h 28m</sub>");
    expect(s1).not.toMatch(/–/);
    expect(rows[0]).toContain("<sub>3h 10m</sub>");
    expect(rows.at(-1)).toContain("└ ⌂");
    expect(rows.at(-1)).not.toContain("home");
  });

  it("a stop still going says now", () => {
    const c = card({ open: true, back: null, parts: [part({ open: true })] });
    expect(plain(treeRows(c, { withButtons: true })[1]!)).toContain("<sub>now</sub>");
  });

  it("an activity reads with its place as a detail", () => {
    expect(plain(treeRows(card(), { withButtons: false })[1]!)).toMatch(/Sauna <i>· Sports club<\/i>/);
  });
});

describe("row buttons", () => {
  it("› opens a stop and 〉 opens a trip", () => {
    const rows = treeRows(card(), { withButtons: true, tripButtons: true, day: "2026-01-05" });
    expect(buttons(rows[1]!).find((b) => b.label === "›")?.data).toContain(":ed:p0");
    expect(buttons(rows[0]!).find((b) => b.label === "〉")?.data).toContain(":ed:trip");
    expect(rows.join("")).not.toContain(">✎<");
  });
});

describe("✎ is a toggle", () => {
  it("reads Type it until it is pressed for this value", () => {
    expect(typeToggle(card(), "p0", "s", "s1").button).toContain("✎ Type it");
    expect(typeToggle(card(), "p0", "s", "s1").note).toBe("");
  });

  it("pressed, it says what Mazkir waits for", () => {
    const t = withTyping({ trip8: "abcdef12", target: "name:s1" }, () => typeToggle(card(), "p0", "s", "s1"));
    expect(t.button).toContain("✎ Typing…");
    expect(t.button).toContain('style="primary"');
    expect(t.note).toContain("Waiting for you to type the name");
  });

  it("pressed for another value, it stays up", () => {
    const t = withTyping({ trip8: "abcdef12", target: "times:s1" }, () => typeToggle(card(), "p0", "s", "s1"));
    expect(t.button).toContain("✎ Type it");
  });
});

describe("the card", () => {
  const html = (c: TripCard) => plain(tripCardRich(c, { hasMap: true }));

  it("⟲ and ◐ sit under the map, before the crumbs", () => {
    const h = html(card());
    expect(h.indexOf("⟲")).toBeGreaterThan(-1);
    expect(h.indexOf("⟲")).toBeLessThan(h.indexOf("day:"));
    expect(ops(h)).toEqual(expect.arrayContaining(["bk", "th"]));
  });

  it("the heading has the length, the km, the way it moved and ⌂", () => {
    const h = html(card());
    expect(h).toContain("3 h 10 min · 4.1 km · Drive · ⌂");
  });

  it("the bottom rows: ✓ ✕, then ✎ Rename Edit", () => {
    const ls = labels(html(card()));
    expect(ls).toEqual(expect.arrayContaining(["✓ All right", "✕ Not right", "✎ Type it", "Rename ›", "Edit ›"]));
    expect(ls).not.toContain("○ Rest were pauses");
  });

  it("Rest were pauses only with three stops or more still asking", () => {
    const three = card({ parts: [asked("s1", "2026-01-05T20:10:00+02:00"), asked("s2", "2026-01-05T21:10:00+02:00"), asked("s3", "2026-01-05T22:10:00+02:00")] });
    const b = buttons(html(three)).find((x) => x.label === "○ Rest were pauses");
    expect(b?.data).toBe("tc:abcdef12:3:rp:trip");
  });

  it("a trip with no name asks, with its guesses and ✎ right there", () => {
    const h = html(card({ name: null, state: "asked", built: null, suggested: ["Night out"] }));
    expect(h).toContain("What was this trip?");
    expect(labels(h)).toEqual(expect.arrayContaining(["Night out", "✎ Type it"]));
  });
});

describe("the stop screen", () => {
  it("what, answer, edit, navigation (owner, 2026-12-21)", () => {
    const c = card({ parts: [part(), asked("s2", "2026-01-05T22:10:00+02:00"), asked("s3", "2026-01-05T23:00:00+02:00")] });
    const h = plain(stopScreen(c, 1).html);
    expect(h).toContain("What did you do there?");
    const ls = labels(h);
    expect(ls).toEqual(expect.arrayContaining(["Just a pause", "✎ Type it", "Edit stop ›", "‹", "2 of 3", "›"]));
    // Edit is its own section, before the navigation; the pager comes last.
    expect(ls.indexOf("Edit stop ›")).toBeLessThan(ls.indexOf("‹ Mon 5 Jan"));
    expect(ls.slice(-3)).toEqual(["‹", "2 of 3", "›"]);
    expect(buttons(h).find((b) => b.label === "Edit stop ›")?.data).toBe("tc:abcdef12:3:se:s2");
    expect(buttons(h).find((b) => b.label === "‹")?.data).toBe("tc:abcdef12:3:ed:s1");
    expect(buttons(h).find((b) => b.label === "›")?.data).toBe("tc:abcdef12:3:ed:s3");
    expect(buttons(h).find((b) => b.label === "2 of 3")?.data).toBe("noop");
  });

  it("the first stop has no ‹, the last no ›", () => {
    const ls = labels(stopScreen(card(), 0).html);
    expect(ls).not.toContain("‹");
    expect(ls).toContain("›");
    expect(labels(stopScreen(card(), 1).html)).not.toContain("›");
    expect(labels(stopScreen(card(), 1).html)).toContain("‹");
  });

  it("a stop named from your history shows ★ first and asks for ✓", () => {
    const c = card({ parts: [part({ defaulted: true, default: "Sauna" })] });
    const h = plain(stopScreen(c, 0).html);
    const star = buttons(h).find((b) => b.label === "★ Sauna");
    expect(star?.style).toBe("primary");
    expect(h).toContain("What did you do there?");
  });

  it("a named guess offers ✓ Right", () => {
    expect(labels(stopScreen(card(), 0).html)).toContain("✓ Right");
  });

  it("while you are there it asks what you are doing", () => {
    const c = card({ open: true, back: null, parts: [part({ id: "s1", name: null, activity: null, state: "asked", open: true })] });
    expect(plain(stopScreen(c, 0).html)).toContain("What are you doing there?");
  });

  it("its Edit screen holds times, split, join and remove", () => {
    const c = card({ parts: [part(), part({ id: "s2", start: "2026-01-05T22:10:00+02:00", end: "2026-01-05T22:40:00+02:00" })] });
    expect(labels(stopEditScreen(c, 1).html)).toEqual(["⏱ Times", "✂ Split", "⇄ Join with previous", "🗑 Remove", "‹ Mon 5 Jan", "‹ Coffee and Sauna", "‹ Sauna"]);
  });
});

describe("Edit trip, Not right and Rename", () => {
  it("Edit trip splits at a named stop, joins, or says it was not a trip", () => {
    const c = card({ parts: [part(), part({ id: "s2", name: "Coffee", activity: "Coffee", start: "2026-01-05T22:10:00+02:00", end: "2026-01-05T22:40:00+02:00" })] });
    const ls = labels(tripMenu(c, { hasNextTrip: true }).html);
    expect(ls).toEqual(expect.arrayContaining(["Sauna · 20:38", "Coffee · 22:10", "⇄ Join with next trip", "✕ Not a trip"]));
    expect(ls).not.toContain("Rename");
  });

  it("Not right asks which part", () => {
    expect(ops(notRightScreen(card()).html)).toEqual(expect.arrayContaining(["rn", "tm", "no"]));
  });

  it("Rename says it is looking, then offers the built name and the suggestions", () => {
    const loading = plain(renameScreen(card({ name: "Night out", source: "answer" }), { loading: true }).html);
    expect(loading).toContain("Looking for suggestions…");
    const c = card({ name: "Night out", source: "answer", suggested: ["Evening with friends", "Night out"] });
    expect(tripNameGuesses(c)).toEqual(["Coffee and Sauna", "Evening with friends"]);
    const h = renameScreen(c).html;
    expect(buttons(h).find((b) => b.label === "Coffee and Sauna")?.style).toBe("primary");
    expect(labels(h)).toContain("✎ Type it");
  });

  it("a Hebrew suggestion keeps the line left-to-right", () => {
    const h = renameScreen(card({ suggested: ["ערב עם חברים"] })).html;
    expect(h).toContain("\u2068ערב עם חברים\u2069");
  });
});
