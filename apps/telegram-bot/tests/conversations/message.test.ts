import { describe, it, expect, vi, beforeEach } from "vitest";

vi.mock("../../src/config.js", () => ({
  config: {
    botToken: "test-token",
    vaultServerUrl: "http://localhost:8000",
    vaultServerApiKey: "test-key",
    authorizedUserId: 123,
    webappUrl: "http://localhost:5173",
    logLevel: "INFO",
  },
}));

vi.mock("../../src/api/client.js", () => ({
  api: {
    sendMessage: vi.fn(),
    sendConfirmation: vi.fn(),
  },
}));

// Test the extraction helpers (exported for testing)
const { buildMessagePayload } = await import(
  "../../src/conversations/message.js"
);

describe("buildMessagePayload", () => {
  it("builds payload from plain text message", () => {
    const msg = {
      text: "hello",
      caption: undefined,
      photo: undefined,
      location: undefined,
      venue: undefined,
      reply_to_message: undefined,
      forward_origin: undefined,
    } as any;

    const payload = buildMessagePayload(msg, 123);
    expect(payload.text).toBe("hello");
    expect(payload.chat_id).toBe(123);
    expect(payload.attachments).toBeUndefined();
    expect(payload.reply_to).toBeUndefined();
  });

  it("extracts location attachment", () => {
    const msg = {
      text: undefined,
      caption: undefined,
      photo: undefined,
      location: { latitude: 32.08, longitude: 34.78 },
      venue: undefined,
      reply_to_message: undefined,
      forward_origin: undefined,
    } as any;

    const payload = buildMessagePayload(msg, 123);
    expect(payload.attachments).toHaveLength(1);
    expect(payload.attachments![0]).toEqual({
      type: "location",
      latitude: 32.08,
      longitude: 34.78,
    });
  });

  it("extracts venue attachment with title", () => {
    const msg = {
      text: undefined,
      caption: undefined,
      photo: undefined,
      location: undefined,
      venue: {
        location: { latitude: 32.08, longitude: 34.78 },
        title: "Coffee Shop",
      },
      reply_to_message: undefined,
      forward_origin: undefined,
    } as any;

    const payload = buildMessagePayload(msg, 123);
    expect(payload.attachments).toHaveLength(1);
    expect(payload.attachments![0]).toEqual({
      type: "location",
      latitude: 32.08,
      longitude: 34.78,
      title: "Coffee Shop",
    });
  });

  it("extracts reply context from bot message", () => {
    const msg = {
      text: "yes do it",
      caption: undefined,
      photo: undefined,
      location: undefined,
      venue: undefined,
      reply_to_message: {
        text: "Should I create this task?",
        from: { is_bot: true },
      },
      forward_origin: undefined,
    } as any;

    const payload = buildMessagePayload(msg, 123);
    expect(payload.reply_to).toEqual({
      text: "Should I create this task?",
      from: "assistant",
    });
  });

  it("sends a gap question's interval as data with the answer (2026-12-18)", () => {
    const msg = {
      text: "Sleep",
      caption: undefined,
      venue: undefined,
      reply_to_message: {
        text: "04:35–14:06 on 2026-12-18 is unaccounted — what was it?",
        from: { is_bot: true },
      },
      forward_origin: undefined,
    } as any;

    const payload = buildMessagePayload(msg, 123);
    expect(payload.reply_to?.gap).toEqual({
      start: "2026-12-18T04:35:00",
      end: "2026-12-18T14:06:00",
    });
  });

  it("sends it for a typed answer to the held question too", async () => {
    const { noteOpenQuestion } = await import("../../src/state/open-question.js");
    noteOpenQuestion(124, "22:00–23:30 on 2026-12-19 is unaccounted — what was it?");
    const msg = {
      text: "Bar hopping", caption: undefined, venue: undefined,
      reply_to_message: undefined, forward_origin: undefined,
    } as any;

    const payload = buildMessagePayload(msg, 124);
    expect(payload.reply_to?.gap).toEqual({
      start: "2026-12-19T22:00:00",
      end: "2026-12-19T23:30:00",
    });
  });

  it("extracts reply context from user message", () => {
    const msg = {
      text: "what about this?",
      caption: undefined,
      photo: undefined,
      location: undefined,
      venue: undefined,
      reply_to_message: {
        text: "I went for a run",
        from: { is_bot: false },
      },
      forward_origin: undefined,
    } as any;

    const payload = buildMessagePayload(msg, 123);
    expect(payload.reply_to).toEqual({
      text: "I went for a run",
      from: "user",
    });
  });

  it("extracts forward context from user forward", () => {
    const msg = {
      text: "Check this out",
      caption: undefined,
      photo: undefined,
      location: undefined,
      venue: undefined,
      reply_to_message: undefined,
      forward_origin: {
        type: "user",
        sender_user: { first_name: "Alice" },
        date: 1709568000,
      },
    } as any;

    const payload = buildMessagePayload(msg, 123);
    expect(payload.forwarded_from).toEqual({
      from_name: "Alice",
      text: "Check this out",
      date: expect.any(String),
    });
  });

  it("uses caption when text is absent (photo message)", () => {
    const msg = {
      text: undefined,
      caption: "Dog walk photo",
      photo: [
        { file_id: "small", width: 90, height: 90, file_size: 1000 },
        { file_id: "large", width: 800, height: 600, file_size: 50000 },
      ],
      location: undefined,
      venue: undefined,
      reply_to_message: undefined,
      forward_origin: undefined,
    } as any;

    const payload = buildMessagePayload(msg, 123);
    expect(payload.text).toBe("Dog walk photo");
  });

  it("carries Telegram's message id, so a repeat is answered once", () => {
    const msg = { message_id: 42, text: "hi", caption: undefined, photo: undefined, location: undefined,
                  venue: undefined, reply_to_message: undefined, forward_origin: undefined } as any;
    expect(buildMessagePayload(msg, 123).message_id).toBe(42);
  });
});

