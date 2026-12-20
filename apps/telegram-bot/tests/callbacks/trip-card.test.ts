import { describe, it, expect, vi, beforeEach } from "vitest";
import type { TripCard, TripCardPart } from "@mazkir/shared-types";

vi.mock("../../src/config.js", () => ({
  config: {
    botToken: "test-token", vaultServerUrl: "http://localhost:8000", vaultServerApiKey: "",
    authorizedUserId: 123, webappUrl: "", logLevel: "INFO", vaultTimezone: "Asia/Jerusalem",
    streamResponses: true, locationIngest: false, tripCard: false,
  },
}));

const api = vi.hoisted(() => ({
  tripCard: vi.fn(), tripsOn: vi.fn(), tripEdit: vi.fn(), tripMap: vi.fn(), tripTap: vi.fn(), getDaily: vi.fn(),
}));
vi.mock("../../src/api/client.js", () => {
  class ApiError extends Error {
    constructor(readonly status: number, statusText: string) {
      super(`API error: ${status} ${statusText}`);
    }
  }
  return { api, ApiError };
});
const rich = vi.hoisted(() => ({
  editRich: vi.fn(), sendRich: vi.fn(), richToPlainText: vi.fn(() => ""),
  editRichWithPhoto: vi.fn(), sendRichWithPhoto: vi.fn(),
}));
vi.mock("../../src/bot-utils/send-rich.js", () => rich);

import { tripCardHandlers, TRIP_CARD_TAP, parseTripTap, applyTripTap } from "../../src/callbacks/trip-card.js";
import { callbackHandlers } from "../../src/callbacks/index.js";
import { ApiError } from "../../src/api/client.js";
import { noteOpenQuestion, takeOpenQuestion, resetOpenQuestions } from "../../src/state/open-question.js";
import { getMapTheme, resetMapThemes } from "../../src/state/map-theme.js";
import { resetMapFileIds, setMapFileId } from "../../src/state/map-file-ids.js";
import { noteTripScreen, originOf, resetTripScreens } from "../../src/state/trip-screens.js";

function part(over: Partial<TripCardPart> = {}): TripCardPart {
  return {
    id: "s1", kind: "stop", name: "Cafe", state: "pending",
    start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T11:00:00+02:00",
    depth: 1, guesses: ["Bakery", "Market"],
    places: [{ letter: "a", label: "Corner shop", distance_m: 20 }, { letter: "b", label: "Park", distance_m: 40 }],
    open: false, ...over,
  };
}
function card(over: Partial<TripCard> = {}): TripCard {
  return {
    id: "abcdef12", version: 3, name: "Errand run", state: "pending",
    left: "2026-01-05T09:30:00+02:00", back: "2026-01-05T12:00:00+02:00",
    open: false, km: 3.2, can_undo: true, has_map: true,
    parts: [
      part(),
      part({ id: "s2", name: null, state: "asked", start: "2026-01-05T11:10:00+02:00", end: "2026-01-05T11:40:00+02:00" }),
    ],
    ...over,
  };
}
const PNG = new Uint8Array([137, 80, 78, 71]);

async function fire(data: string, composer = tripCardHandlers) {
  const ctx: any = {
    callbackQuery: { data, message: { message_id: 7, chat: { id: 1 } } },
    chat: { id: 1 },
    update: { callback_query: { data } },
    answerCallbackQuery: vi.fn(), editMessageText: vi.fn(),
  };
  await composer.middleware()(ctx, vi.fn(async () => {}));
  return ctx;
}
const toastOf = (ctx: any) => ctx.answerCallbackQuery.mock.calls[0]?.[0]?.text;
const drawn = () => rich.editRichWithPhoto.mock.calls[0] as [unknown, string, { key: string; bytes?: Uint8Array } | null];

