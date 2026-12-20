import { describe, it, expect, vi, beforeEach } from "vitest";
import { Api, Context } from "grammy";
import type { Update, UserFromGetMe } from "grammy/types";

const cfg = vi.hoisted(() => ({ locationIngest: true, authorizedUserId: 123, tripCard: true, vaultTimezone: "Asia/Jerusalem" }));
vi.mock("../../src/config.js", () => ({ config: cfg }));

const api = vi.hoisted(() => ({
  postLocationPoint: vi.fn(), ackLocationOutbox: vi.fn(), tripCard: vi.fn(), tripMap: vi.fn(),
}));
const richMocks = vi.hoisted(() => ({
  sendRich: vi.fn(), editRich: vi.fn(), sendRichWithPhoto: vi.fn(), editRichWithPhoto: vi.fn(),
}));
vi.mock("../../src/bot-utils/send-rich.js", () => richMocks);
vi.mock("../../src/api/client.js", () => {
  class ApiError extends Error {
    constructor(readonly status: number, statusText: string) {
      super(`API error: ${status} ${statusText}`);
    }
  }
  return { api, ApiError };
});

const log = vi.hoisted(() => ({ warn: vi.fn(), info: vi.fn(), error: vi.fn() }));
vi.mock("../../src/logger.js", () => ({ logger: log }));

import { locationHandler, toLocationPoint } from "../../src/conversations/location.js";
import { ApiError } from "../../src/api/client.js";
import { resetOpenQuestions, takeOpenQuestion } from "../../src/state/open-question.js";
import { plain } from "../helpers/plain.js";

const me = { id: 1, is_bot: true, first_name: "Mazkir", username: "mazkir_bot" } as UserFromGetMe;
const chat = { id: 123, type: "private", first_name: "M" } as const;
const from = { id: 123, is_bot: false, first_name: "M" };
const LOC = { latitude: 32.0853, longitude: 34.7818, horizontal_accuracy: 12 };

async function fire(update: Omit<Update, "update_id">) {
  const ctx = new Context({ update_id: 1, ...update } as Update, new Api("test-token"), me);
  const next = vi.fn(async () => {});
  await locationHandler.middleware()(ctx, next);
  return next;
}

const edit = (location: object) => ({
  edited_message: { message_id: 7, date: 1762409000, edit_date: 1762409643, chat, from, location },
});
const msg = (extra: object) => ({ message: { message_id: 9, date: 1762409000, chat, from, ...extra } });

describe("location ingest", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    cfg.locationIngest = true;
    api.postLocationPoint.mockResolvedValue({ ok: true });
  });

  it("an edited live location posts one point stamped with edit_date and never reaches next", async () => {
    const next = await fire(edit({ ...LOC, heading: 270, live_period: 28800 }));
    expect(api.postLocationPoint).toHaveBeenCalledOnce();
    expect(api.postLocationPoint).toHaveBeenCalledWith({
      source: "telegram",
      kind: "live",
      message_id: 7,
      ts: new Date(1762409643 * 1000).toISOString(),
      lat: 32.0853,
      lng: 34.7818,
      accuracy_m: 12,
      heading: 270,
      live_period: 28800,
      chat_id: 123,
    });
    expect(next).not.toHaveBeenCalled();
  });

  it("a live share starting posts live_start and does not reach the agent", async () => {
    const next = await fire(msg({ location: { ...LOC, live_period: 900 } }));
    expect(api.postLocationPoint).toHaveBeenCalledWith(
      expect.objectContaining({ kind: "live_start", message_id: 9, live_period: 900,
        ts: new Date(1762409000 * 1000).toISOString() }),
    );
    expect(next).not.toHaveBeenCalled();
  });

  it("a one-off location posts a check_in and still reaches the agent", async () => {
    const next = await fire(msg({ location: { latitude: 32.0853, longitude: 34.7818 } }));
    expect(api.postLocationPoint).toHaveBeenCalledWith({
      source: "telegram",
      kind: "check_in",
      message_id: 9,
      ts: new Date(1762409000 * 1000).toISOString(),
      lat: 32.0853,
      lng: 34.7818,
      chat_id: 123,
    });
    expect(next).toHaveBeenCalledOnce();
  });

  it("a venue is a check_in carrying its title", async () => {
    const venueLoc = { latitude: 32.07, longitude: 34.79 };
    const next = await fire(msg({ location: venueLoc, venue: { location: venueLoc, title: "Superpharm", address: "x" } }));
    expect(api.postLocationPoint).toHaveBeenCalledWith(
      expect.objectContaining({ kind: "check_in", venue_title: "Superpharm", lat: 32.07 }),
    );
    expect(next).toHaveBeenCalledOnce();
  });

  it("a check-in whose post fails still reaches the agent and logs no coordinates", async () => {
    api.postLocationPoint.mockRejectedValue(new ApiError(404, "Not Found"));
    const next = await fire(msg({ location: { latitude: 32.0853, longitude: 34.7818 } }));
    expect(next).toHaveBeenCalledOnce();
    expect(log.warn).toHaveBeenCalledOnce();
    const [logged] = log.warn.mock.calls[0]!;
    expect(logged).toMatchObject({ event_type: "location_ingest_failed", kind: "check_in", status: 404 });
    const text = JSON.stringify(logged);
    expect(text).not.toContain("32.08");
    expect(text).not.toContain("34.78");
  });

  it("a failed live post is logged and swallowed", async () => {
    api.postLocationPoint.mockRejectedValue(new Error("ECONNREFUSED"));
    await expect(fire(edit(LOC))).resolves.toBeDefined();
    expect(log.warn).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: "location_ingest_failed", kind: "live", status: "error" }),
      "location_ingest_failed",
    );
  });

  it("with ingest off nothing is posted and every location reaches next", async () => {
    cfg.locationIngest = false;
    expect(await fire(msg({ location: { ...LOC, live_period: 900 } }))).toHaveBeenCalledOnce();
    expect(await fire(msg({ location: LOC }))).toHaveBeenCalledOnce();
    expect(await fire(edit(LOC))).toHaveBeenCalledOnce();
    expect(api.postLocationPoint).not.toHaveBeenCalled();
  });

  it("a forwarded location is not a check-in: nothing is posted and it reaches the agent", async () => {
    const venueLoc = { latitude: 41.9, longitude: 12.5 };
    const next = await fire(msg({
      location: venueLoc,
      venue: { location: venueLoc, title: "Trattoria", address: "Rome" },
      forward_origin: { type: "user", date: 1762400000, sender_user: { id: 5, is_bot: false, first_name: "Dana" } },
    }));
    expect(api.postLocationPoint).not.toHaveBeenCalled();
    expect(next).toHaveBeenCalledOnce();
  });

  it("text messages pass straight through", async () => {
    const next = await fire(msg({ text: "hello" }));
    expect(next).toHaveBeenCalledOnce();
    expect(api.postLocationPoint).not.toHaveBeenCalled();
  });
});