const { api } = await import("../../src/api/client.js");
const { messageHandler } = await import("../../src/conversations/message.js");

describe("document attachments", () => {
  function makeDocCtx(document: Record<string, unknown>, caption?: string) {
    const msg = {
      message_id: 1,
      date: 1749500000,
      chat: { id: 123, type: "private" },
      document,
      caption,
    };
    return {
      update: { update_id: 1, message: msg },
      message: msg,
      chat: msg.chat,
      me: { id: 42, is_bot: true, username: "test_bot" },
      replyWithChatAction: vi.fn(),
      reply: vi.fn().mockResolvedValue({ message_id: 2 }),
      api: { editMessageText: vi.fn() },
    } as any;
  }

  beforeEach(() => {
    vi.mocked(api.sendMessage).mockReset().mockResolvedValue({
      intent: "GENERAL_CHAT",
      response: "ok",
    } as any);
  });

  it("downloads an image document and forwards it as a photo attachment", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        json: async () => ({ ok: true, result: { file_path: "documents/file_1.jpg" } }),
      })
      .mockResolvedValueOnce({
        ok: true,
        arrayBuffer: async () => new TextEncoder().encode("img-bytes").buffer,
      });
    vi.stubGlobal("fetch", fetchMock);

    const ctx = makeDocCtx({
      file_id: "doc-file-id",
      file_name: "IMG_1234.jpg",
      mime_type: "image/jpeg",
    });
    await messageHandler.middleware()(ctx, async () => {});

    expect(api.sendMessage).toHaveBeenCalledTimes(1);
    const payload = vi.mocked(api.sendMessage).mock.calls[0]![0] as any;
    expect(payload.attachments).toHaveLength(1);
    expect(payload.attachments[0]).toMatchObject({
      type: "photo",
      filename: "IMG_1234.jpg",
      mime_type: "image/jpeg",
    });
    expect(payload.attachments[0].data).toBe(
      Buffer.from("img-bytes").toString("base64"),
    );
    vi.unstubAllGlobals();
  });

  it("skips non-image documents with a note in the text", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const ctx = makeDocCtx({
      file_id: "doc-file-id",
      file_name: "report.pdf",
      mime_type: "application/pdf",
    });
    await messageHandler.middleware()(ctx, async () => {});

    expect(fetchMock).not.toHaveBeenCalled();
    const payload = vi.mocked(api.sendMessage).mock.calls[0]![0] as any;
    expect(payload.attachments).toBeUndefined();
    expect(payload.text).toContain("[Unsupported file attachment: report.pdf]");
    vi.unstubAllGlobals();
  });
});

