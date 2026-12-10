import type { InputFile } from "grammy";
import type { InputRichMessage } from "@grammyjs/types";
import type { DailyResponse, TripCard } from "@mazkir/shared-types";
import { api } from "../api/client.js";
import { config } from "../config.js";
import { buildDayRich, buildDayTreeRich } from "../formatters/day-rich.js";
import { logger } from "../logger.js";

/** The day as the chat should see it: the tree view with trips behind
 *  TRIP_CARD, else exactly the classic view. A failed trip list (location
 *  awareness off, the server down) draws the tree view without trip trees,
 *  never an error. */
export async function renderDay(data: DailyResponse): Promise<InputRichMessage<InputFile>> {
  if (!config.tripCard) return buildDayRich(data);
  // The server's lists are logical days (05:00 boundary) and /day is a calendar
  // day, so a trip that left after midnight sits in the previous list: ask for
  // both and let the formatter pick (ruling R30). Either failing costs only its trips.
  const prev = new Date(`${data.date}T00:00:00Z`);
  prev.setUTCDate(prev.getUTCDate() - 1);
  const days = [data.date, prev.toISOString().slice(0, 10)];
  const settled = await Promise.allSettled(days.map((d) => api.tripsOn(d)));
  const trips: TripCard[] = [];
  for (const r of settled) {
    if (r.status === "fulfilled") trips.push(...r.value.trips);
    else {
      logger.warn(
        { event_type: "day_trips_failed", err_type: r.reason instanceof Error ? r.reason.name : typeof r.reason },
        "day_trips_failed",
      );
    }
  }
  return buildDayTreeRich(data, trips);
}
