/** Taps on the /tasks screens (`tb:…`, grammar in formatters/task-screens-rich.ts).
 *  Every screen is drawn in the same message; ✓ and ✕ land on the list with ↶ Undo.
 *  A task the board or the server no longer has (a 404) is gone: toast, then the list. */
import { Composer } from "grammy";
import type { Context, InputFile } from "grammy";
import type { InputRichMessage } from "@grammyjs/types";
import { api, ApiError } from "../api/client.js";
import { editRich } from "../bot-utils/send-rich.js";
import { buildNavKeyboard } from "../keyboards/nav.js";
import { markActiveSpanError } from "../tracing-utils.js";
import {
  buildNoteRich, buildTaskListRich, buildTaskScreenRich, findDropped, findPending, findShown,
} from "../formatters/task-screens-rich.js";
import type { LastAction } from "../formatters/task-screens-rich.js";

export const taskScreenHandlers = new Composer();

/** The chat's last ✓/✕, for ↶ Undo: one level, in memory, 10 minutes. */
const UNDO_TTL_MS = 10 * 60 * 1000;
const lastActions = new Map<number, LastAction & { at: number }>();

function lastAction(chatId: number | undefined): LastAction | undefined {
  if (chatId === undefined) return undefined;
  const last = lastActions.get(chatId);
  if (!last) return undefined;
  if (Date.now() - last.at > UNDO_TTL_MS) {
    lastActions.delete(chatId);
    return undefined;
  }
  return last;
}

function forget(chatId: number | undefined, slug?: string): void {
  if (chatId === undefined) return;
  if (slug === undefined || lastActions.get(chatId)?.slug === slug) lastActions.delete(chatId);
}

const GONE = "That task is gone.";
const isGone = (err: unknown) => err instanceof ApiError && err.status === 404;

async function draw(ctx: Context, rich: InputRichMessage<InputFile>): Promise<void> {
  await editRich(ctx, rich, { reply_markup: buildNavKeyboard("tasks") });
}

/** Redraw the /tasks list in place, with the chat's ↶ Undo when it has one. */
export async function redrawTaskList(ctx: Context): Promise<void> {
  await draw(ctx, buildTaskListRich(await api.taskBoard(), lastAction(ctx.chat?.id)));
}

/** Toast that the task is gone, then show the list as it is now. */
async function gone(ctx: Context): Promise<void> {
  await ctx.answerCallbackQuery({ text: GONE });
  await redrawTaskList(ctx).catch(markActiveSpanError);
}

/** Draw a task's screen; false when the task is gone (nothing drawn). */
async function drawTask(ctx: Context, ref: string): Promise<boolean> {
  const board = await api.taskBoard();
  const shown = findShown(board, ref);
  if (!shown) return false;
  let detail;
  try {
    detail = await api.getTask(shown.slug);
  } catch (err) {
    if (isGone(err)) return false;
    throw err;
  }
  await draw(ctx, buildTaskScreenRich(board, detail, lastAction(ctx.chat?.id)));
  return true;
}

taskScreenHandlers.callbackQuery(/^tb:l$/, async (ctx) => {
  try {
    await redrawTaskList(ctx);
    await ctx.answerCallbackQuery();
  } catch (err) {
    markActiveSpanError(err);
    await ctx.answerCallbackQuery({ text: "❌ Failed to load tasks" });
  }
});

taskScreenHandlers.callbackQuery(/^tb:o:(.+)$/, async (ctx) => {
  try {
    if (await drawTask(ctx, ctx.match[1]!)) await ctx.answerCallbackQuery();
    else await gone(ctx);
  } catch (err) {
    markActiveSpanError(err);
    await ctx.answerCallbackQuery({ text: "❌ Failed to load task" });
  }
});

// ✓ done and ✕ drop, from the list or the task screen; both land on the list.
taskScreenHandlers.callbackQuery(/^tb:([dx]):(.+)$/, async (ctx) => {
  const action = ctx.match[1] === "d" ? "done" : "drop";
  try {
    const item = findPending(await api.taskBoard(), ctx.match[2]!);
    if (!item) return void (await gone(ctx));
    const result = await api.decideTask(item.slug, { action });
    if (ctx.chat && result.undo) {
      lastActions.set(ctx.chat.id, { ...result.undo, slug: item.slug, name: result.name, at: Date.now() });
    }
    await ctx.answerCallbackQuery({ text: result.toast });
  } catch (err) {
    markActiveSpanError(err);
    if (isGone(err)) return void (await gone(ctx));
    await ctx.answerCallbackQuery({ text: "❌ That didn't work" });
    return;
  }
  await redrawTaskList(ctx).catch(markActiveSpanError);
});

// ↶ Undo the chat's last ✓/✕, then redraw where the tap came from.
taskScreenHandlers.callbackQuery(/^tb:u:([lo])$/, async (ctx) => {
  const last = lastAction(ctx.chat?.id);
  if (!last) return void (await ctx.answerCallbackQuery({ text: "Nothing to undo." }));
  forget(ctx.chat?.id);
  try {
    const { toast } = await api.undoTask(last.slug, { action: last.action, ...(last.prev_due ? { prev_due: last.prev_due } : {}) });
    await ctx.answerCallbackQuery({ text: toast });
  } catch (err) {
    markActiveSpanError(err);
    if (isGone(err)) return void (await gone(ctx));
    await ctx.answerCallbackQuery({ text: "❌ Couldn't undo that" });
  }
  try {
    if (ctx.match[1] !== "o" || !(await drawTask(ctx, last.slug))) await redrawTaskList(ctx);
  } catch (err) {
    markActiveSpanError(err);
  }
});

// ↶ on a DROPPED row: the task comes back to the list.
taskScreenHandlers.callbackQuery(/^tb:r:(.+)$/, async (ctx) => {
  try {
    const hit = findDropped(await api.taskBoard(), ctx.match[1]!);
    if (!hit) {
      await ctx.answerCallbackQuery({ text: "Nothing to bring back." });
      await redrawTaskList(ctx).catch(markActiveSpanError);
      return;
    }
    const { toast } = await api.restoreTask(hit.slug);
    forget(ctx.chat?.id, hit.slug);
    await ctx.answerCallbackQuery({ text: toast });
  } catch (err) {
    markActiveSpanError(err);
    if (isGone(err)) return void (await gone(ctx));
    await ctx.answerCallbackQuery({ text: "❌ Couldn't bring it back" });
    return;
  }
  await redrawTaskList(ctx).catch(markActiveSpanError);
});

// A Links button: the note, with ‹ Tasks ‹ <task> at the bottom.
taskScreenHandlers.callbackQuery(/^tb:k:(\d+):(.+)$/, async (ctx) => {
  const i = Number(ctx.match[1]);
  try {
    const item = findShown(await api.taskBoard(), ctx.match[2]!);
    if (!item) return void (await gone(ctx));
    let note;
    try {
      note = await api.taskLink(item.slug, i);
    } catch (err) {
      if (!isGone(err)) throw err;
      return void (await ctx.answerCallbackQuery({ text: "Note not found" }));
    }
    await draw(ctx, buildNoteRich(item, note));
    await ctx.answerCallbackQuery();
  } catch (err) {
    markActiveSpanError(err);
    await ctx.answerCallbackQuery({ text: "❌ Failed to load the note" });
  }
});
