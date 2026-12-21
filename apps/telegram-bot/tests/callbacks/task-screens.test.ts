import { describe, it, expect, vi, beforeEach } from "vitest";
import type { TaskBoard } from "@mazkir/shared-types";

vi.mock("../../src/config.js", () => ({
  config: {
    botToken: "test-token",
    vaultServerUrl: "http://localhost:8000",
    vaultServerApiKey: "test-key",
    authorizedUserId: 123,
    webappUrl: "http://localhost:5173",
    logLevel: "INFO",
    vaultTimezone: "Asia/Jerusalem",
  },
}));

vi.mock("../../src/api/client.js", async () => {
  const { ApiError } = await vi.importActual<typeof import("../../src/api/client.js")>("../../src/api/client.js");
  return {
    ApiError,
    api: {
      taskBoard: vi.fn(), getTask: vi.fn(), decideTask: vi.fn(), undoTask: vi.fn(),
      restoreTask: vi.fn(), taskLink: vi.fn(), completeTask: vi.fn(),
    },
  };
});

vi.mock("../../src/bot-utils/send-rich.js", () => ({
  sendRich: vi.fn(),
  editRich: vi.fn(),
  richToPlainText: vi.fn(() => ""),
}));

const { Context, Api } = await import("grammy");
const { callbackHandlers } = await import("../../src/callbacks/index.js");
const { api, ApiError } = await import("../../src/api/client.js");
const { editRich } = await import("../../src/bot-utils/send-rich.js");

const BOARD: TaskBoard = {
  today: "2026-12-21",
  coming_up: [],
  needs_decision: [{
    name: "File taxes", slug: "File taxes", priority: 4, due: "2026-11-19", reason: "overdue",
    kind: "overdue", days: 32, repeating: false, task: true,
  }],
  by_priority: [{
    name: "Pay rent", slug: "Pay rent", priority: 3, due: "2026-12-31", reason: null,
    kind: "other", days: null, repeating: false, task: true,
  }],
  repeating: [],
  done_today: [],
  dropped: [{ name: "Old idea", slug: "Old idea", priority: 3 }],
};

const DETAIL = {
  name: "File taxes", slug: "File taxes", status: "active", priority: 4, due_date: "2026-11-19",
  path: "20-cards/activities/File taxes.md", content: "See [[Tax forms]].", state: null,
  links: [{ target: "Tax forms", label: "Tax forms" }],
};

let chatId = 1000;