describe("trip card taps", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetOpenQuestions();
    resetMapThemes();
    resetMapFileIds();
    api.tripMap.mockResolvedValue(PNG);
  });

  it("matches the callback grammar", () => {
    expect(TRIP_CARD_TAP.test("tc:abcdef12:3:ok:p0")).toBe(true);
    expect(TRIP_CARD_TAP.test("tc:abcdef12:3:ts:p0:-15.10")).toBe(true);
    expect(TRIP_CARD_TAP.test("tc:abcdef12:3:bk")).toBe(true);
    expect(TRIP_CARD_TAP.test("tc:ABCDEF12:3:ok:p0")).toBe(false);
    expect(TRIP_CARD_TAP.test("tc:abcdef12:x:ok")).toBe(false);
  });

  it("✓ on a part sends approve at the callback's version and redraws the returned card", async () => {
    const next = card({ version: 4 });
    api.tripEdit.mockResolvedValue({ ok: true, card: next, toast: "✓ Cafe" });
    const ctx = await fire("tc:abcdef12:3:ok:p0");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", { version: 3, op: "approve", part: "#0" });
    expect(toastOf(ctx)).toBe("✓ Cafe");
    expect(rich.editRichWithPhoto).toHaveBeenCalledOnce();
    const [, html, photo] = drawn();
    expect(html).toContain("Errand run");
    expect(html).toContain("tc:abcdef12:4:");
    expect(html).not.toContain("tg://photo");
    expect(photo).toEqual({ key: "abcdef12-4-trip--light", bytes: PNG });
    expect(api.tripMap).toHaveBeenCalledWith("abcdef12", "trip", null, "light");
  });

  it("a 409 redraws the returned card with its toast, without retrying", async () => {
    api.tripEdit.mockResolvedValue({ ok: false, status: 409, card: card({ version: 5 }), toast: "That trip changed; here it is now" });
    const ctx = await fire("tc:abcdef12:3:no:p0");
    expect(api.tripEdit).toHaveBeenCalledOnce();
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", { version: 3, op: "dismiss", part: "#0" });
    expect(toastOf(ctx)).toBe("That trip changed; here it is now");
    expect(drawn()[1]).toContain("tc:abcdef12:5:");
  });

  it("a 409 for another trip (after a join) addresses later taps to that trip", async () => {
    api.tripEdit.mockResolvedValue({ ok: false, status: 409, card: card({ id: "99887766", version: 1 }), toast: "joined" });
    await fire("tc:abcdef12:3:ok:p0");
    expect(drawn()[1]).toContain("tc:99887766:1:");
    expect(api.tripMap).toHaveBeenCalledWith("99887766", "trip", null, "light");
  });

  it("a refusal with no card toasts and keeps the message", async () => {
    api.tripEdit.mockResolvedValue({ ok: false, status: 422, card: null, toast: "That needs a stop" });
    const ctx = await fire("tc:abcdef12:3:rm:p0");
    expect(toastOf(ctx)).toBe("That needs a stop");
    expect(rich.editRichWithPhoto).not.toHaveBeenCalled();
  });

  it("a 404 toasts 'That trip is gone'", async () => {
    api.tripEdit.mockRejectedValue(new ApiError(404, "Not Found"));
    const ctx = await fire("tc:abcdef12:3:ok:p0");
    expect(toastOf(ctx)).toBe("That trip is gone");
    expect(rich.editRichWithPhoto).not.toHaveBeenCalled();
    api.tripCard.mockRejectedValue(new ApiError(404, "Not Found"));
    const ctx2 = await fire("tc:abcdef12:3:bk");
    expect(toastOf(ctx2)).toBe("That trip is gone");
  });

  it.each([
    ["un", "trip", { op: "undo", part: "trip" }],
    ["pz", "p0", { op: "pause", part: "#0" }],
    ["rm", "p1", { op: "remove_stop", part: "#1" }],
    ["rs", "p1", { op: "restore_block", part: "#1" }],
    ["all", "trip", { op: "approve", part: "trip" }],
    ["no", "trip", { op: "dismiss", part: "trip" }],
    ["st", "p0", { op: "split_trip", part: "#0" }],
  ])("%s on %s sends %o", async (code, tok, body) => {
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "ok" });
    await fire(`tc:abcdef12:3:${code}:${tok}`);
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", { version: 3, ...body });
  });

  it("names a stop from a guess and from a map letter, read from the card at that version", async () => {
    api.tripCard.mockResolvedValue(card());
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "Named" });
    await fire("tc:abcdef12:3:a1:p0");
    expect(api.tripEdit).toHaveBeenLastCalledWith("abcdef12", { version: 3, op: "name_stop", part: "#0", args: { name: "Market" } });
    // A map letter: the server looks the letter up, names the stop and learns the place.
    await fire("tc:abcdef12:3:pb:p1");
    expect(api.tripEdit).toHaveBeenLastCalledWith("abcdef12", { version: 3, op: "name_stop", part: "#1", args: { letter: "b" } });
  });

  it("a stop screen's tap by stop id applies at the current version after the trip has moved on", async () => {
    // Drawn at version 3; leaving the stop bumped the trip to 5 and a new stop came first.
    const now = card({ version: 5, parts: [part({ id: "s0", name: "Kiosk" }), ...card().parts] });
    api.tripCard.mockResolvedValue(now);
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 6 }), toast: "Named" });
    const ctx = await fire("tc:abcdef12:3:a0:s2");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", { version: 5, op: "name_stop", part: "#2", args: { name: "Bakery" } });
    expect(toastOf(ctx)).toBe("Named");
  });

  it("a tap by the id of a stop that is gone draws the card and sends nothing", async () => {
    api.tripCard.mockResolvedValue(card({ version: 5 }));
    const ctx = await fire("tc:abcdef12:3:pz:s7");
    expect(api.tripEdit).not.toHaveBeenCalled();
    expect(toastOf(ctx)).toBe("That part is gone; here is the trip now");
  });

  it("names the trip from tripNameGuesses", async () => {
    // Rename's first option is the name built from what you did (trip activities, 2026-12-19).
    api.tripCard.mockResolvedValue(card({ built: "Gym" }));
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "Named" });
    await fire("tc:abcdef12:3:a0:trip");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", { version: 3, op: "name_trip", part: "trip", args: { name: "Gym" } });
  });

  it("a version mismatch never sends a second request", async () => {
    api.tripCard.mockResolvedValue(card({ version: 4 }));
    const ctx = await fire("tc:abcdef12:3:a0:p0");
    expect(api.tripEdit).not.toHaveBeenCalled();
    expect(toastOf(ctx)).toBe("That trip changed; here it is now");
    expect(drawn()[1]).toContain("tc:abcdef12:4:");
  });

  it("saves a times draft as set_stop_times with the shifted times only", async () => {
    api.tripCard.mockResolvedValue(card());
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "Times set" });
    await fire("tc:abcdef12:3:ts:p0:-15.10");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", {
      version: 3, op: "set_stop_times", part: "#0",
      args: { start: "2026-01-05T09:45:00+02:00", end: "2026-01-05T11:10:00+02:00" },
    });
    await fire("tc:abcdef12:3:ts:p0:0.5");
    expect(api.tripEdit).toHaveBeenLastCalledWith("abcdef12", {
      version: 3, op: "set_stop_times", part: "#0", args: { end: "2026-01-05T11:05:00+02:00" },
    });
  });

  it("splits a stop at minutes after its start", async () => {
    api.tripCard.mockResolvedValue(card());
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "Stop split" });
    await fire("tc:abcdef12:3:sa:p0:30");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", {
      version: 3, op: "split_stop", part: "#0", args: { at: "2026-01-05T10:30:00+02:00" },
    });
  });

  it("joins a stop with the previous stop", async () => {
    api.tripCard.mockResolvedValue(card());
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "Stops joined" });
    await fire("tc:abcdef12:3:jn:p1");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", {
      version: 3, op: "merge_stops", part: "#1", args: { stop_ids: ["#0"] },
    });
  });

  it("joins the trip with the next trip of its day", async () => {
    const c = card();
    api.tripCard.mockResolvedValue(c);
    api.tripsOn.mockResolvedValue({
      date: "2026-01-05",
      trips: [card({ id: "11112222", left: "2026-01-05T08:00:00+02:00" }), c,
        // left after this trip left but before it came back: not a next trip
        card({ id: "77778888", left: "2026-01-05T11:00:00+02:00", back: "2026-01-05T11:30:00+02:00" }),
        // still open: the server refuses to join it
        card({ id: "99990000", left: "2026-01-05T13:00:00+02:00", back: null, open: true }),
        card({ id: "33334444", left: "2026-01-05T14:00:00+02:00" }), card({ id: "55556666", left: "2026-01-05T18:00:00+02:00" })],
    });
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "Trips joined" });
    await fire("tc:abcdef12:3:jn:trip");
    expect(api.tripsOn).toHaveBeenCalledWith("2026-01-05");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", {
      version: 3, op: "join_trips", part: "trip", args: { other_trip_id: "33334444" },
    });
  });

  it("the trip menu offers Join with next trip only when there is one", async () => {
    api.tripCard.mockResolvedValue(card());
    api.tripsOn.mockResolvedValue({ date: "2026-01-05", trips: [card(), card({ id: "33334444", left: "2026-01-05T14:00:00+02:00" })] });
    await fire("tc:abcdef12:3:tm:trip");
    expect(drawn()[1]).toContain(":jn:trip");
    vi.clearAllMocks();
    api.tripsOn.mockResolvedValue({ date: "2026-01-05", trips: [card()] });
    await fire("tc:abcdef12:3:tm:trip");
    expect(drawn()[1]).not.toContain(":jn:trip");
    vi.clearAllMocks();
    api.tripsOn.mockRejectedValue(new Error("down"));
    await fire("tc:abcdef12:3:tm:trip");
    expect(drawn()[1]).toContain("✕ Not a trip");
    expect(drawn()[1]).not.toContain(":jn:trip");
  });

  it("join with previous never reaches across a ✕'d stop", async () => {
    api.tripCard.mockResolvedValue(card({ parts: [part(), part({ id: "s2", state: "dismissed" }), part({ id: "s3" })] }));
    await fire("tc:abcdef12:3:jn:p2");
    expect(api.tripEdit).not.toHaveBeenCalled();
  });

  it("after a split, lands on the first half's stop screen", async () => {
    api.tripCard.mockResolvedValue(card());
    api.tripEdit.mockResolvedValue({
      ok: true, toast: "Stop split",
      card: card({ version: 4, parts: [part({ id: "s1a" }), part({ id: "s1b", name: null, state: "asked" }), part({ id: "s2" })] }),
    });
    await fire("tc:abcdef12:3:sa:p0:30");
    expect(drawn()[1]).toContain("tc:abcdef12:4:se:p0");
    expect(drawn()[2]?.key).toBe("abcdef12-4-stop-s1a-light");
  });

  it("a card for another trip (joined) is never read for arguments or part indexes", async () => {
    api.tripCard.mockResolvedValue(card({ id: "99887766" }));
    const ctx = await fire("tc:abcdef12:3:a0:p0");
    expect(api.tripEdit).not.toHaveBeenCalled();
    expect(toastOf(ctx)).toBe("That trip changed; here it is now");
    vi.clearAllMocks();
    await fire("tc:abcdef12:3:ed:p0");
    expect(drawn()[1]).not.toContain(":se:");
  });

  it("stop-only flows skip a leg: ✎, name, type-it and naming open the trip card", async () => {
    const legCard = card({ parts: [part(), part({ id: "leg:s1-s2", kind: "leg", name: null, state: "pending", guesses: ["Walk"] })] });
    api.tripCard.mockResolvedValue(legCard);
    for (const op of ["ed", "nm", "sp", "ty"]) {
      vi.clearAllMocks();
      api.tripCard.mockResolvedValue(legCard);
      await fire(`tc:abcdef12:3:${op}:p1`);
      expect(api.tripMap).not.toHaveBeenCalledWith("abcdef12", "stop", expect.anything(), expect.anything());
      expect(takeOpenQuestion(1)).toBeUndefined();
      expect(drawn()[1]).toContain("Errand run");
      expect(drawn()[1]).not.toContain("Stop ");
    }
    vi.clearAllMocks();
    api.tripCard.mockResolvedValue(legCard);
    await fire("tc:abcdef12:3:a0:p1");
    expect(api.tripEdit).not.toHaveBeenCalled();
  });

  it("with no next trip, join says so and sends nothing", async () => {
    api.tripCard.mockResolvedValue(card());
    api.tripsOn.mockResolvedValue({ date: "2026-01-05", trips: [card()] });
    const ctx = await fire("tc:abcdef12:3:jn:trip");
    expect(api.tripEdit).not.toHaveBeenCalled();
    expect(toastOf(ctx)).toMatch(/no later trip/i);
  });

  it("navigation fetches the card and redraws locally, with no edit call", async () => {
    api.tripCard.mockResolvedValue(card());
    await fire("tc:abcdef12:3:ed:p0");
    expect(api.tripEdit).not.toHaveBeenCalled();
    const [, html, photo] = drawn();
    expect(html).toContain("tc:abcdef12:3:se:s1");
    expect(api.tripMap).toHaveBeenCalledWith("abcdef12", "stop", "s1", "light");
    expect(photo?.key).toBe("abcdef12-3-stop-s1-light");
  });

  it("uses the cached file_id rather than fetching the map again", async () => {
    api.tripCard.mockResolvedValue(card());
    setMapFileId("abcdef12-3-trip--light", "FILE");
    await fire("tc:abcdef12:3:bk");
    expect(api.tripMap).not.toHaveBeenCalled();
    expect(drawn()[2]).toEqual({ key: "abcdef12-3-trip--light" });
  });

  it("an open trip's map is fetched again: new points do not bump the version", async () => {
    api.tripCard.mockResolvedValue(card({ open: true, back: null }));
    setMapFileId("abcdef12-3-trip--light", "FILE");
    await fire("tc:abcdef12:3:bk");
    expect(api.tripMap).toHaveBeenCalledWith("abcdef12", "trip", null, "light");
    expect(drawn()[2]).toEqual({ key: "abcdef12-3-trip--light", bytes: PNG });
  });

  it("an edit answered with no toast answers the tap with none", async () => {
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: null });
    const ctx = await fire("tc:abcdef12:3:ok:p0");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith(undefined);
  });

  it("a null map draws the card without an image", async () => {
    api.tripCard.mockResolvedValue(card());
    api.tripMap.mockResolvedValue(null);
    await fire("tc:abcdef12:3:bk");
    expect(drawn()[2]).toBeNull();
  });

  it("the theme toggle flips the chat's theme and the map key", async () => {
    api.tripCard.mockResolvedValue(card());
    await fire("tc:abcdef12:3:th:trip");
    expect(getMapTheme(1)).toBe("dark");
    expect(api.tripMap).toHaveBeenCalledWith("abcdef12", "trip", null, "dark");
    expect(drawn()[2]?.key).toBe("abcdef12-3-trip--dark");
    // ◐ sits under the card's map now, so it redraws the card (owner, 2026-12-15).
    expect(drawn()[1]).toContain("✓ All right");
  });

  it("✎ on the trip row draws the card in the same message (owner, 2026-12-09)", async () => {
    api.tripCard.mockResolvedValue(card());
    await fire("tc:abcdef12:3:ed:trip");
    expect(rich.editRichWithPhoto).toHaveBeenCalledOnce();
    expect(rich.sendRichWithPhoto).not.toHaveBeenCalled();
    expect(drawn()[1]).toContain('data="day:');
  });

  it("eh is no longer a tap (the 🏠 button is gone)", async () => {
    api.tripCard.mockResolvedValue(card());
    await fire("tc:abcdef12:3:eh:p0");
    expect(api.tripEdit).not.toHaveBeenCalled();
  });

  it("an old part index never opens a screen on a changed trip", async () => {
    api.tripCard.mockResolvedValue(card({ version: 9 }));
    const ctx = await fire("tc:abcdef12:3:ed:p1");
    expect(toastOf(ctx)).toBe("That trip changed; here it is now");
    expect(drawn()[1]).not.toContain("Stop 2 of 2");
  });

  it("every redraw restores the pending open question", async () => {
    api.tripCard.mockResolvedValue(card());
    noteOpenQuestion(1, "held");
    await fire("tc:abcdef12:3:tm:trip");
    expect(takeOpenQuestion(1)).toBe("held");
  });

  it("type-it arms the open question naming the trip and the part", async () => {
    api.tripCard.mockResolvedValue(card());
    const ctx = await fire("tc:abcdef12:3:ty:p1");
    // ✎ is a toggle now: the screen redraws with it pressed (owner, 2026-12-15).
    expect(drawn()[1]).toContain("✎ Typing…");
    expect(toastOf(ctx)).toMatch(/next message/);
    expect(takeOpenQuestion(1)).toBe("What was stop 2? [trip abcdef12 · stop s2]");
    await fire("tc:abcdef12:3:ty:trip");
    expect(takeOpenQuestion(1)).toBe("What was this trip? [trip abcdef12]");
  });

  it("a trip-wide times tap (from an old message) sends nothing", async () => {
    api.tripCard.mockResolvedValue(card());
    await fire("tc:abcdef12:3:ts:trip:5.0");
    await fire("tc:abcdef12:3:tt:trip:5.0");
    expect(api.tripEdit).not.toHaveBeenCalled();
    for (const [, html] of rich.editRichWithPhoto.mock.calls) expect(html).not.toContain("Times · the whole trip");
  });
});

