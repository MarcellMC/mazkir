/** The card's new taps (trip activities, 2026-12-19): the ✎ toggle, Rest were pauses, Rename's
 *  suggestions, the stop's Edit screen, the theme under the map, and answering stop after stop. */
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
  tripNames: vi.fn(),
}));
vi.mock("../../src/api/client.js", () => {
  class ApiError extends Error {
    constructor(readonly status: number, statusText: string) { super(`API error: ${status} ${statusText}`); }
  }
  return { api, ApiError };
});
const rich = vi.hoisted(() => ({
  editRich: vi.fn(), sendRich: vi.fn(), richToPlainText: vi.fn(() => ""),
  editRichWithPhoto: vi.fn(), sendRichWithPhoto: vi.fn(),
}));
vi.mock("../../src/bot-utils/send-rich.js", () => rich);

import { tripCardHandlers } from "../../src/callbacks/trip-card.js";
import { peekOpenQuestion, resetOpenQuestions } from "../../src/state/open-question.js";
import { noteTripScreen, resetTripScreens } from "../../src/state/trip-screens.js";
import { plain } from "../helpers/plain.js";

function part(over: Partial<TripCardPart> = {}): TripCardPart {
  return {
    id: "s1", kind: "stop", name: "Cafe", state: "pending",
    start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T11:00:00+02:00",
    depth: 1, guesses: ["Coffee", "Bakery"], places: [], open: false,
    activity: "Cafe", place: "Lumen", place_how: "at", ...over,
  };
}
const ask = (id: string, h: number) => part({ id, name: null, activity: null, state: "asked",
  start: `2026-01-05T${h}:00:00+02:00`, end: `2026-01-05T${h}:30:00+02:00` });
function card(over: Partial<TripCard> = {}): TripCard {
  return {
    id: "abcdef12", version: 3, name: "Errand run", state: "pending",
    left: "2026-01-05T09:30:00+02:00", back: "2026-01-05T16:00:00+02:00",
    open: false, km: 3.2, can_undo: true, has_map: false,
    parts: [part(), ask("s2", 12), ask("s3", 13), ask("s4", 14)], built: "Cafe", source: "built", suggested: [],
    ...over,
  };
}
async function fire(data: string, messageId = 7) {
  const ctx: any = {
    callbackQuery: { data, message: { message_id: messageId, chat: { id: 1 } } },
    chat: { id: 1 }, update: { callback_query: { data } },
    answerCallbackQuery: vi.fn(), editMessageText: vi.fn(),
  };
  await tripCardHandlers.middleware()(ctx, vi.fn(async () => {}));
  return ctx;
}
const toastOf = (ctx: any) => ctx.answerCallbackQuery.mock.calls[0]?.[0]?.text;
const drawnHtml = (k = 0) => plain(String(rich.editRichWithPhoto.mock.calls[k]?.[1] ?? ""));

