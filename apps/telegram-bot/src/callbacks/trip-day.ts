import { Composer } from "grammy";
import { api } from "../api/client.js";
import { applyTripTap, parseTripTap } from "./trip-card.js";
import { rerender } from "./day-actions.js";
import { logicalDay } from "../formatters/trip-screens-rich.js";
import { markActiveSpanError } from "../tracing-utils.js";
import { logger } from "../logger.js";

/** ✓/✕/↶ on a trip or part row drawn in /day (ruling R26): `td:` with the
 *  trip card's grammar. The edit is applied exactly as on the card, then /day
 *  for that trip's logical day is redrawn in place. ✎ is a `tc:` tap and opens
 *  the card as a new message. */
export const TRIP_DAY_TAP =
  /^td:([0-9a-f]{8}):(\d+):([a-z0-9]{1,4})(?::([a-z0-9]{1,8}))?(?::([-a-z0-9.]{1,12}))?$/;

const FAILED = "❌ That didn't work.";

export const tripDayHandlers = new Composer();

tripDayHandlers.callbackQuery(TRIP_DAY_TAP, async (ctx) => {
  const tap = parseTripTap(ctx.callbackQuery.data)!;
  let toast = FAILED;
  let day: string | null = null;
  try {
    const r = await applyTripTap(api, tap);
    toast = r.toast;
    if (r.card) day = logicalDay(r.card.left);
  } catch (err) {
    markActiveSpanError(err);
    logger.warn({ event_type: "trip_day_tap_failed", op: tap.op, err_type: err instanceof Error ? err.name : typeof err }, "trip_day_tap_failed");
  }
  try {
    await ctx.answerCallbackQuery({ text: toast });
  } catch (err) {
    logger.warn({ event_type: "trip_day_answer_failed", err_type: err instanceof Error ? err.name : typeof err }, "trip_day_answer_failed");
  }
  if (!day) return;
  try {
    await rerender(ctx, day);
  } catch (err) {
    markActiveSpanError(err);
    logger.warn({ event_type: "trip_day_redraw_failed", err_type: err instanceof Error ? err.name : typeof err }, "trip_day_redraw_failed");
  }
});