describe("the exported edit step (shared with /day's td: taps)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("parses the callback grammar, with or without the tc: prefix's twin", () => {
    expect(parseTripTap("tc:abcdef12:3:ts:p0:-15.10")).toEqual({ id: "abcdef12", version: 3, op: "ts", part: "p0", arg: "-15.10" });
    expect(parseTripTap("td:abcdef12:3:ok:p1")).toEqual({ id: "abcdef12", version: 3, op: "ok", part: "p1", arg: undefined });
    expect(parseTripTap("tc:abcdef12:3:bk")).toEqual({ id: "abcdef12", version: 3, op: "bk", part: undefined, arg: undefined });
    expect(parseTripTap("trip:abcdef12:s1:ok")).toBeNull();
    expect(parseTripTap("tc:abcdef12:x:ok")).toBeNull();
  });

  it("applies an edit and returns the card and toast, drawing nothing", async () => {
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "✓ Cafe" });
    const out = await applyTripTap(api as never, parseTripTap("td:abcdef12:3:ok:p0")!);
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", { version: 3, op: "approve", part: "#0" });
    expect(out).toMatchObject({ applied: true, toast: "✓ Cafe", card: { version: 4 } });
    expect(rich.editRichWithPhoto).not.toHaveBeenCalled();
    expect(rich.sendRichWithPhoto).not.toHaveBeenCalled();
  });

  it("a refusal returns the server's card and toast, unapplied", async () => {
    api.tripEdit.mockResolvedValue({ ok: false, status: 409, card: card({ version: 5 }), toast: "✓ waits until the trip is over" });
    const out = await applyTripTap(api as never, parseTripTap("td:abcdef12:3:ok:trip")!);
    expect(out).toMatchObject({ applied: false, toast: "✓ waits until the trip is over", card: { version: 5 } });
  });

  it("a gone trip says so", async () => {
    api.tripEdit.mockRejectedValue(new ApiError(404, "Not Found"));
    const out = await applyTripTap(api as never, parseTripTap("td:abcdef12:3:no:p0")!);
    expect(out).toEqual({ card: null, toast: "That trip is gone", gone: true, applied: false });
  });
});