function ctxFor(data: string, chat = chatId) {
  const update = {
    update_id: 1,
    callback_query: {
      id: "cbq-1",
      from: { id: 123, is_bot: false, first_name: "M" },
      chat_instance: "ci",
      data,
      message: { message_id: 7, date: 0, chat: { id: chat, type: "private" as const, first_name: "M" } },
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

async function tap(data: string, chat = chatId) {
  const ctx = ctxFor(data, chat);
  await callbackHandlers.middleware()(ctx as never, async () => {});
  return ctx;
}

const lastHtml = () => {
  const calls = vi.mocked(editRich).mock.calls;
  return ((calls[calls.length - 1]?.[1] as { html?: string } | undefined)?.html ?? "").replace(/[‎⁨⁩]/g, "");
};
const toast = (ctx: { answerCallbackQuery: unknown }) =>
  (vi.mocked(ctx.answerCallbackQuery as () => void).mock.calls[0] as unknown[] | undefined)?.[0];

beforeEach(() => {
  chatId += 1; // a fresh chat per test: the undo memory is per chat
  for (const fn of Object.values(api)) vi.mocked(fn as () => unknown).mockReset();
  vi.mocked(api.taskBoard).mockResolvedValue(BOARD);
  vi.mocked(api.getTask).mockResolvedValue(DETAIL as never);
  vi.mocked(editRich).mockReset();
});

describe("the /tasks taps (tb:…)", () => {
  it("undo banner after done, and undo posts the remembered action", async () => {
    vi.mocked(api.decideTask).mockResolvedValue({
      ok: true, name: "File taxes", toast: "✓ File taxes done (+5 tokens)", undo: { action: "done", prev_due: "2026-11-19" },
    });
    const done = await tap("tb:d:File taxes");
    expect(api.decideTask).toHaveBeenCalledWith("File taxes", { action: "done" });
    expect(toast(done)).toEqual({ text: "✓ File taxes done (+5 tokens)" });
    expect(lastHtml()).toContain("<sub>✓ Done: File taxes</sub>");
    expect(lastHtml()).toContain('data="tb:u:l">↶ Undo');
    // The cross-view keyboard rides along on every redraw.
    expect(vi.mocked(editRich).mock.calls[0]![2]).toHaveProperty("reply_markup");

    vi.mocked(api.undoTask).mockResolvedValue({ ok: true, toast: "↶ Undone" });
    const undo = await tap("tb:u:l");
    expect(api.undoTask).toHaveBeenCalledWith("File taxes", { action: "done", prev_due: "2026-11-19" });
    expect(toast(undo)).toEqual({ text: "↶ Undone" });
    expect(lastHtml()).not.toContain("↶ Undo");

    // One level: nothing is left to undo.
    const again = await tap("tb:u:l");
    expect(toast(again)).toEqual({ text: "Nothing to undo." });
    expect(api.undoTask).toHaveBeenCalledTimes(1);
  });

  it("✕ drops, and the undo memory is per chat", async () => {
    vi.mocked(api.decideTask).mockResolvedValue({
      ok: true, name: "File taxes", toast: "Dropped — ↶ Undo to bring it back", undo: { action: "drop" },
    });
    await tap("tb:x:File taxes");
    expect(api.decideTask).toHaveBeenCalledWith("File taxes", { action: "drop" });
    expect(lastHtml()).toContain("<sub>✕ Dropped: File taxes</sub>");

    const elsewhere = await tap("tb:u:l", chatId + 500);
    expect(toast(elsewhere)).toEqual({ text: "Nothing to undo." });

    vi.mocked(api.undoTask).mockResolvedValue({ ok: true, toast: "↶ Undone" });
    await tap("tb:u:o");
    expect(api.undoTask).toHaveBeenCalledWith("File taxes", { action: "drop" });
    // From the task screen, the task screen is redrawn.
    expect(api.getTask).toHaveBeenCalledWith("File taxes");
    expect(lastHtml()).toContain("<b>File taxes</b>");
  });

  it("the undo is forgotten after 10 minutes", async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(api.decideTask).mockResolvedValue({ ok: true, name: "File taxes", toast: "t", undo: { action: "drop" } });
      await tap("tb:x:File taxes");
      vi.advanceTimersByTime(10 * 60 * 1000 + 1);
      const ctx = await tap("tb:u:l");
      expect(toast(ctx)).toEqual({ text: "Nothing to undo." });
    } finally {
      vi.useRealTimers();
    }
  });

  it("dropped row ↶ calls restore", async () => {
    vi.mocked(api.restoreTask).mockResolvedValue({ ok: true, toast: "↶ Back" });
    const ctx = await tap("tb:r:Old idea");
    expect(api.restoreTask).toHaveBeenCalledWith("Old idea");
    expect(toast(ctx)).toEqual({ text: "↶ Back" });
    expect(lastHtml()).toContain("<h2>Tasks</h2>");
  });

  it("link button opens the note screen with Back to task", async () => {
    vi.mocked(api.taskLink).mockResolvedValue({ name: "Tax forms", content: "Form 106." });
    await tap("tb:k:0:File taxes");
    expect(api.taskLink).toHaveBeenCalledWith("File taxes", 0);
    const h = lastHtml();
    expect(h).toContain("<b>Tax forms</b>");
    expect(h).toContain('data="tb:o:File taxes">‹ File taxes');
    expect(h).toContain('data="tb:l">‹ Tasks');
  });

  it("a note that cannot be found toasts and keeps the screen", async () => {
    vi.mocked(api.taskLink).mockRejectedValue(new ApiError(404, "Not Found"));
    const ctx = await tap("tb:k:0:File taxes");
    expect(toast(ctx)).toEqual({ text: "Note not found" });
    expect(editRich).not.toHaveBeenCalled();
  });

  it("› opens the task screen", async () => {
    await tap("tb:o:File taxes");
    expect(api.getTask).toHaveBeenCalledWith("File taxes");
    expect(lastHtml()).toContain("<b>File taxes</b>");
    expect(lastHtml()).toContain('data="tb:k:0:File taxes">Tax forms ›');
  });

  it("a 404 from the server means gone: toast and redraw the list", async () => {
    vi.mocked(api.decideTask).mockRejectedValue(new ApiError(404, "Not Found"));
    const ctx = await tap("tb:d:File taxes");
    expect(toast(ctx)).toEqual({ text: "That task is gone." });
    expect(lastHtml()).toContain("<h2>Tasks</h2>");

    vi.mocked(api.getTask).mockRejectedValue(new ApiError(404, "Not Found"));
    const open = await tap("tb:o:File taxes");
    expect(toast(open)).toEqual({ text: "That task is gone." });
    expect(lastHtml()).toContain("<h2>Tasks</h2>");
  });

  it("a task no longer on the board is gone too", async () => {
    const ctx = await tap("tb:o:Nope");
    expect(toast(ctx)).toEqual({ text: "That task is gone." });
    expect(api.getTask).not.toHaveBeenCalled();
    expect(lastHtml()).toContain("<h2>Tasks</h2>");
  });

  it("⟲ redraws the list", async () => {
    await tap("tb:l");
    expect(api.taskBoard).toHaveBeenCalled();
    expect(lastHtml()).toContain("NEEDS A DECISION");
  });
});

describe("the legacy task callbacks", () => {
  it("task:view and nav:tasks redraw the new list", async () => {
    await tap("task:view:file-taxes");
    expect(lastHtml()).toContain("NEEDS A DECISION");
    vi.mocked(editRich).mockReset();
    await tap("nav:tasks");
    expect(lastHtml()).toContain("NEEDS A DECISION");
  });

  it("task:done completes the task, then redraws the new list", async () => {
    vi.mocked(api.completeTask).mockResolvedValue({});
    await tap("task:done:file-taxes");
    expect(api.completeTask).toHaveBeenCalledWith("file-taxes");
    expect(lastHtml()).toContain("NEEDS A DECISION");
  });
});
