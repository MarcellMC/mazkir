import { Bot } from "grammy";
import type { Transformer } from "grammy";
import { trace, SpanStatusCode } from "@opentelemetry/api";
import { config } from "./config.js";
import {
  startCommand,
  dayCommand,
  tasksCommand,
  habitsCommand,
  goalsCommand,
  tokensCommand,
  calendarCommand,
  syncCommand,
  helpCommand,
  tryTripCommand,
} from "./commands/index.js";
import { callbackHandlers } from "./callbacks/index.js";
import { messageHandler } from "./conversations/message.js";
import { locationHandler } from "./conversations/location.js";
import { updateKind } from "./bot-utils/update-kind.js";
import { logger } from "./logger.js";
import { noteOtherSend } from "./state/selected-date.js";
import { clearOpenQuestion } from "./state/open-question.js";

const tracer = trace.getTracer("mazkir.telegram-bot");

export const bot = new Bot(config.botToken);

// A transformer, not a per-call-site update: these hints have to be dropped
// by every send in the bot, and a rule that each new send site must opt into
// is a rule that will be missed. Call sites that mean to keep a hint re-arm
// it immediately *after* their own send — `day.ts` and the `day:` callback do
// this for the selected date, and the gap prompts in `day-actions.ts` do it
// for the open question. Exported (rather than inlined into the `.use()`
// call) so it can be driven directly in a test with a stub `prev`.
/** Calls that carry a `chat_id` but are not the bot *saying* anything.
 *
 *  `sendChatAction` is the typing indicator, and the NL message handler fires
 *  one as its first act — before it reads either hint. So counting it as
 *  "the bot said something else" destroyed both hints roughly twenty lines
 *  before they were used: the gap question the bot had just asked, and (since
 *  Ship 4, unnoticed) the selected date. Neither ever reached the server from
 *  a plain text reply.
 *
 *  A denylist rather than an allowlist of real sends, deliberately: a send
 *  method added later and forgotten here still clears the hints, which costs
 *  a re-ask. The opposite default would let a stale hint ride along on an
 *  unrelated message, which is wrong data rather than a lost convenience. */
const NOT_A_MESSAGE: ReadonlySet<string> = new Set(["sendChatAction"]);

export const dropPerMessageHints: Transformer = async (prev, method, payload, signal) => {
  const result = await prev(method, payload, signal);
  const chatId = (payload as { chat_id?: number }).chat_id;
  if (chatId !== undefined && !NOT_A_MESSAGE.has(method)) {
    noteOtherSend(chatId);
    // An unanswered question stops being the thing the next message answers
    // once the bot has said something else — a day view, another command's
    // output — exactly as the selected-date hint does.
    clearOpenQuestion(chatId);
  }
  return result;
};

bot.api.config.use(dropPerMessageHints);

// Authorization + per-update logging middleware
bot.use(async (ctx, next) => {
  if (ctx.from?.id !== config.authorizedUserId) {
    logger.warn(
      {
        event_type: "update_unauthorized",
        from_id: ctx.from?.id,
        update_id: ctx.update.update_id,
      },
      "update_unauthorized",
    );
    return;
  }
  const message = ctx.message;
  const kind = updateKind(ctx);

  const inputText =
    message?.text ??
    message?.caption ??
    (ctx.callbackQuery?.data ? `callback:${ctx.callbackQuery.data}` : "");

  await tracer.startActiveSpan(
    "telegram.update",
    {
      attributes: {
        "openinference.span.kind": "CHAIN",
        "session.id": ctx.chat?.id !== undefined ? String(ctx.chat.id) : "",
        "user.id": ctx.from?.id !== undefined ? String(ctx.from.id) : "",
        "input.value": inputText,
        "input.mime_type": "text/plain",
        "telegram.update_id": ctx.update.update_id,
        "telegram.chat_id": ctx.chat?.id,
        "telegram.from_id": ctx.from?.id,
        "telegram.kind": kind,
        "telegram.text_length": message?.text?.length ?? 0,
      },
    },
    async (span) => {
      logger.info(
        {
          event_type: "update_received",
          update_id: ctx.update.update_id,
          chat_id: ctx.chat?.id,
          from_id: ctx.from?.id,
          kind,
          text_length: message?.text?.length ?? 0,
        },
        "update_received",
      );
      try {
        await next();
        // Only mark OK if a downstream handler didn't already mark the span
        // ERROR (e.g. by catching an API failure before re-raising).
        const currentCode = (span as unknown as { status?: { code: SpanStatusCode } })
          .status?.code;
        if (currentCode !== SpanStatusCode.ERROR) {
          span.setStatus({ code: SpanStatusCode.OK });
        }
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        span.recordException(err instanceof Error ? err : new Error(message));
        span.setStatus({ code: SpanStatusCode.ERROR, message });
        throw err;
      } finally {
        span.end();
      }
    },
  );
});

// Commands
bot.use(startCommand);
bot.use(dayCommand);
bot.use(tasksCommand);
bot.use(habitsCommand);
bot.use(goalsCommand);
bot.use(tokensCommand);
bot.use(calendarCommand);
bot.use(syncCommand);
bot.use(helpCommand);
bot.use(tryTripCommand);

// Callbacks (inline keyboard buttons)
bot.use(callbackHandlers);

// Location points (location spec §4.2). Before messageHandler, which also
// takes message:location: a live share must stop here, a check-in passes on.
bot.use(locationHandler);

// NL message handler (catch-all, must be last)
bot.use(messageHandler);

// Bot-wide error boundary. Without one, grammY rethrows and an unhandled
// rejection escapes the process — every callback handler is exposed, and
// `/day` newly introduced a synchronous throw path (a malformed payload
// reaching the formatter). Log it and carry on; the user still has the
// previous message on screen.
bot.catch((err) => {
  // err.error is unknown — grammY doesn't guarantee it's an Error. When it
  // is (the synchronous formatter throw this boundary exists to catch,
  // say), log the stack too; `String(err.error)` alone gives a message
  // with no line number to act on.
  const stack = err.error instanceof Error ? err.error.stack : undefined;
  logger.error(
    {
      event_type: "bot_error",
      update_id: err.ctx?.update?.update_id,
      chat_id: err.ctx?.chat?.id,
      err: String(err.error),
      ...(stack ? { stack } : {}),
    },
    "bot_error",
  );
});