describe("registration", () => {
  beforeEach(() => vi.clearAllMocks());

  it("with TRIP_CARD off, tc: taps are not handled and trip: taps still reach callbacks/trip.ts", async () => {
    api.tripTap.mockResolvedValue({ receipt: null, toast: "ok", open_question: null });
    await fire("tc:abcdef12:3:bk", callbackHandlers as never);
    expect(api.tripCard).not.toHaveBeenCalled();
    await fire("trip:abcdef12:s1:ok", callbackHandlers as never);
    expect(api.tripTap).toHaveBeenCalledWith("abcdef12", "s1", "ok");
  });

  it("with TRIP_CARD on, tc: taps reach the trip card handler", async () => {
    vi.resetModules();
    vi.doMock("../../src/config.js", () => ({
      config: { botToken: "t", authorizedUserId: 123, vaultTimezone: "Asia/Jerusalem", tripCard: true },
    }));
    const { callbackHandlers: on } = await import("../../src/callbacks/index.js");
    api.tripCard.mockResolvedValue(card());
    api.tripMap.mockResolvedValue(null);
    await fire("tc:abcdef12:3:bk", on as never);
    expect(api.tripCard).toHaveBeenCalledWith("abcdef12");
    expect(rich.editRichWithPhoto).toHaveBeenCalledOnce();
    vi.doUnmock("../../src/config.js");
  });
});


