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
  let trips: TripCard[] = [];
  try {
    trips = (await api.tripsOn(data.date)).trips;
  } catch (err) {
    logger.warn(
      { event_type: "day_trips_failed", err_type: err instanceof Error ? err.name : typeof err },
      "day_trips_failed",
    );
  }
  return buildDayTreeRich(data, trips);
}
