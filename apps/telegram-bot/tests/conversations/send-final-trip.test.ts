// With the trip card on, a typed answer that changed a trip redraws the screen
// that asked, instead of sending the old-style trip receipt under the reply and
// leaving that screen stale (owner, 2026-12-14).
import { describe, it, expect, vi, beforeEach } from "vitest";
import type { TripCard } from "@mazkir/shared-types";

vi.mock("../../src/config.js", () => ({
  config: { botToken: "t", vaultServerUrl: "http://localhost:8000", vaultServerApiKey: "k",
            authorizedUserId: 1, webappUrl: "", logLevel: "INFO", streamResponses: false,
            vaultTimezone: "Asia/Jerusalem", tripCard: true },
}));
const api = vi.hoisted(() => ({
  sendMessage: vi.fn(), sendConfirmation: vi.fn(), tripCard: vi.fn(), tripMap: vi.fn(),
  getDaily: vi.fn(), tripsOn: vi.fn(),
}));
vi.mock("../../src/api/client.js", () => {
  class ApiError extends Error {
    constructor(readonly status: number) { super(`API error: ${status}`); }
  }
  return { api, ApiError, streamMessage: vi.fn() };
});

const { sendFinal } = await import("../../src/conversations/message.js");
const { noteTripScreen, screenFor, resetTripScreens } = await import("../../src/state/trip-screens.js");

const TRIP = "abcdef1234567890";
const CARD: TripCard = {
  id: TRIP, version: 5, name: "Errand run", state: "approved",
  left: "2026-01-05T09:30:00+02:00", back: "2026-01-05T12:00:00+02:00", open: false, km: 1,
  can_undo: false, has_map: false, parts: [],
};
const DAY = {
  date: "2026-01-05", tokens_today: 0, tokens_total: 0, blocks: [], gaps: [], incomplete: [], todos: [], notes: [],
  coverage: { covered_minutes: 0, unaccounted_minutes: 0, elapsed_minutes: 1440, confirmed_minutes: 0, pending_minutes: 0 },
};
const tripReceipt = { turn_id: TRIP, lines: [{ id: 0, glyph: "✓", when: null, text: "Errand run", buttons: [] }],
  undo: null, open_question: null, text: "" };

function ctx() {
  return {
    chat: { id: 1 },
    replyWithRichMessage: vi.fn().mockResolvedValue({ message_id: 42 }),
    reply: vi.fn(),
    api: { editMessageText: vi.fn().mockResolvedValue(true) },
  } as any;
}
const turn = { response: "Named it Bakery.", trip_receipts: [tripReceipt] } as any;

describe("a typed answer that changed a trip", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetTripScreens();
    api.tripCard.mockResolvedValue(CARD);
    api.getDaily.mockResolvedValue(DAY);
    api.tripsOn.mockResolvedValue({ date: "2026-01-05", trips: [CARD] });
  });

  it("redraws the /day the question was asked over, in that message", async () => {
    noteTripScreen(1, 7, "abcdef12", { kind: "day", date: "2026-01-05" });
    const c = ctx();
    await sendFinal(c, 1, turn, false);
    expect(c.replyWithRichMessage).toHaveBeenCalledOnce();              // the reply only
    expect(c.replyWithRichMessage.mock.calls[0][0]).toEqual({ markdown: "Named it Bakery." });
    expect(api.getDaily).toHaveBeenCalledWith("2026-01-05");
    expect(c.api.editMessageText.mock.calls[0].slice(0, 2)).toEqual([1, 7]);
  });

  it("redraws the card in place when the question was asked from the card", async () => {
    noteTripScreen(1, 7, "abcdef12", { kind: "card" });
    const c = ctx();
    await sendFinal(c, 1, turn, false);
    expect(c.replyWithRichMessage).toHaveBeenCalledOnce();
    const [chat, msg, body] = c.api.editMessageText.mock.calls[0];
    expect([chat, msg]).toEqual([1, 7]);
    expect(JSON.stringify(body)).toContain("Errand run");
  });

  it("with no screen of that trip, sends its card rather than the old receipt", async () => {
    const c = ctx();
    await sendFinal(c, 1, turn, false);
    expect(c.replyWithRichMessage).toHaveBeenCalledTimes(2);
    const card = JSON.stringify(c.replyWithRichMessage.mock.calls[1][0]);
    expect(card).toContain("Errand run");
    expect(card).not.toContain("trip:");                               // not the receipt's buttons
    expect(screenFor(1, TRIP)?.messageId).toBe(42);
  });

  it("falls back to the old receipt when the card cannot be had", async () => {
    api.tripCard.mockRejectedValue(new Error("down"));
    const c = ctx();
    await sendFinal(c, 1, turn, false);
    expect(c.replyWithRichMessage).toHaveBeenCalledTimes(2);
    expect(c.replyWithRichMessage.mock.calls[1][0].html).toContain("<table>");
  });
});