describe("answering the bot's own question without a Telegram reply", () => {
  // The reported bug. The bot's gap prompt is a plain ctx.reply and never
  // passes through POST /message, so on 2026-09-12 17:56 "Bar hopping"
  // reached the agent as two words with no interval (the server logged
  // has_reply_to: false) and it asked for times the bot had just named.
  const QUESTION =
    "15:00–17:30 on 2026-09-12 is unaccounted — what was it?";

  beforeEach(async () => {
    const { resetOpenQuestions } = await import("../../src/state/open-question.js");
    resetOpenQuestions();
  });

  it("carries the question as reply context", async () => {
    const { noteOpenQuestion } = await import("../../src/state/open-question.js");
    noteOpenQuestion(123, QUESTION);

    const payload = buildMessagePayload({ text: "Bar hopping" } as never, 123);

    expect(payload.reply_to).toEqual({
      text: QUESTION,
      from: "assistant",
      gap: { start: "2026-09-12T15:00:00", end: "2026-09-12T17:30:00" },
    });
  });

  it("consumes it, so it cannot ride along on the next message too", async () => {
    const { noteOpenQuestion } = await import("../../src/state/open-question.js");
    noteOpenQuestion(123, QUESTION);

    buildMessagePayload({ text: "Bar hopping" } as never, 123);
    const second = buildMessagePayload({ text: "what's my balance?" } as never, 123);

    expect(second.reply_to).toBeUndefined();
  });

  it("prefers a real reply and drops the pending question", async () => {
    const { noteOpenQuestion, takeOpenQuestion } = await import(
      "../../src/state/open-question.js"
    );
    noteOpenQuestion(123, QUESTION);

    const payload = buildMessagePayload({
      text: "Bar hopping",
      reply_to_message: { text: "something else entirely", from: { is_bot: true } },
    } as never, 123);

    // The explicit reply wins...
    expect(payload.reply_to).toEqual({
      text: "something else entirely", from: "assistant",
    });
    // ...and the question the user did not answer is gone, rather than
    // waiting to attach itself to whatever comes next.
    expect(takeOpenQuestion(123)).toBeUndefined();
  });

  it("adds nothing when the bot has asked nothing", () => {
    const payload = buildMessagePayload({ text: "Bar hopping" } as never, 123);

    expect(payload.reply_to).toBeUndefined();
  });
});

describe("the hints survive the handler's own typing indicator", () => {
  // Written after the fix above failed in production while its unit tests
  // passed. `buildMessagePayload` tested in isolation never sees the typing
  // indicator, and the typing indicator is what destroyed the hint — so the
  // ordering has to be asserted at the handler, with the transformer wired in
  // as it is live.
  it("reads the open question even though typing fires first", async () => {
    const { noteOpenQuestion } = await import("../../src/state/open-question.js");
    const { dropPerMessageHints } = await import("../../src/bot.js");
    const QUESTION = "15:00–17:30 on 2026-09-12 is unaccounted — what was it?";

    (api.sendMessage as any).mockResolvedValue({
      intent: "log", response: "ok", awaiting_confirmation: false,
    });
    noteOpenQuestion(123, QUESTION);

    const msg = {
      message_id: 1,
      date: 1749500000,
      chat: { id: 123, type: "private" },
      text: "Bar hopping",
    };
    const ctx: any = {
      update: { update_id: 1, message: msg },
      message: msg,
      chat: msg.chat,
      me: { id: 42, is_bot: true, username: "test_bot" },
      // The real ctx routes this through bot.api, and so through the
      // transformer. Reproduce that, or the test cannot see the bug.
      replyWithChatAction: async () => {
        await dropPerMessageHints(
          async () => ({ ok: true, result: {} }) as any,
          "sendChatAction",
          { chat_id: 123, action: "typing" } as never,
          undefined,
        );
      },
      reply: vi.fn().mockResolvedValue({ message_id: 2 }),
      api: { editMessageText: vi.fn() },
    };

    await messageHandler.middleware()(ctx, async () => {});

    const payload = (api.sendMessage as any).mock.calls.at(-1)?.[0];
    expect(payload?.reply_to).toEqual({
      text: QUESTION,
      from: "assistant",
      gap: { start: "2026-09-12T15:00:00", end: "2026-09-12T17:30:00" },
    });
  });
});

