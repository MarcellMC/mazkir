import { Composer } from "grammy";
import { api, ApiError } from "../api/client.js";
import { applyTripTap, isTripEdit, openScreen, parseTripTap } from "./trip-card.js";
import { rerender } from "./day-actions.js";
import { markActiveSpanError } from "../tracing-utils.js";
import { logger } from "../logger.js";

/** Taps drawn in /day (rulings R26, R29, R31): `td:` with the trip card's
 *  grammar, the viewed date in the arg slot. ✓/✕/↶ apply the edit as the card
 *  does and redraw /day for the viewed date in place; a part's ✎ and name draw
 *  the stop or name screen over /day in the same message, whose "↑ <day>"
 *  crumb draws the day back. A trip's own ✎ is a `tc:` tap. */
export const TRIP_DAY_TAP =
  /^td:([0-9a-f]{8}):(\d+):([a-z0-9]{1,4})(?::([a-z0-9]{1,8}))?(?::([-a-z0-9.]{1,12}))?$/;

const FAILED = "❌ That didn't work.";
const GONE = "That trip is gone";
const DATE = /^\d{4}-\d{2}-\d{2}$/;

const errType = (err: unknown) => (err instanceof Error ? err.name : typeof err);

export const tripDayHandlers = new Composer();

tripDayHandlers.callbackQuery(TRIP_DAY_TAP, async (ctx) => {
  const tap = parseTripTap(ctx.callbackQuery.data)!;
  const date = tap.arg && DATE.test(tap.arg) ? tap.arg : null;

  if (tap.op === "ed" || tap.op === "nm") {
    try {
      await openScreen(ctx, tap, date ? { kind: "day", date } : undefined);
    } catch (err) {
      markActiveSpanError(err);
      const gone = err instanceof ApiError && err.status === 404;
      logger.warn({ event_type: "trip_day_open_failed", op: tap.op, err_type: errType(err) }, "trip_day_open_failed");
      try {
        await ctx.answerCallbackQuery({ text: gone ? GONE : FAILED });
      } catch { /* already answered */ }
    }
    return;
  }

  let toast: string | null = FAILED;
  if (isTripEdit(tap.op)) {
    try {
      toast = (await applyTripTap(api, tap)).toast;
    } catch (err) {
      markActiveSpanError(err);
      logger.warn({ event_type: "trip_day_tap_failed", op: tap.op, err_type: errType(err) }, "trip_day_tap_failed");
    }
  }
  try {
    await ctx.answerCallbackQuery(toast ? { text: toast } : undefined);
  } catch (err) {
    logger.warn({ event_type: "trip_day_answer_failed", err_type: errType(err) }, "trip_day_answer_failed");
  }
  // The day the tap was drawn on, even when the trip is gone or moved.
  if (!date) return;
  try {
    await rerender(ctx, date);
  } catch (err) {
    markActiveSpanError(err);
    logger.warn({ event_type: "trip_day_redraw_failed", err_type: errType(err) }, "trip_day_redraw_failed");
  }
});
