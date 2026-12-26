import { describe, it, expect, vi, beforeEach } from "vitest";

const api = vi.hoisted(() => ({ tagQuestionAction: vi.fn() }));
vi.mock("../../src/api/client.js", () => {
  class ApiError extends Error {
    constructor(readonly status: number, statusText: string) {
      super(`API error: ${status} ${statusText}`);
    }
  }
  return { api, ApiError };
});
const richMocks = vi.hoisted(() => ({ editRich: vi.fn(), sendRich: vi.fn() }));
vi.mock("../../src/bot-utils/send-rich.js", () => richMocks);

import { tagQuestionHandlers, sendTagQuestions } from "../../src/callbacks/tag-question.js";
import { ApiError } from "../../src/api/client.js";
import { noteOpenQuestion, takeOpenQuestion, resetOpenQuestions } from "../../src/state/open-question.js";

async function fire(data: string) {
  const ctx: any = {
    callbackQuery: { data }, chat: { id: 1 }, update: { callback_query: { data } },
    answerCallbackQuery: vi.fn(), editMessageText: vi.fn(),
  };
  const next = vi.fn(async () => {});
  await tagQuestionHandlers.middleware()(ctx, next);
  ctx.next = next;
  return ctx;
}

const asked = { id: "0a1b2c3d", kind: "new", tag: "pianoo", closest: "piano", settled: null };
const plain = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/[‎⁨⁩]/g, "").replace(/\s+/g, " ").trim();

describe("tag question taps", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetOpenQuestions();
  });

  it("taps call the route and redraw", async () => {
    api.tagQuestionAction.mockResolvedValue({ toast: "Now #piano", line: null, question: { ...asked, settled: "swap" } });
    const ctx = await fire("tq:0a1b2c3d:s");
    expect(api.tagQuestionAction).toHaveBeenCalledWith("0a1b2c3d", "swap");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "Now #piano" });
    expect(richMocks.editRich).toHaveBeenCalledOnce();
    expect(plain(richMocks.editRich.mock.calls[0][1].html)).toBe("#piano");

    api.tagQuestionAction.mockResolvedValue({ toast: "added", line: null, question: { ...asked, settled: "add" } });
    await fire("tq:0a1b2c3d:a");
    expect(api.tagQuestionAction).toHaveBeenLastCalledWith("0a1b2c3d", "add");
    expect(plain(richMocks.editRich.mock.calls[1][1].html)).toBe("✓ #pianoo added");

    api.tagQuestionAction.mockResolvedValue({ toast: "Removed", line: null, question: { ...asked, settled: "remove" } });
    await fire("tq:0a1b2c3d:x");
    expect(api.tagQuestionAction).toHaveBeenLastCalledWith("0a1b2c3d", "remove");
    expect(plain(richMocks.editRich.mock.calls[2][1].html)).toBe("✕");
  });

  it("a line the server keeps open is drawn again with its buttons", async () => {
    const open = { ...asked, closest: null };
    api.tagQuestionAction.mockResolvedValue({ toast: "No listed tag to swap to", line: open, question: open });
    await fire("tq:0a1b2c3d:s");
    expect(richMocks.editRich.mock.calls[0][1].html).toContain('data="tq:0a1b2c3d:a"');
  });

  it("a double tap draws what was settled, not what was tapped", async () => {
    api.tagQuestionAction.mockResolvedValue({ toast: "Already settled", line: null, question: { ...asked, settled: "add" } });
    await fire("tq:0a1b2c3d:x");
    expect(plain(richMocks.editRich.mock.calls[0][1].html)).toBe("✓ #pianoo added");
  });

  it("404 toasts gone", async () => {
    api.tagQuestionAction.mockRejectedValue(new ApiError(404, "Not Found"));
    const ctx = await fire("tq:0a1b2c3d:a");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "That question is gone." });
    expect(richMocks.editRich).not.toHaveBeenCalled();
  });

  it("any other failure says it failed", async () => {
    api.tagQuestionAction.mockRejectedValue(new Error("API error: 500"));
    const ctx = await fire("tq:0a1b2c3d:a");
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith({ text: "❌ That didn't work." });
  });

  it("the redraw keeps the question the bot is waiting on", async () => {
    noteOpenQuestion(1, "Which one?");
    richMocks.editRich.mockImplementation(async () => { takeOpenQuestion(1); });
    api.tagQuestionAction.mockResolvedValue({ toast: "ok", line: null, question: { ...asked, settled: "add" } });
    await fire("tq:0a1b2c3d:a");
    expect(takeOpenQuestion(1)).toBe("Which one?");
  });

  it("other data falls through", async () => {
    const ctx = await fire("tq:nothex00:a");
    expect(api.tagQuestionAction).not.toHaveBeenCalled();
    expect(ctx.next).toHaveBeenCalled();
  });

  it("each question is its own message; one that fails does not stop the rest", async () => {
    richMocks.sendRich.mockRejectedValueOnce(new Error("Bad Request"));
    const ctx: any = {};
    await sendTagQuestions(ctx, [
      { id: "0a1b2c3d", kind: "new", tag: "a", closest: null, refs: [] },
      { id: "0a1b2c3e", kind: "propose", tag: "b", closest: null, refs: [] },
    ]);
    expect(richMocks.sendRich).toHaveBeenCalledTimes(2);
    expect(richMocks.sendRich.mock.calls[1][1].html).toContain("tag this");
  });
});