describe("trip messages riding back on the response", () => {
  const RECEIPT = { turn_id: "1a2b3c4d", lines: [], undo: null, open_question: null, text: "back home" };

  beforeEach(() => {
    vi.clearAllMocks();
    resetOpenQuestions();
    cfg.locationIngest = true;
    api.ackLocationOutbox.mockResolvedValue({ ok: true });
    richMocks.sendRich.mockResolvedValue({ message_id: 50 });
  });

  it("sends each notify item as a rich message, then acks it", async () => {
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [{ id: "n1", kind: "arrival", receipt: RECEIPT }] });
    await fire(edit(LOC));
    expect(richMocks.sendRich).toHaveBeenCalledOnce();
    expect(api.ackLocationOutbox).toHaveBeenCalledWith("n1");
  });

  it("does not ack an item whose send failed, and logs no coordinates", async () => {
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [{ id: "n1", kind: "question", receipt: RECEIPT }] });
    richMocks.sendRich.mockRejectedValue(new Error("Bad Request"));
    await fire(edit(LOC));
    expect(api.ackLocationOutbox).not.toHaveBeenCalled();
    expect(log.warn).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: "location_notify_failed", kind: "question" }), "location_notify_failed");
    expect(JSON.stringify(log.warn.mock.calls)).not.toContain("32.08");
  });

  it("arms the open question after sending a question", async () => {
    const q = { ...RECEIPT, open_question: "📍 What's this? [trip 1a2b3c4d · stop s1]" };
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [{ id: "n2", kind: "question", receipt: q }] });
    await fire(edit(LOC));
    expect(takeOpenQuestion(123)).toBe(q.open_question);
  });

  it("an L0 response with no notify sends nothing", async () => {
    api.postLocationPoint.mockResolvedValue({ ok: true });
    await fire(edit(LOC));
    expect(richMocks.sendRich).not.toHaveBeenCalled();
  });
});

