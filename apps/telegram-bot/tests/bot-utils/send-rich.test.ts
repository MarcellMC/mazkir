import { describe, it, expect, vi, beforeEach } from "vitest";
import { sendRich, richToPlainText } from "../../src/bot-utils/send-rich.js";

function fakeCtx() {
  return {
    replyWithRichMessage: vi.fn().mockResolvedValue({ message_id: 1 }),
    reply: vi.fn().mockResolvedValue({ message_id: 2 }),
  };
}

describe("richToPlainText", () => {
  it("strips html tags and decodes basic entities", () => {
    expect(richToPlainText({ html: "<h2>Tokens</h2><b>42</b> &amp; up" }))
      .toBe("Tokens 42 & up");
  });
  it("returns markdown text as-is", () => {
    expect(richToPlainText({ markdown: "## Hi\n- a" })).toContain("Hi");
  });
});

describe("sendRich", () => {
  it("sends the rich message when the API succeeds", async () => {
    const ctx = fakeCtx();
    await sendRich(ctx as any, { html: "<b>hi</b>" });
    expect(ctx.replyWithRichMessage).toHaveBeenCalledOnce();
    expect(ctx.reply).not.toHaveBeenCalled();
  });
  it("falls back to plain text when the rich send throws", async () => {
    const ctx = fakeCtx();
    ctx.replyWithRichMessage.mockRejectedValueOnce(new Error("bad block"));
    await sendRich(ctx as any, { html: "<h2>T</h2>a &amp; b" });
    expect(ctx.reply).toHaveBeenCalledOnce();
    expect(ctx.reply.mock.calls[0][0]).toBe("T a & b");
  });
});

describe("sendRich fallback", () => {
  it("keeps reply_markup when the rich payload is rejected", async () => {
    const ctx = fakeCtx();
    ctx.replyWithRichMessage.mockRejectedValueOnce(new Error("rich rejected"));
    const extra = {
      reply_markup: { inline_keyboard: [[{ text: "Autonomous", callback_data: "x" }]] },
    };

    await sendRich(ctx as any, { markdown: "pick a lane" }, extra);

    expect(ctx.reply).toHaveBeenCalledOnce();
    expect(ctx.reply.mock.calls[0][1]).toEqual(extra);
  });

  it("still sends the text when there is no extra", async () => {
    const ctx = fakeCtx();
    ctx.replyWithRichMessage.mockRejectedValueOnce(new Error("rich rejected"));

    await sendRich(ctx as any, { markdown: "hello" });

    expect(ctx.reply).toHaveBeenCalledOnce();
    expect(ctx.reply.mock.calls[0][0]).toContain("hello");
  });
});

