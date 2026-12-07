import { InputFile as GrammyInputFile } from "grammy";
import type { Context, InputFile } from "grammy";
import { getMapFileId, setMapFileId, forgetMapFileId } from "../state/map-file-ids.js";
import type { InputRichMessage } from "@grammyjs/types";
import type { Message } from "grammy/types";
import { markActiveSpanError } from "../tracing-utils.js";
import { logger } from "../logger.js";

// Rich content is an extended markup string in InputRichMessage. Send via
// ctx.replyWithRichMessage, edit via editMessageText's `rich_message`
// parameter — added in Bot API 10.1, the same release that introduced rich
// messages. An earlier comment here claimed rich was send-once; it never was.

/** Best-effort plain text for the catch-all fallback: strip tags + decode the
 *  few entities our formatters emit. Never throws. */
export function richToPlainText(msg: InputRichMessage<InputFile>): string {
  const raw = msg.html ?? msg.markdown ?? "";
  return raw
    .replace(/<[^>]+>/g, " ")   // tags become a space so adjacent words don't merge
    .replaceAll("&amp;", "&")
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replace(/\s+/g, " ")
    .trim();
}

/** Send a rich message; fall back to plain text if the payload is rejected or
 *  oversized. A bad rich payload must never drop the message. `extra` carries
 *  reply_markup etc. */
export async function sendRich(
  ctx: Context,
  msg: InputRichMessage<InputFile>,
  extra?: Record<string, unknown>,
): Promise<Message> {
  try {
    return (await ctx.replyWithRichMessage(msg, extra as never)) as Message;
  } catch (err) {
    markActiveSpanError(err);
    // Log the cause: a silent downgrade made a missing env var
    // undiagnosable when this last fired.
    logger.warn(
      { event_type: "rich_message_fallback", err: String(err) },
      "rich_message_fallback",
    );
    // `extra` carries reply_markup. Dropping it strips an inline keyboard
    // from the fallback, leaving a prompt the user cannot answer.
    return (await ctx.reply(richToPlainText(msg), extra as never)) as Message;
  }
}

/** True when a Telegram API rejection is the harmless "message is not
 *  modified" error — the edit asked for exactly the content already on
 *  screen (e.g. re-tapping the highlighted day in the week bar, or `today`
 *  while already viewing today). `GrammyError` carries this in
 *  `description`; fall back to `message` for anything else that merely
 *  looks like one, since `Error`'s own message text embeds the same
 *  description grammY reports. */
export function isNotModifiedError(err: unknown): boolean {
  if (!(err instanceof Error)) return false;
  const text = (err as { description?: unknown }).description;
  const haystack = typeof text === "string" ? text : err.message;
  return /message is not modified/i.test(haystack);
}

/** Edit a message in place with rich content, falling back to plain text if
 *  the payload is rejected. The sibling of sendRich: navigation re-renders
 *  the same message, so a rejected payload must degrade rather than leave
 *  the user staring at a stale day.
 *
 *  One rejection is not a bad payload, though: re-tapping the day already
 *  on screen sends byte-identical content, and Telegram answers that with
 *  "message is not modified". Routing that through the fallback would
 *  succeed (the plain text differs from the rich HTML) and silently strip
 *  the in-body `<tg-button-row>` navigation — the message's only way to
 *  navigate, since it isn't in `reply_markup`. The message already shows
 *  what we wanted; treat it as a no-op, not a failure. */
export async function editRich(
  ctx: Context,
  msg: InputRichMessage<InputFile>,
  extra?: Record<string, unknown>,
): Promise<void> {
  try {
    // Omit the second argument entirely when there's no `extra` rather than
    // passing `undefined` — existing callers (and their tests) invoke
    // editMessageText with a single argument, and grammY's mock-free call
    // shape should stay that way when there's nothing to add.
    if (extra) {
      await ctx.editMessageText(msg, extra as never);
    } else {
      await ctx.editMessageText(msg);
    }
  } catch (err) {
    if (isNotModifiedError(err)) return;
    markActiveSpanError(err);
    logger.warn(
      { event_type: "rich_edit_fallback", err: String(err) },
      "rich_edit_fallback",
    );
    // Same reasoning as sendRich's fallback: `extra` carries reply_markup,
    // and dropping it here would strip the keyboard, leaving a prompt the
    // user cannot answer.
    if (extra) {
      await ctx.editMessageText(richToPlainText(msg), extra as never);
    } else {
      await ctx.editMessageText(richToPlainText(msg));
    }
  }
}

// --- Rich messages carrying a map (trip card spec §5.4, §6.1) ---------------

