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
const rich = vi.hoisted(() => ({
  editRich: vi.fn(), sendRich: vi.fn(), richToPlainText: vi.fn(() => ""),
  editRichWithPhoto: vi.fn(), sendRichWithPhoto: vi.fn(),
}));
vi.mock("../../src/bot-utils/send-rich.js", () => rich);

import { tripDayHandlers } from "../../src/callbacks/trip-day.js";
import { ApiError } from "../../src/api/client.js";
import { noteOpenQuestion, takeOpenQuestion, resetOpenQuestions } from "../../src/state/open-question.js";
import { originOf, resetTripScreens } from "../../src/state/trip-screens.js";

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
    rich.editRichWithPhoto.mockReset();
    resetOpenQuestions();
    api.getDaily.mockResolvedValue(DAY);
    api.tripsOn.mockResolvedValue({ date: "2026-01-05", trips: [CARD] });
  });

  it("applies the edit like the card and redraws the VIEWED date in place", async () => {
    api.tripEdit.mockResolvedValue({ ok: true, card: CARD, toast: "✓ Trip confirmed" });
    const ctx = await fire("td:abcdef12:4:ok:trip:2026-01-06");
    expect(api.tripEdit).toHaveBeenCalledWith("abcdef12", { version: 4, op: "approve", part: "trip" });
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "✓ Trip confirmed" });
    expect(api.getDaily).toHaveBeenCalledWith("2026-01-06");
    expect(rich.editRich).toHaveBeenCalledOnce();
    expect(rich.sendRich).not.toHaveBeenCalled();
  });

  it("a refused tap toasts and still redraws the viewed day", async () => {
    api.tripEdit.mockResolvedValue({ ok: false, status: 409, card: CARD, toast: "That trip changed; here it is now" });
    const ctx = await fire("td:abcdef12:4:no:p0:2026-01-05");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "That trip changed; here it is now" });
    expect(api.getDaily).toHaveBeenCalledWith("2026-01-05");
    expect(rich.editRich).toHaveBeenCalledOnce();
  });

  it("a gone trip toasts and still redraws the viewed day", async () => {
    api.tripEdit.mockRejectedValue(new ApiError(404, "Not Found"));
    const ctx = await fire("td:abcdef12:4:ok:trip:2026-01-05");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "That trip is gone" });
    expect(api.getDaily).toHaveBeenCalledWith("2026-01-05");
    expect(rich.editRich).toHaveBeenCalledOnce();
  });

  it("a part's ✎ draws the stop screen over /day in the same message (owner, 2026-12-09)", async () => {
    const stop = {
      id: "s1", kind: "stop", name: "Cafe", state: "pending",
      start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T11:00:00+02:00",
      depth: 1, guesses: [], places: [], open: false,
    };
    api.tripCard.mockResolvedValue({ ...CARD, version: 4, state: "pending", parts: [stop] });
    const ctx = await fire("td:abcdef12:4:ed:p0:2026-01-05");
    expect(rich.editRichWithPhoto).toHaveBeenCalledOnce();
    expect(rich.editRichWithPhoto.mock.calls[0]![1]).toContain("Cafe");
    expect(rich.editRichWithPhoto.mock.calls[0]![1]).toContain('data="day:2026-01-05"');   // the way back
    expect(rich.sendRichWithPhoto).not.toHaveBeenCalled();
    expect(rich.editRich).not.toHaveBeenCalled();
    expect(api.tripEdit).not.toHaveBeenCalled();
    expect(ctx.answerCallbackQuery).toHaveBeenCalled();
  });

  it("a part's name tap draws the name screen in the same message", async () => {
    const stop = {
      id: "s1", kind: "stop", name: null, state: "asked",
      start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T11:00:00+02:00",
      depth: 1, guesses: ["Bakery"], places: [], open: false,
    };
    api.tripCard.mockResolvedValue({ ...CARD, version: 4, state: "pending", parts: [stop] });
    await fire("td:abcdef12:4:nm:p0:2026-01-05");
    expect(rich.editRichWithPhoto).toHaveBeenCalledOnce();
    expect(rich.editRichWithPhoto.mock.calls[0]![1]).toContain("Bakery");
  });

  const STOP = {
    id: "s1", kind: "stop", name: "Cafe", state: "pending",
    start: "2026-01-05T10:00:00+02:00", end: "2026-01-05T11:00:00+02:00",
    depth: 1, guesses: [], places: [], open: false,
  };

  it("a part's ✎ keeps the pending open question across the redraw, as tc: does", async () => {
    api.tripCard.mockResolvedValue({ ...CARD, version: 4, state: "pending", parts: [STOP] });
    // The real edit clears the hint (bot.ts dropPerMessageHints); the stub does the same.
    rich.editRichWithPhoto.mockImplementation(async () => { takeOpenQuestion(1); });
    noteOpenQuestion(1, "held");
    await fire("td:abcdef12:4:ed:p0:2026-01-05");
    expect(rich.editRichWithPhoto).toHaveBeenCalledOnce();
    expect(takeOpenQuestion(1)).toBe("held");
  });

  it("a failed draw answers the tap once, with the error toast", async () => {
    api.tripCard.mockResolvedValue({ ...CARD, version: 4, state: "pending", parts: [STOP] });
    rich.editRichWithPhoto.mockRejectedValue(new Error("telegram said no"));
    noteOpenQuestion(1, "held");
    const ctx = await fire("td:abcdef12:4:ed:p0:2026-01-05");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledOnce();
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "❌ That didn't work." });
    expect(takeOpenQuestion(1)).toBe("held");
  });

  it("a failed fetch answers the tap once", async () => {
    api.tripCard.mockRejectedValue(new ApiError(404, "Not Found"));
    const ctx = await fire("td:abcdef12:4:ed:p0:2026-01-05");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledOnce();
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "That trip is gone" });
  });

  it("an edit the server answers with no toast answers the tap with none", async () => {
    api.tripEdit.mockResolvedValue({ ok: true, card: CARD, toast: null });
    const ctx = await fire("td:abcdef12:4:ok:trip:2026-01-05");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledOnce();
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith(undefined);
  });

  it("does not take tc: taps", async () => {
    const ctx = await fire("tc:abcdef12:4:ok:trip");
    expect(ctx.answerCallbackQuery).not.toHaveBeenCalled();
  });
});


describe("a stop opened over /day", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetTripScreens();
    api.tripCard.mockResolvedValue({ ...CARD, parts: [{
      id: "s1", kind: "stop", name: null, state: "asked", start: "2026-01-05T10:00:00+02:00",
      end: "2026-01-05T10:20:00+02:00", depth: 1, guesses: [], places: [], open: false,
    }] });
  });

  it("remembers that /day as where to go back to", async () => {
    const ctx: any = {
      callbackQuery: { data: "td:abcdef12:5:ed:p0:2026-01-05", message: { message_id: 7, chat: { id: 1 } } },
      chat: { id: 1 }, update: { callback_query: { data: "td:abcdef12:5:ed:p0:2026-01-05" } },
      answerCallbackQuery: vi.fn(), editMessageText: vi.fn(),
    };
    await tripDayHandlers.middleware()(ctx, vi.fn(async () => {}));
    expect(originOf(1, 7)).toEqual({ kind: "day", date: "2026-01-05" });
  });
});