describe("trip messages drawn as the trip card's screens, with the map", () => {
  const RECEIPT = { turn_id: "1a2b3c4d", lines: [], undo: null, open_question: null, text: "receipt" };
  const stop = (over: object = {}) => ({
    id: "s1", kind: "stop", name: "Cafe", state: "pending", start: "2026-01-05T10:00:00+02:00",
    end: "2026-01-05T11:00:00+02:00", depth: 1, guesses: ["Bakery"], places: [], open: false, ...over,
  });
  const CARD = {
    id: "1a2b3c4d", version: 3, name: "Errand run", state: "pending", left: "2026-01-05T09:30:00+02:00",
    back: "2026-01-05T12:00:00+02:00", open: false, km: 3.2, can_undo: false, has_map: true,
    parts: [stop(), stop({ id: "s2", name: null, state: "asked", start: "2026-01-05T11:10:00+02:00", end: "2026-01-05T11:40:00+02:00" })],
  };
  const item = (over: object) => ({ id: "n1", kind: "question", receipt: RECEIPT, trip_id: "1a2b3c4d", stop: "s2", ...over });
  const sentHtml = () => richMocks.sendRichWithPhoto.mock.calls[0]![1] as string;

  beforeEach(() => {
    vi.clearAllMocks();
    resetOpenQuestions();
    cfg.locationIngest = true;
    cfg.tripCard = true;
    api.ackLocationOutbox.mockResolvedValue({ ok: true });
    api.tripCard.mockResolvedValue(CARD);
    api.tripMap.mockResolvedValue(Buffer.from("png"));
    richMocks.sendRich.mockResolvedValue({ message_id: 50 });
    richMocks.sendRichWithPhoto.mockResolvedValue({ message_id: 51 });
  });

  it("a question opens on its stop's screen, led by the stop map, and arms the typed answer", async () => {
    const q = { ...RECEIPT, open_question: "📍 What's this? [trip 1a2b3c4d · stop s2]" };
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [item({ receipt: q })] });
    await fire(edit(LOC));
    expect(api.tripCard).toHaveBeenCalledWith("1a2b3c4d");
    expect(richMocks.sendRichWithPhoto).toHaveBeenCalledOnce();
    expect(sentHtml()).toContain("What did you do there?");
    expect(plain(sentHtml())).toContain("Errand run ›");                       // the breadcrumbs
    expect(api.tripMap).toHaveBeenCalledWith("1a2b3c4d", "stop", "s2", "light");
    expect(richMocks.sendRich).not.toHaveBeenCalled();
    expect(api.ackLocationOutbox).toHaveBeenCalledWith("n1");
    expect(takeOpenQuestion(123)).toBe(q.open_question);
  });

  it("the message when you are home is the trip card", async () => {
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [item({ kind: "arrival", stop: null })] });
    await fire(edit(LOC));
    expect(sentHtml()).toContain("✓ All right");
    expect(api.tripMap).toHaveBeenCalledWith("1a2b3c4d", "trip", null, "light");
    expect(api.ackLocationOutbox).toHaveBeenCalledWith("n1");
  });

  it("the typed answer is armed only when the drawn screen asks: never for a stop already named or a named trip", async () => {
    const q = { ...RECEIPT, open_question: "📍 What's this? [trip 1a2b3c4d · stop s1]" };
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [item({ receipt: q, stop: "s1" })] });   // s1 is named
    await fire(edit(LOC));
    expect(takeOpenQuestion(123)).toBeUndefined();
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [item({ id: "n2", kind: "arrival", stop: null, receipt: q })] });
    await fire(edit(LOC));
    expect(takeOpenQuestion(123)).toBeUndefined();                                 // the card names the trip
  });

  it("an unnamed trip's home card asks what it was, and arms the typed answer", async () => {
    const q = { ...RECEIPT, open_question: "Trip 09:30–12:00 — what was it? [trip 1a2b3c4d]" };
    api.tripCard.mockResolvedValue({ ...CARD, name: null, state: "asked" });
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [item({ kind: "arrival", stop: null, receipt: q })] });
    await fire(edit(LOC));
    expect(sentHtml()).toContain("What was this trip?");
    expect(takeOpenQuestion(123)).toBe(q.open_question);
  });

  it("a question about a stop no longer on the card draws the card", async () => {
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [item({ stop: "s9" })] });
    await fire(edit(LOC));
    expect(sentHtml()).toContain("✓ All right");
    expect(sentHtml()).not.toContain("What did you do there?");
  });

  it("when the card cannot be had, the receipt goes instead, and the log has no coordinates", async () => {
    api.tripCard.mockRejectedValue(new ApiError(500, "boom"));
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [item({})] });
    await fire(edit(LOC));
    expect(richMocks.sendRichWithPhoto).not.toHaveBeenCalled();
    expect(richMocks.sendRich).toHaveBeenCalledOnce();
    expect(api.ackLocationOutbox).toHaveBeenCalledWith("n1");
    expect(log.warn).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: "location_notify_card_failed" }), "location_notify_card_failed");
    expect(JSON.stringify(log.warn.mock.calls)).not.toContain("32.08");
  });

  it("a notice, and anything with the trip card off, is the receipt", async () => {
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [item({ kind: "notice", trip_id: null, stop: null })] });
    await fire(edit(LOC));
    cfg.tripCard = false;
    api.postLocationPoint.mockResolvedValue({ ok: true, notify: [item({ id: "n2" })] });
    await fire(edit(LOC));
    expect(api.tripCard).not.toHaveBeenCalled();
    expect(richMocks.sendRich).toHaveBeenCalledTimes(2);
  });
});

describe("toLocationPoint", () => {
  it("falls back to the message date when an edit has no edit_date", () => {
    const p = toLocationPoint({ message_id: 7, date: 1762409000, chat, location: LOC } as any, "live");
    expect(p.ts).toBe(new Date(1762409000 * 1000).toISOString());
  });
});