describe("payload provenance on the span", () => {
  // What Phoenix could not tell me on 2026-09-12: whether the turn carried
  // any reply context, and if so whose. All three cases are distinguishable
  // now, because "none while a question was pending" is the failure and it
  // has to be visible as a value rather than as a missing key.
  let attrs: Record<string, unknown>;

  beforeEach(async () => {
    const { resetOpenQuestions } = await import("../../src/state/open-question.js");
    const { resetSelectedDates } = await import("../../src/state/selected-date.js");
    resetOpenQuestions();
    resetSelectedDates();
    attrs = {};
    const otel = await import("@opentelemetry/api");
    vi.spyOn(otel.trace, "getActiveSpan").mockReturnValue({
      setAttribute: (k: string, v: unknown) => { attrs[k] = v; return undefined as never; },
    } as never);
  });

  it("marks a real Telegram reply as such", () => {
    buildMessagePayload({
      text: "Bar hopping",
      reply_to_message: { text: "what was it?", from: { is_bot: true } },
    } as never, 123);

    expect(attrs["mazkir.payload.reply_to_source"]).toBe("telegram");
  });

  it("marks the bot's own question as open_question", async () => {
    const { noteOpenQuestion } = await import("../../src/state/open-question.js");
    noteOpenQuestion(123, "15:00–17:30 — what was it?");

    buildMessagePayload({ text: "Bar hopping" } as never, 123);

    expect(attrs["mazkir.payload.reply_to_source"]).toBe("open_question");
  });

  it("records none, and an empty date, when the turn carried nothing", () => {
    buildMessagePayload({ text: "Bar hopping" } as never, 123);

    // This is the 20:03 turn as it would now appear in a trace — the failure
    // is a value you can filter on, not an absence you have to infer.
    expect(attrs["mazkir.payload.reply_to_source"]).toBe("none");
    expect(attrs["mazkir.payload.selected_date"]).toBe("");
    expect(attrs["mazkir.payload.attachment_count"]).toBe(0);
  });

  it("carries the selected date when the day view is on screen", async () => {
    const { setSelectedDate, noteDayView } = await import(
      "../../src/state/selected-date.js"
    );
    setSelectedDate(123, "2026-09-12");
    noteDayView(123);

    buildMessagePayload({ text: "what did I do" } as never, 123);

    expect(attrs["mazkir.payload.selected_date"]).toBe("2026-09-12");
  });
});

describe("replying to a rich message", () => {
  // 2026-09-15 00:28: "Record it between 23:45 and 23:55 instead", sent as a
  // Telegram reply to the agent's rich "🫧 Washing machine started at 23:55"
  // answer, reached the server with no context (`reply_to_source: "none"` on
  // telegram.update), and the agent asked which block was meant.
  const richAnswer = {
    message_id: 41,
    date: 1757800000,
    chat: { id: 123, type: "private" },
    from: { id: 42, is_bot: true, first_name: "Mazkir" },
    rich_message: { blocks: [{ type: "paragraph", text: [
      "🫧 ", { type: "bold", text: "Washing machine" }, " started at 23:55.",
    ] }] },
  };

  beforeEach(async () => {
    const { resetOpenQuestions } = await import("../../src/state/open-question.js");
    resetOpenQuestions();
  });

  it("carries the rich message's text as reply context", () => {
    const payload = buildMessagePayload({
      text: "Record it between 23:45 and 23:55 instead",
      reply_to_message: richAnswer,
    } as never, 123);

    expect(payload.reply_to).toEqual({
      text: "🫧 Washing machine started at 23:55.",
      from: "assistant",
    });
  });

  it("marks it as a real Telegram reply on the span", async () => {
    const attrs: Record<string, unknown> = {};
    const otel = await import("@opentelemetry/api");
    vi.spyOn(otel.trace, "getActiveSpan").mockReturnValue({
      setAttribute: (k: string, v: unknown) => { attrs[k] = v; return undefined as never; },
    } as never);

    buildMessagePayload({ text: "move it", reply_to_message: richAnswer } as never, 123);

    expect(attrs["mazkir.payload.reply_to_source"]).toBe("telegram");
  });

  it("does not consume a pending bot question when the user replied explicitly", async () => {
    const { noteOpenQuestion, takeOpenQuestion } = await import(
      "../../src/state/open-question.js"
    );
    noteOpenQuestion(123, "15:00–17:30 — what was it?");

    const payload = buildMessagePayload({ text: "move it", reply_to_message: richAnswer } as never, 123);

    // The explicit reply wins, and the held question is dropped rather than
    // left to attach itself to a later message.
    expect(payload.reply_to?.text).toBe("🫧 Washing machine started at 23:55.");
    expect(takeOpenQuestion(123)).toBeUndefined();
  });
});