describe("editRich", () => {
  it("edits the message in place with rich content", async () => {
    const editMessageText = vi.fn().mockResolvedValue(true);
    const ctx = { editMessageText } as never;
    const { editRich } = await import("../../src/bot-utils/send-rich.js");
    await editRich(ctx, { html: "<p>hi</p>" });
    expect(editMessageText).toHaveBeenCalledWith({ html: "<p>hi</p>" });
  });

  it("falls back to plain text when the rich payload is rejected", async () => {
    const editMessageText = vi.fn()
      .mockRejectedValueOnce(new Error("rich rejected"))
      .mockResolvedValue(true);
    const ctx = { editMessageText } as never;
    const { editRich } = await import("../../src/bot-utils/send-rich.js");
    await editRich(ctx, { html: "<p>hi &amp; bye</p>" });
    expect(editMessageText).toHaveBeenLastCalledWith("hi & bye");
  });

  it("treats an unchanged message as success, not a failed payload", async () => {
    // Re-tapping the highlighted day sends identical content. Telegram rejects
    // that, and routing it through the fallback would replace the rich message
    // with plain text — permanently removing the in-body navigation buttons.
    const err = Object.assign(new Error("Bad Request: message is not modified"), {
      description: "Bad Request: message is not modified",
    });
    const editMessageText = vi.fn().mockRejectedValueOnce(err);
    const ctx = { editMessageText } as never;
    const { editRich } = await import("../../src/bot-utils/send-rich.js");
    await editRich(ctx, { html: "<p>same</p>" });
    expect(editMessageText).toHaveBeenCalledTimes(1);  // no fallback attempt
  });

  it("still degrades to plain text on a genuine rejection", async () => {
    const editMessageText = vi.fn()
      .mockRejectedValueOnce(Object.assign(new Error("Bad Request: can't parse entities"), {
        description: "Bad Request: can't parse entities",
      }))
      .mockResolvedValue(true);
    const ctx = { editMessageText } as never;
    const { editRich } = await import("../../src/bot-utils/send-rich.js");
    await editRich(ctx, { html: "<p>hi &amp; bye</p>" });
    expect(editMessageText).toHaveBeenLastCalledWith("hi & bye");
  });

  it("passes extra (e.g. reply_markup) through on the success path", async () => {
    const editMessageText = vi.fn().mockResolvedValue(true);
    const ctx = { editMessageText } as never;
    const { editRich } = await import("../../src/bot-utils/send-rich.js");
    const extra = { reply_markup: { inline_keyboard: [[{ text: "Tasks", callback_data: "nav:tasks" }]] } };

    await editRich(ctx, { html: "<p>hi</p>" }, extra);

    expect(editMessageText).toHaveBeenCalledWith({ html: "<p>hi</p>" }, extra);
  });

  it("passes extra through on the plain-text fallback too", async () => {
    // Same reasoning as sendRich's fallback: dropping `extra` here would
    // strip the keyboard from the degraded message, leaving a prompt the
    // user cannot answer.
    const editMessageText = vi.fn()
      .mockRejectedValueOnce(Object.assign(new Error("Bad Request: can't parse entities"), {
        description: "Bad Request: can't parse entities",
      }))
      .mockResolvedValue(true);
    const ctx = { editMessageText } as never;
    const { editRich } = await import("../../src/bot-utils/send-rich.js");
    const extra = { reply_markup: { inline_keyboard: [[{ text: "Tasks", callback_data: "nav:tasks" }]] } };

    await editRich(ctx, { html: "<p>hi &amp; bye</p>" }, extra);

    expect(editMessageText).toHaveBeenLastCalledWith("hi & bye", extra);
  });
});

describe("sendRich's return value", () => {
  it("is the message it sent, so a caller can edit it later", async () => {
    const ctx = { replyWithRichMessage: vi.fn().mockResolvedValue({ message_id: 77 }), reply: vi.fn() };
    const sent = await sendRich(ctx as any, { html: "<b>hi</b>" });
    expect(sent?.message_id).toBe(77);
  });
  it("is the plain-text message when the rich one was refused", async () => {
    const ctx = {
      replyWithRichMessage: vi.fn().mockRejectedValue(new Error("bad")),
      reply: vi.fn().mockResolvedValue({ message_id: 78 }),
    };
    const sent = await sendRich(ctx as any, { html: "<b>hi</b>" });
    expect(sent?.message_id).toBe(78);
  });
});

import { InputFile } from "grammy";
import { sendRichWithPhoto, editRichWithPhoto, photoFileId } from "../../src/bot-utils/send-rich.js";
import { getMapFileId, setMapFileId, resetMapFileIds } from "../../src/state/map-file-ids.js";

const sentWithPhoto = (id: string) => ({
  message_id: 5,
  rich_message: { blocks: [{ type: "photo", photo: [{ file_id: "small" }, { file_id: id }] }] },
});

