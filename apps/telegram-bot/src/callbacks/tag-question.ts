import { Composer } from "grammy";
import type { Context } from "grammy";
import type { TagQuestion } from "@mazkir/shared-types";
import { api, ApiError } from "../api/client.js";
import {
  ACTION_OF,
  TAG_QUESTION_TAP,
  buildTagQuestionRich,
  buildTagSettledRich,
} from "../formatters/tag-question-rich.js";
import { editRich, sendRich } from "../bot-utils/send-rich.js";
import { markActiveSpanError } from "../tracing-utils.js";
import { logger } from "../logger.js";
import { takeOpenQuestion, noteOpenQuestion } from "../state/open-question.js";

/** Tag questions (tags spec §5): one line per question under a reply, and the taps on
 *  them. The server does the edit (`POST /tags/questions/{id}/{action}`) and says whether
 *  the line is still open; a settled line is redrawn as what was done. */

const GONE = "That question is gone.";
const FAILED = "❌ That didn't work.";

/** Draw each question as its own message, so a tap edits only its line. A question is a
 *  courtesy: one Telegram refuses is logged and the rest still go. */
export async function sendTagQuestions(ctx: Context, questions: TagQuestion[] | undefined): Promise<void> {
  for (const q of questions ?? []) {
    try {
      await sendRich(ctx, buildTagQuestionRich(q));
    } catch (err) {
      markActiveSpanError(err);
      logger.warn({ event_type: "tag_question_send_failed", err: String(err) }, "tag_question_send_failed");
    }
  }
}

export const tagQuestionHandlers = new Composer();

tagQuestionHandlers.callbackQuery(TAG_QUESTION_TAP, async (ctx) => {
  const id = ctx.match![1]!;
  const action = ACTION_OF[ctx.match![2]!]!;

  let result;
  try {
    result = await api.tagQuestionAction(id, action);
  } catch (err) {
    markActiveSpanError(err);
    const gone = err instanceof ApiError && err.status === 404;
    logger.warn({ event_type: "tag_question_tap_failed", action, gone, err: String(err) }, "tag_question_tap_failed");
    try {
      await ctx.answerCallbackQuery({ text: gone ? GONE : FAILED });
    } catch {
      // already answered; the original failure is the one that matters
    }
    return;
  }

  // The server has acted: say so before the redraw, which Telegram may refuse.
  try {
    await ctx.answerCallbackQuery(result.toast ? { text: result.toast } : undefined);
  } catch (err) {
    logger.warn({ event_type: "tag_question_answer_failed", err: String(err) }, "tag_question_answer_failed");
  }

  // Every edit clears the open question (bot.ts, dropPerMessageHints), and a tap here
  // answers this line, not what the bot is waiting on, so that is put back.
  const chatId = ctx.chat?.id;
  const pending = chatId !== undefined ? takeOpenQuestion(chatId) : undefined;
  try {
    const drawn = result.line
      ? buildTagQuestionRich(result.line)
      : buildTagSettledRich(result.question, result.question.settled ?? action);
    await editRich(ctx, drawn);
  } catch (err) {
    markActiveSpanError(err);
    logger.warn({ event_type: "tag_question_redraw_failed", action, err: String(err) }, "tag_question_redraw_failed");
  } finally {
    if (chatId !== undefined && pending !== undefined) noteOpenQuestion(chatId, pending);
  }
});
