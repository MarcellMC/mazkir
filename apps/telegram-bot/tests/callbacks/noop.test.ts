import { describe, it, expect, vi } from "vitest";

vi.mock("../../src/config.js", () => ({
  config: {
    botToken: "test-token",
    vaultServerUrl: "http://localhost:8000",
    vaultServerApiKey: "test-key",
    authorizedUserId: 123,
    webappUrl: "http://localhost:5173",
    logLevel: "INFO",
    vaultTimezone: "Asia/Jerusalem",
    tripCard: true,
  },
}));

vi.mock("../../src/bot-utils/send-rich.js", () => ({
  sendRich: vi.fn(),
  editRich: vi.fn(),
  richToPlainText: vi.fn(() => ""),
}));

const { Context, Api } = await import("grammy");
const { callbackHandlers } = await import("../../src/callbacks/index.js");
const { editRich } = await import("../../src/bot-utils/send-rich.js");

function ctxFor(data: string) {
  const update = {
    update_id: 1,
    callback_query: {
      id: "cbq-1",
      from: { id: 123, is_bot: false, first_name: "M" },
      chat_instance: "ci",
      data,
      message: { message_id: 7, date: 0, chat: { id: 123, type: "private" as const, first_name: "M" } },
    },
  };
  const ctx = new Context(
    update as never,
    new Api("test-token"),
    { id: 1, is_bot: true, first_name: "bot", username: "bot", can_join_groups: true,
      can_read_all_group_messages: false, supports_inline_queries: false,
      can_connect_to_business: false, has_main_web_app: false },
  );
  ctx.answerCallbackQuery = vi.fn().mockResolvedValue(true) as never;
  ctx.editMessageText = vi.fn().mockResolvedValue(true) as never;
  return ctx;
}

describe("the noop callback (a pager's `n of N` pill)", () => {
  it("is answered once, silently, and changes nothing", async () => {
    const ctx = ctxFor("noop");
    const next = vi.fn();
    await callbackHandlers.middleware()(ctx as never, next);
    expect(ctx.answerCallbackQuery).toHaveBeenCalledOnce();
    expect(ctx.answerCallbackQuery).toHaveBeenCalledWith();
    expect(ctx.editMessageText).not.toHaveBeenCalled();
    expect(editRich).not.toHaveBeenCalled();
    expect(next).not.toHaveBeenCalled();
  });
});