describe("an answer goes back to the screen you were in (owner, 2026-12-14)", () => {
  const DAY = {
    date: "2026-01-05", tokens_today: 0, tokens_total: 0, blocks: [], gaps: [], incomplete: [], todos: [], notes: [],
    coverage: { covered_minutes: 0, unaccounted_minutes: 0, elapsed_minutes: 1440, confirmed_minutes: 0, pending_minutes: 0 },
  };
  beforeEach(() => {
    vi.clearAllMocks();
    resetOpenQuestions();
    resetTripScreens();
    resetMapFileIds();
    api.tripMap.mockResolvedValue(PNG);
    api.tripCard.mockResolvedValue(card());
    api.getDaily.mockResolvedValue(DAY);
    api.tripsOn.mockResolvedValue({ date: "2026-01-05", trips: [card({ version: 4 })] });
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "Named" });
  });

  it("a stop opened over /day goes back to that /day once it is named", async () => {
    noteTripScreen(1, 7, "abcdef12", { kind: "day", date: "2026-01-05" });
    const ctx = await fire("tc:abcdef12:3:a0:s2");
    expect(api.tripEdit).toHaveBeenCalledOnce();
    expect(api.getDaily).toHaveBeenCalledWith("2026-01-05");
    expect(rich.editRich).toHaveBeenCalledOnce();
    expect(rich.editRichWithPhoto).not.toHaveBeenCalled();
    expect(toastOf(ctx)).toBe("Named");
  });

  it("a stop opened from the card goes back to the card", async () => {
    noteTripScreen(1, 7, "abcdef12", { kind: "card" });
    await fire("tc:abcdef12:3:pb:s2");
    expect(drawn()[1]).not.toContain("Stop 2 of 2");
    expect(drawn()[1]).toContain("Errand run");
    expect(api.getDaily).not.toHaveBeenCalled();
  });

  it("a pause or a removal goes back the same way", async () => {
    noteTripScreen(1, 7, "abcdef12", { kind: "day", date: "2026-01-05" });
    api.tripEdit.mockResolvedValue({ ok: true, card: card({ version: 4 }), toast: "A pause" });
    await fire("tc:abcdef12:3:pz:p1");
    expect(api.getDaily).toHaveBeenCalledWith("2026-01-05");
  });

  it("with nowhere known to go back to, a named stop stays on its screen, as before", async () => {
    await fire("tc:abcdef12:3:a0:s2");
    expect(drawn()[1]).toContain("tc:abcdef12:4:se:s2");
    expect(api.getDaily).not.toHaveBeenCalled();
  });

  it("✎ on a stop of the card remembers the card as where you came from", async () => {
    await fire("tc:abcdef12:3:ed:p1");
    expect(originOf(1, 7)).toEqual({ kind: "card" });
  });

  it("a crumb back to the stop keeps where you came from", async () => {
    noteTripScreen(1, 7, "abcdef12", { kind: "day", date: "2026-01-05" });
    await fire("tc:abcdef12:3:ed:s2");
    expect(originOf(1, 7)).toEqual({ kind: "day", date: "2026-01-05" });
  });
});
