import { Composer } from "grammy";
import { api } from "../api/client.js";
import { formatCalendar } from "../formatters/telegram.js";
import { buildTasksRich, buildTaskDetailRich } from "../formatters/tasks-rich.js";
import { buildHabitsRich, habitKey } from "../formatters/habits-rich.js";
import { buildGoalsRich, buildGoalDetailRich } from "../formatters/goals-rich.js";
import { markActiveSpanError } from "../tracing-utils.js";
import { sendRich, editRich } from "../bot-utils/send-rich.js";
import { renderDay } from "../bot-utils/day-view.js";
import { buildNavKeyboard } from "../keyboards/nav.js";
import { logger } from "../logger.js";
import {
  setPendingConfirmation,
  clearPendingConfirmation,
} from "../state/pending-confirmations.js";
import { setSelectedDate, noteDayView } from "../state/selected-date.js";
import { stripSuppressedProposals } from "../state/dismissed-proposals.js";
import { dayActionHandlers } from "./day-actions.js";
import { receiptHandlers } from "./receipt.js";
import { tripHandlers } from "./trip.js";
import { tripCardHandlers } from "./trip-card.js";
import { tripDayHandlers } from "./trip-day.js";
import { config } from "../config.js";

export const callbackHandlers = new Composer();

// A pill that does nothing: a pager's `n of N` counter sits between its ‹ and ›
// so the row reads as one control. One handler for every screen that draws one.
callbackHandlers.callbackQuery("noop", async (ctx) => {
  await ctx.answerCallbackQuery();
});

// Registered before the `day:(.+)` date handler below: that pattern would
// otherwise swallow `day:refresh:2026-09-10` and `day:approveall:2026-09-10`
// and try to parse the whole tail as a date.
callbackHandlers.use(dayActionHandlers);
// Fast-lane receipt taps (`rcpt:…`); a receipt's ✎ is `block:edit:…`, above.
callbackHandlers.use(receiptHandlers);
// Location trip taps (`trip:…`); a trip line's ✎ is `block:edit:…`, above.
callbackHandlers.use(tripHandlers);
// Trip card taps (`tc:…`), only behind TRIP_CARD (spec 2026-12-07 §6.2);
// with it off they fall through to the catch-all below, as on master.
if (config.tripCard) callbackHandlers.use(tripCardHandlers);
// ✓/✕/↶ drawn in the tree /day (`td:…`), same switch.
if (config.tripCard) callbackHandlers.use(tripDayHandlers);

// Confirmation choice buttons. The action id comes from the callback data
// rather than module state, so a button on an older message cannot answer
// a newer confirmation.
callbackHandlers.callbackQuery(/^confirm:([^:]+):(.+)$/, async (ctx) => {
  const actionId = ctx.match[1]!;
  const value = ctx.match[2]!;
  try {
    await ctx.answerCallbackQuery();
    const chatId = ctx.chat?.id;
    if (!chatId) return;
    // Clear before sending: the server consumes the PendingAction on this
    // call, so leaving the entry behind would make the text handler treat
    // the user's NEXT message as a reply to an action that no longer
    // exists -- surfacing as "No pending action found" and swallowing
    // whatever they actually typed.
    clearPendingConfirmation(chatId);
    const response = await api.sendConfirmation(chatId, actionId, value);
    if (response.awaiting_confirmation && response.pending_action_id) {
      setPendingConfirmation(chatId, response.pending_action_id);
    }
    // The agent emits markdown, so this goes through sendRich like every
    // other agent reply. Sent as parse_mode HTML it rendered tables and
    // backticks as raw punctuation.
    await sendRich(ctx, { markdown: response.response });
  } catch (err) {
    markActiveSpanError(err);
    await ctx.reply("❌ Something went wrong answering that.");
  }
});

// Habit completion. `habit:ch:<key>` is a name too long for the 64-byte
// callback data, found again by its key among the current habits.
callbackHandlers.callbackQuery(/^habit:(complete|ch):(.+)$/, async (ctx) => {
  let name = ctx.match[2]!;
  try {
    if (ctx.match[1] === "ch") {
      const hit = (await api.listHabits()).find((h) => habitKey(h.name) === name);
      if (!hit) return void (await ctx.answerCallbackQuery({ text: "That habit is gone." }));
      name = hit.name;
    }
    await api.completeHabit(name);
    await ctx.answerCallbackQuery({ text: `✅ ${name} completed!` });
    // Refresh the habits list in-place. The re-render MUST carry
    // reply_markup: this edit used to omit it entirely, which stripped every
    // button from the message and left the user re-issuing /habits to get
    // them back.
    const habits = await api.listHabits();
    await editRich(ctx, buildHabitsRich(habits), {
      reply_markup: buildNavKeyboard("habits"),
    });
  } catch (err) {
    markActiveSpanError(err);
    await ctx.answerCallbackQuery({ text: "❌ Failed to complete habit" });
  }
});