describe("the card's new taps", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetOpenQuestions();
    resetTripScreens();
    api.tripCard.mockResolvedValue(card());
  });

  it("✎ on the times screen waits for the times, and draws pressed", async () => {
    const ctx = await fire("tc:abcdef12:3:ty:s1:t");
    expect(peekOpenQuestion(1)).toMatch(/What were the times of stop 1\? \[trip abcdef12 · stop s1\]/);
    expect(toastOf(ctx)).toBeTruthy();
    expect(drawnHtml()).toContain("✎ Typing…");
    expect(drawnHtml()).toContain("Times");
  });

  it("✎ again stops waiting", async () => {
    await fire("tc:abcdef12:3:ty:s1:t");
    const ctx = await fire("tc:abcdef12:3:ty:s1:t");
    expect(toastOf(ctx)).toBe("Stopped waiting");
    expect(peekOpenQuestion(1)).toBeUndefined();
    expect(drawnHtml(1)).toContain("✎ Type it");
  });

  it("✎ pressed in another message is not this one's", async () => {
    await fire("tc:abcdef12:3:ty:s1:t", 7);
    await fire("tc:abcdef12:3:ty:s1:t", 8);
    expect(drawnHtml(1)).toContain("✎ Typing…");
    expect(peekOpenQuestion(1)).toBeDefined();
  });

  it("Rest were pauses pauses each stop still asking, one at a time", async () => {
    let c = card();
    api.tripEdit.mockImplementation(async (_id: string, body: any) => {
      const k = Number(body.part.slice(1));
      c = { ...c, version: c.version + 1, parts: c.parts.map((p, i) => (i === k ? { ...p, state: "pause" as const } : p)) };
      return { ok: true, card: c, toast: null };
    });
    const ctx = await fire("tc:abcdef12:3:rp:trip");
    expect(api.tripEdit.mock.calls.map((x) => x[1])).toEqual([
      { version: 3, op: "pause", part: "#1" }, { version: 4, op: "pause", part: "#2" }, { version: 5, op: "pause", part: "#3" },
    ]);
    expect(toastOf(ctx)).toBe("3 marked as pauses");
  });

  it("Rest were pauses stops at a refusal and shows the card it got", async () => {
    api.tripEdit.mockResolvedValueOnce({ ok: true, card: card({ version: 4 }), toast: null })
      .mockResolvedValueOnce({ ok: false, status: 409, card: card({ version: 9 }), toast: "changed" });
    const ctx = await fire("tc:abcdef12:3:rp:trip");
    expect(api.tripEdit).toHaveBeenCalledTimes(2);
    expect(toastOf(ctx)).toBe("1 marked as pauses");
    expect(drawnHtml()).toContain("tc:abcdef12:9:");
  });

  it("Rename draws at once, then again with the suggestions", async () => {
    api.tripNames.mockResolvedValue(card({ suggested: ["Morning errands"] }));
    await fire("tc:abcdef12:3:rn:trip");
    expect(drawnHtml(0)).toContain("Looking for suggestions…");
    expect(drawnHtml(1)).toContain("Morning errands");
  });

  it("Edit › opens the stop's Edit screen; ◐ redraws the card", async () => {
    await fire("tc:abcdef12:3:se:s1");
    expect(drawnHtml(0)).toContain("⏱ Times");
    await fire("tc:abcdef12:3:th:trip");
    expect(drawnHtml(1)).toContain("✓ All right");
  });

  it("an answer to a stop opened from the card goes on to the next stop still asking", async () => {
    noteTripScreen(1, 7, "abcdef12", { kind: "card" });
    const after = card({ version: 4, parts: [part(), part({ id: "s2" }), ask("s3", 13), ask("s4", 14)] });
    api.tripEdit.mockResolvedValue({ ok: true, card: after, toast: "Named" });
    await fire("tc:abcdef12:3:a0:s2");
    expect(drawnHtml()).toContain("tc:abcdef12:4:se:s3");
  });

  it("a ★ default carries its place when the stop was at it", async () => {
    const c = card({ parts: [part({ id: "s1", state: "pending", defaulted: true, default: "Coffee", name: "Coffee" })] });
    api.tripCard.mockResolvedValue(c);
    api.tripEdit.mockResolvedValue({ ok: true, card: c, toast: "Named" });
    await fire("tc:abcdef12:3:a0:s1");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", expect.objectContaining({
      op: "name_stop", args: { name: "Coffee", place: "Lumen" } }));
  });

  it("a place merely nearby is not sent with the answer", async () => {
    const c = card({ parts: [part({ id: "s1", place_how: "by" })] });
    api.tripCard.mockResolvedValue(c);
    api.tripEdit.mockResolvedValue({ ok: true, card: c, toast: "Named" });
    await fire("tc:abcdef12:3:a0:s1");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", expect.objectContaining({ args: { name: "Coffee" } }));
  });
});