/** The map for a card: `key` is its cache key (`mapCacheKey`); `bytes` are the
 *  PNG, needed only when Telegram has not been given this image yet. */
export interface RichPhoto { key: string; bytes?: Uint8Array }

const IMG = '<img src="tg://photo?id=map"/>';

/** The payload, and whether it uploads (a cache miss with bytes in hand). */
function withPhoto(html: string, photo: RichPhoto | null): InputRichMessage<InputFile> {
  if (!photo) return { html };
  const fileId = getMapFileId(photo.key);
  if (fileId) {
    return { html: IMG + html, media: [{ id: "map", media: { type: "photo", media: fileId } }] };
  }
  if (!photo.bytes) return { html };
  // grammY turns a nested InputFile into a multipart part and an attach:// reference.
  return {
    html: IMG + html,
    media: [{ id: "map", media: { type: "photo", media: new GrammyInputFile(photo.bytes, "m.png") } }],
  };
}

/** The same card without its image: still rich, so its body buttons survive. */
function withoutImage(msg: InputRichMessage<InputFile>): InputRichMessage<InputFile> {
  return { html: (msg.html ?? "").replace(IMG, "") };
}

/** Telegram's file_id for the map, from the sent message's rich `photo` block
 *  (the largest size is last). Undefined when the result has none. */
export function photoFileId(result: unknown): string | undefined {
  const blocks = (result as { rich_message?: { blocks?: unknown[] } } | null)?.rich_message?.blocks;
  if (!Array.isArray(blocks)) return undefined;
  for (const b of blocks as Record<string, unknown>[]) {
    if (b?.type !== "photo") continue;
    let ph = b.photo as unknown;
    if (ph && !Array.isArray(ph) && typeof ph === "object") {
      const o = ph as Record<string, unknown>;
      ph = o.photo ?? o.sizes;
    }
    if (Array.isArray(ph) && ph.length) {
      const area = (x: { width?: number; height?: number }) => (x.width ?? 0) * (x.height ?? 0);
      const sizes = ph as { file_id?: unknown; width?: number; height?: number }[];
      // Largest by pixels; ties (or no sizes given) keep the later entry.
      const best = sizes.reduce((m, x) => (area(x) >= area(m) ? x : m));
      if (typeof best?.file_id === "string") return best.file_id;
    }
  }
  return undefined;
}

function remember(photo: RichPhoto | null, result: unknown): void {
  if (!photo) return;
  const id = photoFileId(result);
  if (id) setMapFileId(photo.key, id);
}

/** Send a rich message led by its map. A rejected payload degrades to plain
 *  text, as `sendRich` does, and forgets the cached id in case that was why. */
export async function sendRichWithPhoto(
  ctx: Context,
  html: string,
  photo: RichPhoto | null,
  extra?: Record<string, unknown>,
): Promise<Message> {
  const msg = withPhoto(html, photo);
  try {
    const sent = (await ctx.replyWithRichMessage(msg, extra as never)) as Message;
    remember(photo, sent);
    return sent;
  } catch (err) {
    if (photo) forgetMapFileId(photo.key);
    markActiveSpanError(err);
    logger.warn({ event_type: "rich_message_fallback", err: String(err) }, "rich_message_fallback");
    try {
      return (await ctx.replyWithRichMessage(withoutImage(msg), extra as never)) as Message;
    } catch (err2) {
      markActiveSpanError(err2);
      return (await ctx.reply(richToPlainText(msg), extra as never)) as Message;
    }
  }
}

/** Edit a message in place with a map-led rich message (`photo: null` draws the
 *  card with no image). "Message is not modified" is a no-op, as in `editRich`. */
export async function editRichWithPhoto(
  ctx: Context,
  html: string,
  photo: RichPhoto | null,
  extra?: Record<string, unknown>,
): Promise<void> {
  const msg = withPhoto(html, photo);
  try {
    const res = extra ? await ctx.editMessageText(msg, extra as never) : await ctx.editMessageText(msg);
    remember(photo, res);
  } catch (err) {
    if (isNotModifiedError(err)) return;
    if (photo) forgetMapFileId(photo.key);
    markActiveSpanError(err);
    logger.warn({ event_type: "rich_edit_fallback", err: String(err) }, "rich_edit_fallback");
    const edit = (m: InputRichMessage<InputFile> | string) =>
      extra ? ctx.editMessageText(m as never, extra as never) : ctx.editMessageText(m as never);
    try {
      await edit(withoutImage(msg));
    } catch (err2) {
      if (isNotModifiedError(err2)) return;
      markActiveSpanError(err2);
      await edit(richToPlainText(msg));
    }
  }
}
