import { describe, it, expect, vi, beforeEach } from "vitest";
import type { TripCard } from "@mazkir/shared-types";

vi.mock("../../src/config.js", () => ({
  config: {
    botToken: "t", vaultServerUrl: "http://localhost:8000", vaultServerApiKey: "",
    authorizedUserId: 123, webappUrl: "", logLevel: "INFO", vaultTimezone: "Asia/Jerusalem",
    streamResponses: true, locationIngest: false, tripCard: true,
  },
}));
const api = vi.hoisted(() => ({
  tripCard: vi.fn(), tripsOn: vi.fn(), tripEdit: vi.fn(), getDaily: vi.fn(),
}));
vi.mock("../../src/api/client.js", () => {
  class ApiError extends Error {
    constructor(readonly status: number, statusText: string) { super(`API error: ${status} ${statusText}`); }
  }
  return { api, ApiError };
});
const rich = vi.hoisted(() => ({ editRich: vi.fn(), sendRich: vi.fn(), richToPlainText: vi.fn(() => "") }));
vi.mock("../../src/bot-utils/send-rich.js", () => rich);

import { tripDayHandlers } from "../../src/callbacks/trip-day.js";
import { ApiError } from "../../src/api/client.js";

const CARD: TripCard = {
  id: "abcdef12", version: 5, name: "Errand run", state: "approved",
  left: "2026-01-05T09:30:00+02:00", back: "2026-01-05T12:00:00+02:00", open: false, km: 1,
  can_undo: false, has_map: false, parts: [],
};
const DAY = {
  date: "2026-01-05", tokens_today: 0, tokens_total: 0, blocks: [], gaps: [], incomplete: [], todos: [], notes: [],
  coverage: { covered_minutes: 0, unaccounted_minutes: 0, elapsed_minutes: 1440, confirmed_minutes: 0, pending_minutes: 0 },
};

async function fire(data: string) {
  const ctx: any = {
    callbackQuery: { data }, chat: { id: 1 }, update: { callback_query: { data } },
    answerCallbackQuery: vi.fn(), editMessageText: vi.fn(),
  };
  await tripDayHandlers.middleware()(ctx, vi.fn(async () => {}));
  return ctx;
}

describe("td: taps in /day", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.getDaily.mockResolvedValue(DAY);
    api.tripsOn.mockResolvedValue({ date: "2026-01-05", trips: [CARD] });
  });

  it("applies the edit like the card and redraws /day for the trip's day in place", async () => {
    api.tripEdit.mockResolvedValue({ ok: true, card: CARD, toast: "✓ Trip confirmed" });
    const ctx = await fire("td:abcdef12:4:ok:trip");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", { version: 4, op: "approve", part: "trip" });
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "✓ Trip confirmed" });
    expect(api.getDaily).toHaveBeenCalledWith("2026-01-05");
    expect(rich.editRich).toHaveBeenCalledOnce();
    expect(rich.sendRich).not.toHaveBeenCalled();
  });

  it("a refused tap toasts and still redraws the current day", async () => {
    api.tripEdit.mockResolvedValue({ ok: false, status: 409, card: CARD, toast: "That trip changed; here it is now" });
    const ctx = await fire("td:abcdef12:4:no:p0");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "That trip changed; here it is now" });
    expect(rich.editRich).toHaveBeenCalledOnce();
  });

  it("a gone trip toasts and leaves the message alone", async () => {
    api.tripEdit.mockRejectedValue(new ApiError(404, "Not Found"));
    const ctx = await fire("td:abcdef12:4:ok:trip");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "That trip is gone" });
    expect(rich.editRich).not.toHaveBeenCalled();
  });

  it("does not take tc: taps", async () => {
    const ctx = await fire("tc:abcdef12:4:ok:trip");
    expect(ctx.answerCallbackQuery).not.toHaveBeenCalled();
  });
});