// Task detail view — tapping a task in the list shows its full data
// with a Complete button.
callbackHandlers.callbackQuery(/^task:view:(.+)$/, async (ctx) => {
  const slug = ctx.match[1]!;
  try {
    const detail = await api.getTask(slug);
    await ctx.answerCallbackQuery();
    await editRich(ctx, buildTaskDetailRich(detail), {
      reply_markup: buildNavKeyboard("tasks"),
    });
  } catch (err) {
    markActiveSpanError(err);
    await ctx.answerCallbackQuery({ text: "❌ Failed to load task" });
  }
});

// Goal detail view — tapping a goal in the list shows its full data.
// Goals have no completion endpoint, so the detail view is read-only.
callbackHandlers.callbackQuery(/^goal:view:(.+)$/, async (ctx) => {
  const slug = ctx.match[1]!;
  try {
    const detail = await api.getGoal(slug);
    await ctx.answerCallbackQuery();
    await editRich(ctx, buildGoalDetailRich(detail), {
      reply_markup: buildNavKeyboard("goals"),
    });
  } catch (err) {
    markActiveSpanError(err);
    await ctx.answerCallbackQuery({ text: "❌ Failed to load goal" });
  }
});

// Task completion. `task:done:` carries a slug (from the detail view);
// legacy `task:complete:` buttons carry a name — the server resolves both.
callbackHandlers.callbackQuery(/^task:(?:done|complete):(.+)$/, async (ctx) => {
  const ref = ctx.match[1]!;
  try {
    await api.completeTask(ref);
    await ctx.answerCallbackQuery({ text: "✅ Task completed!" });
    const tasks = await api.listTasks();
    await editRich(ctx, buildTasksRich(tasks), {
      reply_markup: buildNavKeyboard("tasks"),
    });
  } catch (err) {
    markActiveSpanError(err);
    await ctx.answerCallbackQuery({ text: "❌ Failed to complete task" });
  }
});

// Date navigation re-renders the same message. The selected date lives in
// the callback data rather than server state, so a button on an old message
// still resolves to the day it was drawn for.
callbackHandlers.callbackQuery(/^day:(.+)$/, async (ctx) => {
  const arg = ctx.match[1]!;
  await ctx.answerCallbackQuery();
  const date = arg === "today" ? undefined : arg;
  try {
    const fresh = await api.getDaily(date);
    // Same suppression as day-actions' rerender: a proposal the user waved
    // away must not come back just because they stepped to another day and
    // back within the same sitting.
    const data = stripSuppressedProposals(ctx.chat!.id, fresh);
    setSelectedDate(ctx.chat!.id, data.date);
    await editRich(ctx, await renderDay(data), { reply_markup: buildNavKeyboard("day") });
    noteDayView(ctx.chat!.id);
  } catch (err) {
    markActiveSpanError(err);
    // The error report is itself an edit and can itself be rejected (e.g.
    // chained from the same "not modified" condition, or a second identical
    // failure). `bot.catch()` (bot.ts) would still net this, but logging
    // and giving up quietly here avoids bouncing it through the bot-wide
    // boundary — the user still has the previous message on screen.
    try {
      await ctx.editMessageText("❌ Failed to load the day.");
    } catch (reportErr) {
      logger.warn(
        { event_type: "day_error_report_failed", err: String(reportErr) },
        "day_error_report_failed",
      );
    }
  }
});

// Navigation
callbackHandlers.callbackQuery(/^nav:(.+)$/, async (ctx) => {
  const target = ctx.match[1];
  await ctx.answerCallbackQuery();
  try {
    switch (target) {
      case "tasks": {
        const tasks = await api.listTasks();
        await editRich(ctx, buildTasksRich(tasks), {
          reply_markup: buildNavKeyboard("tasks"),
        });
        break;
      }
      case "habits": {
        const habits = await api.listHabits();
        await editRich(ctx, buildHabitsRich(habits), {
          reply_markup: buildNavKeyboard("habits"),
        });
        break;
      }
      case "goals": {
        const goals = await api.listGoals();
        await editRich(ctx, buildGoalsRich(goals), {
          reply_markup: buildNavKeyboard("goals"),
        });
        break;
      }
      case "calendar": {
        const events = await api.getCalendarEvents();
        await ctx.editMessageText(formatCalendar(events), { parse_mode: "HTML" });
        break;
      }
      case "day": {
        const data = await api.getDaily();
        await editRich(ctx, await renderDay(data), { reply_markup: buildNavKeyboard("day") });
        break;
      }
    }
  } catch (err) {
    markActiveSpanError(err);
    await ctx.editMessageText("❌ Failed to load data.");
  }
});

// Catch-all for unknown callbacks
callbackHandlers.on("callback_query:data", async (ctx) => {
  await ctx.answerCallbackQuery();
});