describe("rich messages with a map", () => {
  beforeEach(() => resetMapFileIds());
  const bytes = new Uint8Array([1, 2, 3]);

  it("uploads on a cache miss, then stores the largest file_id", async () => {
    const ctx = { ...fakeCtx(), editMessageText: vi.fn() };
    ctx.replyWithRichMessage.mockResolvedValueOnce(sentWithPhoto("BIG"));
    await sendRichWithPhoto(ctx as any, "<b>x</b>", { key: "k1", bytes });
    const msg = ctx.replyWithRichMessage.mock.calls[0][0];
    expect(msg.html).toBe('<img src="tg://photo?id=map"/><b>x</b>');
    expect(msg.media[0].id).toBe("map");
    expect(msg.media[0].media.type).toBe("photo");
    expect(msg.media[0].media.media).toBeInstanceOf(InputFile);
    expect(getMapFileId("k1")).toBe("BIG");
  });

  it("sends the cached file_id and no upload", async () => {
    setMapFileId("k2", "CACHED");
    const ctx = fakeCtx();
    await sendRichWithPhoto(ctx as any, "x", { key: "k2" });
    expect(ctx.replyWithRichMessage.mock.calls[0][0].media[0].media).toEqual({ type: "photo", media: "CACHED" });
  });

  it("sends no image when there is neither id nor bytes", async () => {
    const ctx = fakeCtx();
    await sendRichWithPhoto(ctx as any, "x", { key: "k3" });
    expect(ctx.replyWithRichMessage.mock.calls[0][0]).toEqual({ html: "x" });
  });

  it("falls back to plain text and forgets the id when rejected", async () => {
    setMapFileId("k4", "OLD");
    const ctx = fakeCtx();
    ctx.replyWithRichMessage.mockRejectedValueOnce(new Error("bad"));
    await sendRichWithPhoto(ctx as any, "<b>hi</b>", { key: "k4" });
    // retried once as rich, no image, buttons intact
    expect(ctx.replyWithRichMessage).toHaveBeenCalledTimes(2);
    expect(ctx.replyWithRichMessage.mock.calls[1][0]).toEqual({ html: "<b>hi</b>" });
    expect(ctx.reply).not.toHaveBeenCalled();
    expect(getMapFileId("k4")).toBeUndefined();
  });

  it("send: plain text only when the image-free retry fails too, extra kept", async () => {
    setMapFileId("k6", "OLD");
    const ctx = fakeCtx();
    ctx.replyWithRichMessage.mockRejectedValue(new Error("bad"));
    const extra = { reply_markup: { x: 1 } };
    await sendRichWithPhoto(ctx as any, "<b>hi</b>", { key: "k6" }, extra);
    expect(ctx.replyWithRichMessage.mock.calls[1][1]).toEqual(extra);
    expect(ctx.reply.mock.calls[0][0]).toBe("hi");
    expect(ctx.reply.mock.calls[0][1]).toEqual(extra);
  });

  it("edit: retries rich without the image, then plain text, keeping extra", async () => {
    setMapFileId("k7", "OLD");
    const extra = { reply_markup: { x: 1 } };
    const ctx = { editMessageText: vi.fn().mockRejectedValueOnce(new Error("bad")).mockResolvedValue(true) };
    await editRichWithPhoto(ctx as any, "<b>hi</b>", { key: "k7" }, extra);
    expect(ctx.editMessageText.mock.calls[1]).toEqual([{ html: "<b>hi</b>" }, extra]);
    const ctx2 = { editMessageText: vi.fn().mockRejectedValueOnce(new Error("a")).mockRejectedValueOnce(new Error("b")).mockResolvedValue(true) };
    await editRichWithPhoto(ctx2 as any, "<b>hi</b>", { key: "k7" });
    expect(ctx2.editMessageText.mock.calls[2]).toEqual(["hi"]);
  });

  it("photoFileId picks the largest size by area", () => {
    const r = { rich_message: { blocks: [{ type: "photo", photo: [
      { file_id: "A", width: 800, height: 800 }, { file_id: "B", width: 90, height: 90 }] }] } };
    expect(photoFileId(r)).toBe("A");
  });

  it("edit stores the file_id; photo null sends no image", async () => {
    const ctx = { editMessageText: vi.fn().mockResolvedValue(sentWithPhoto("E1")) };
    await editRichWithPhoto(ctx as any, "x", { key: "k5", bytes });
    expect(getMapFileId("k5")).toBe("E1");
    await editRichWithPhoto(ctx as any, "y", null);
    expect(ctx.editMessageText.mock.calls[1][0]).toEqual({ html: "y" });
  });

  it("edit treats 'message is not modified' as a no-op", async () => {
    const ctx = { editMessageText: vi.fn().mockRejectedValue(new Error("Bad Request: message is not modified")) };
    await editRichWithPhoto(ctx as any, "x", null);
    expect(ctx.editMessageText).toHaveBeenCalledOnce();
  });

  it("photoFileId reads the last size, or nothing", () => {
    expect(photoFileId(sentWithPhoto("Z"))).toBe("Z");
    expect(photoFileId({ message_id: 1 })).toBeUndefined();
    expect(photoFileId(true)).toBeUndefined();
  });
});