describe("a receipt's question survives the turn's own sends", () => {
  // Every send but a chat action clears the open question (bot.ts). The
  // receipt is a send, so a question armed before it would be gone by the
  // time the user answered — it has to be armed after every send.
  const QUESTION = "A match · no time given. Reply with one.";

  beforeEach(async () => {
    const { resetOpenQuestions } = await import("../../src/state/open-question.js");
    resetOpenQuestions();
  });

  it("arms the question after the receipt and the reply are sent", async () => {
    const { takeOpenQuestion } = await import("../../src/state/open-question.js");
    const { dropPerMessageHints } = await import("../../src/bot.js");

    (api.sendMessage as any).mockResolvedValue({
      response: "GQA shares keys", route: "mixed", awaiting_confirmation: false,
      receipt: {
        turn_id: "t0000beef", undo: null, open_question: QUESTION, text: "? A match",
        lines: [{ id: 0, glyph: "?", when: "", text: "A match", detail: null, sync: null,
                  reason: "no time given", status: "question", buttons: [] }],
      },
    });

    const throughTransformer = (method: string) => async (..._args: unknown[]) => {
      await dropPerMessageHints(
        async () => ({ ok: true, result: { message_id: 9 } }) as any,
        method as never,
        { chat_id: 123 } as never,
        undefined,
      );
      return { message_id: 9 };
    };
    const msg = { message_id: 7, date: 1749500000, chat: { id: 123, type: "private" }, text: "watched a match" };
    const ctx: any = {
      update: { update_id: 1, message: msg },
      message: msg,
      chat: msg.chat,
      me: { id: 42, is_bot: true, username: "test_bot" },
      replyWithChatAction: throughTransformer("sendChatAction"),
      replyWithRichMessage: vi.fn(throughTransformer("sendRichMessage")),
      reply: vi.fn(throughTransformer("sendMessage")),
      api: { editMessageText: vi.fn() },
    };

    await messageHandler.middleware()(ctx, async () => {});

    expect(ctx.replyWithRichMessage).toHaveBeenCalledTimes(2);   // receipt, then reply
    expect((api.sendMessage as any).mock.calls.at(-1)?.[0].message_id).toBe(7);
    expect(takeOpenQuestion(123)).toBe(QUESTION);
  });
});


