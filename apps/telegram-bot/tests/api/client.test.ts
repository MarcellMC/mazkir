import { describe, it, expect, vi, beforeEach } from "vitest";

// Mock config before importing client
vi.mock("../../src/config.js", () => ({
  config: {
    vaultServerUrl: "http://localhost:8000",
    vaultServerApiKey: "test-key",
  },
}));

const { createApiClient } = await import("../../src/api/client.js");

describe("ApiClient", () => {
  let api: ReturnType<typeof createApiClient>;

  beforeEach(() => {
    api = createApiClient("http://localhost:8000", "test-key");
    vi.restoreAllMocks();
  });

  it("getDaily fetches /daily", async () => {
    const mockResponse = {
      date: "2026-03-02",
      day_of_week: "Monday",
      tokens_earned: 10,
      tokens_total: 100,
      habits: [],
      calendar_events: [],
    };
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(mockResponse), { status: 200 })
    );

    const result = await api.getDaily();
    expect(result).toEqual(mockResponse);
    expect(fetch).toHaveBeenCalledWith(
      "http://localhost:8000/daily",
      expect.objectContaining({
        headers: expect.objectContaining({
          "X-API-Key": "test-key",
        }),
      })
    );
  });

  it("getDaily fetches /daily?date= when a date is given", async () => {
    const mockResponse = {
      date: "2026-03-02",
      day_of_week: "Monday",
      tokens_earned: 10,
      tokens_total: 100,
      habits: [],
      calendar_events: [],
    };
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(mockResponse), { status: 200 })
    );

    const result = await api.getDaily("2026-03-02");
    expect(result).toEqual(mockResponse);
    expect(fetch).toHaveBeenCalledWith(
      "http://localhost:8000/daily?date=2026-03-02",
      expect.objectContaining({
        headers: expect.objectContaining({
          "X-API-Key": "test-key",
        }),
      })
    );
  });

  it("completeTask sends PATCH with completed: true", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ success: true }), { status: 200 })
    );

    await api.completeTask("buy-milk");
    expect(fetch).toHaveBeenCalledWith(
      "http://localhost:8000/tasks/buy-milk",
      expect.objectContaining({
        method: "PATCH",
        body: JSON.stringify({ completed: true }),
      })
    );
  });

  it("sendMessage sends enriched payload with attachments", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({ intent: "GENERAL_CHAT", response: "Got the photo!" }),
        { status: 200 },
      ),
    );

    await api.sendMessage({
      text: "Dog walk",
      chat_id: 123,
      attachments: [
        { type: "location", latitude: 32.08, longitude: 34.78 },
      ],
      reply_to: { text: "previous msg", from: "assistant" as const },
    });

    expect(fetch).toHaveBeenCalledWith(
      "http://localhost:8000/message",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          text: "Dog walk",
          chat_id: 123,
          attachments: [
            { type: "location", latitude: 32.08, longitude: 34.78 },
          ],
          reply_to: { text: "previous msg", from: "assistant" },
        }),
      }),
    );
  });

  it("throws on non-2xx response", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("Not found", { status: 404 })
    );

    await expect(api.getDaily()).rejects.toThrow("404");
  });

  it("receiptAction posts the tap and returns the new receipt", async () => {
    const body = { receipt: { turn_id: "t0000beef", lines: [], undo: null, open_question: null, text: "" }, toast: "Done" };
    const spy = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(body), { status: 200 }));
    const result = await api.receiptAction("t0000beef", "0", "ok");
    expect(result.toast).toBe("Done");
    expect(spy.mock.calls[0][0]).toBe("http://localhost:8000/fast/receipts/t0000beef/0/ok");
    expect(spy.mock.calls[0][1]?.method).toBe("POST");
  });

  it("receiptAction rejects with an ApiError carrying the status", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 404, statusText: "Not Found" }));
    const err = await api.receiptAction("t1", "0", "ok").catch((e) => e);
    expect(err.status).toBe(404);
    expect(err.message).toBe("API error: 404 Not Found");
  });

  it("tripTap posts the line and action", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ receipt: null, toast: "ok", open_question: null }), { status: 200 }));
    await api.tripTap("1a2b3c4d", "s1", "a0");
    const [url, init] = (fetch as any).mock.calls[0];
    expect(url).toBe("http://localhost:8000/locations/trips/1a2b3c4d/tap");
    expect(JSON.parse(init.body)).toEqual({ line: "s1", action: "a0" });
  });

  it("ackLocationOutbox posts to the item", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    await api.ackLocationOutbox("n1");
    expect((fetch as any).mock.calls[0][0]).toBe("http://localhost:8000/locations/outbox/n1/ack");
  });

  describe("trip card", () => {
    const card = { id: "t1", version: 2, parts: [] };
    it("tripCard and tripsOn hit the right paths", async () => {
      const f = vi.spyOn(globalThis, "fetch").mockImplementation(async () => new Response(JSON.stringify({ trips: [] })));
      await api.tripCard("t 1");
      expect(f.mock.calls[0]![0]).toBe("http://localhost:8000/locations/trips/t%201/card");
      await api.tripsOn("2026-01-02");
      expect(f.mock.calls[1]![0]).toBe("http://localhost:8000/locations/trips?date=2026-01-02");
    });
    it("tripEdit posts the body and returns ok", async () => {
      const f = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ card, toast: "done" })));
      const r = await api.tripEdit("t1", { version: 2, op: "approve", part: "trip" });
      expect(f.mock.calls[0]![0]).toBe("http://localhost:8000/locations/trips/t1/edit");
      expect(JSON.parse((f.mock.calls[0]![1] as RequestInit).body as string)).toEqual({ version: 2, op: "approve", part: "trip" });
      expect(r).toEqual({ ok: true, card, toast: "done" });
    });
    it("tripEdit returns a 409 body instead of throwing", async () => {
      vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ card, toast: "stale" }), { status: 409 }));
      expect(await api.tripEdit("t1", { version: 1, op: "dismiss" })).toEqual({ ok: false, status: 409, card, toast: "stale" });
    });
    it("tripEdit returns a 409 with a null card", async () => {
      vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ card: null, toast: "gone" }), { status: 409 }));
      expect(await api.tripEdit("t1", { version: 1, op: "undo" })).toEqual({ ok: false, status: 409, card: null, toast: "gone" });
    });
    it("tripEdit keeps the toast of a 404 refusal", async () => {
      vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ card, toast: "no such part" }), { status: 404 }));
      expect(await api.tripEdit("t1", { version: 1, op: "undo" })).toEqual({ ok: false, status: 404, card, toast: "no such part" });
    });
    it("tripEdit throws ApiError when the body has no toast or is not JSON", async () => {
      vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("boom", { status: 500 }));
      await expect(api.tripEdit("t1", { version: 1, op: "undo" })).rejects.toMatchObject({ status: 500 });
      vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 503 }));
      await expect(api.tripEdit("t1", { version: 1, op: "undo" })).rejects.toMatchObject({ status: 503 });
    });
    it("tripMap returns bytes, null on 404, and builds the query", async () => {
      const f = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(new Uint8Array([9, 8])));
      const b = await api.tripMap("t1", "stop", "s1", "dark");
      expect(Array.from(b!)).toEqual([9, 8]);
      expect(f.mock.calls[0]![0]).toBe("http://localhost:8000/locations/trips/t1/map.png?view=stop&theme=dark&stop=s1");
      f.mockResolvedValue(new Response("", { status: 404 }));
      expect(await api.tripMap("t1", "trip", null, "light")).toBeNull();
    });
  });

  it("config.tripCard is true unless TRIP_CARD=off (on by default since 2026-12-10)", async () => {
    const saved = { t: process.env.TELEGRAM_BOT_TOKEN, u: process.env.AUTHORIZED_USER_ID, c: process.env.TRIP_CARD };
    vi.resetModules(); vi.doUnmock("../../src/config.js");
    process.env.TELEGRAM_BOT_TOKEN = "x"; process.env.AUTHORIZED_USER_ID = "1";
    delete process.env.TRIP_CARD;
    expect((await import("../../src/config.js")).config.tripCard).toBe(true);
    vi.resetModules(); process.env.TRIP_CARD = "off";
    expect((await import("../../src/config.js")).config.tripCard).toBe(false);
    for (const [k, v] of [["TELEGRAM_BOT_TOKEN", saved.t], ["AUTHORIZED_USER_ID", saved.u], ["TRIP_CARD", saved.c]] as const) {
      if (v === undefined) delete process.env[k]; else process.env[k] = v;
    }
  });
});