describe("an unsaved nudge travels with the next message", () => {
  const DRAFT = { date: "2026-11-13", eventId: "evt_1", name: "Dog walk", start: "07:25", end: "08:10" };

  beforeEach(async () => {
    // The provenance block above spies on getActiveSpan with a span that has
    // no recordException; a handler-level test here must see the real one.
    vi.restoreAllMocks();
    const { resetOpenQuestions } = await import("../../src/state/open-question.js");
    const { resetNudgeDrafts } = await import("../../src/state/nudge-draft.js");
    resetOpenQuestions();
    resetNudgeDrafts();
  });

  it("text after a nudge carries the draft as reply context", async () => {
    const { noteNudgeDraft } = await import("../../src/state/nudge-draft.js");
    noteNudgeDraft(123, DRAFT);
    const payload = buildMessagePayload({ text: "that was a run" } as never, 123);
    expect(payload.reply_to?.from).toBe("assistant");
    expect(payload.reply_to?.text).toContain('Unsaved time edit on block "Dog walk"');
  });

  it("an explicit reply keeps its text and gains the draft", async () => {
    const { noteNudgeDraft } = await import("../../src/state/nudge-draft.js");
    noteNudgeDraft(123, DRAFT);
    const payload = buildMessagePayload({
      text: "run", reply_to_message: { text: "Dog walk 07:20–08:00", from: { is_bot: true } },
    } as never, 123);
    expect(payload.reply_to?.text.startsWith("Dog walk 07:20–08:00\n\nUnsaved time edit")).toBe(true);
  });

  it("an open question and a draft travel together", async () => {
    const { noteNudgeDraft } = await import("../../src/state/nudge-draft.js");
    const { noteOpenQuestion } = await import("../../src/state/open-question.js");
    noteNudgeDraft(123, DRAFT);
    noteOpenQuestion(123, "What's this? [trip 1a2b3c4d · stop s1]");
    const payload = buildMessagePayload({ text: "sauna" } as never, 123);
    expect(payload.reply_to?.text).toContain("[trip 1a2b3c4d · stop s1]");
    expect(payload.reply_to?.text).toContain("Unsaved time edit");
  });

  it("the typing indicator does not drop the draft", async () => {
    const { noteNudgeDraft } = await import("../../src/state/nudge-draft.js");
    const { dropPerMessageHints } = await import("../../src/bot.js");
    (api.sendMessage as any).mockResolvedValue({ intent: "log", response: "ok", awaiting_confirmation: false });
    noteNudgeDraft(123, DRAFT);
    // A fresh message id: the handler answers a repeated one from the first turn.
    const msg = { message_id: 4242, date: 1749500000, chat: { id: 123, type: "private" }, text: "that was a run" };
    const ctx: any = {
      update: { update_id: 1, message: msg }, message: msg, chat: msg.chat,
      me: { id: 42, is_bot: true, username: "test_bot" },
      replyWithChatAction: async () => {
        await dropPerMessageHints(async () => ({ ok: true, result: {} }) as any, "sendChatAction",
          { chat_id: 123, action: "typing" } as never, undefined);
      },
      reply: vi.fn().mockResolvedValue({ message_id: 2 }),
      api: { editMessageText: vi.fn() },
    };
    await messageHandler.middleware()(ctx, async () => {});
    const payload = (api.sendMessage as any).mock.calls.at(-1)?.[0];
    expect(payload?.reply_to?.text).toContain("Unsaved time edit");
  });
});

describe("replying to a block's edit view", () => {
  // 2026-11-15 03:03: "Set block name to 'Chaser bar'", replying to the edit
  // view of the 14th's half of the stay, renamed a block on the 15th instead —
  // the server only had the name to go on and searched today.
  const editView = {
    message_id: 77,
    date: 1763168000,
    chat: { id: 123, type: "private" },
    from: { id: 42, is_bot: true, first_name: "Mazkir" },
    rich_message: { blocks: [
      { type: "heading", size: 2, text: "Went to Chaser bar" },
      { type: "paragraph", text: "23:57 – 23:59 · 2m · manual" },
      { type: "buttons", align: "center", buttons: [
        { type: "callback", text: "✓ save", callback_data: "adjsave:2026-11-14:evt_fbc9e6e1:0:0" },
        { type: "callback", text: "← back", callback_data: "day:2026-11-14" },
      ] },
    ] },
  };

  it("names the block and its day, so the agent edits that one", () => {
    const payload = buildMessagePayload(
      { text: "Rename to Chaser bar", reply_to_message: editView } as never, 123,
    );
    expect(payload.reply_to?.text).toContain("Went to Chaser bar");
    expect(payload.reply_to?.text).toContain("event_id evt_fbc9e6e1");
    expect(payload.reply_to?.text).toContain("2026-11-14");
    expect(payload.selected_date).toBe("2026-11-14");
  });

  it("adds nothing to a reply to any other rich message", () => {
    const payload = buildMessagePayload({
      text: "ok",
      reply_to_message: { ...editView, rich_message: { blocks: [
        { type: "paragraph", text: "Hello" },
        { type: "buttons", buttons: [{ type: "callback", text: "x", callback_data: "day:2026-11-14" }] },
      ] } },
    } as never, 123);
    expect(payload.reply_to?.text).toBe("Hello");
    expect(payload.selected_date).toBeUndefined();
  });
});
