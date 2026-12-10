// Sandbox only (MAZKIR_SANDBOX=1): the sandbox gets no live location, so these
// send the trip messages as they would arrive, from the copied data (trip
// messages spec, "Trying it in the sandbox"). They read and send; they
// acknowledge no outbox item.
//   /try_stop [YYYY-MM-DD]   the question at a stop: the newest trip with a stop,
//                            from that day back a week (an unnamed stop if any)
//   /try_home [YYYY-MM-DD]   the message when you are home, for the same trip
import { Composer } from "grammy";
import type { TripCard } from "@mazkir/shared-types";
import { api } from "../api/client.js";
import { cardScreen, screenForStop, sendTripScreen } from "../callbacks/trip-card.js";
import { config } from "../config.js";

const NONE = "No trip with a stop in that week.";

function daysBack(from: string | undefined, n: number): string[] {
  const start = from && /^\d{4}-\d{2}-\d{2}$/.test(from) ? new Date(`${from}T12:00:00Z`) : new Date();
  const fmt = new Intl.DateTimeFormat("en-CA", { timeZone: config.vaultTimezone });
  return Array.from({ length: n }, (_, k) => fmt.format(new Date(start.getTime() - k * 86_400_000)));
}

/** The newest trip with a stop, from the given day back a week. */
async function latestTrip(from: string | undefined): Promise<TripCard | null> {
  for (const day of daysBack(from, 8)) {
    const { trips } = await api.tripsOn(day);
    const hit = [...trips].reverse().find((t) => t.parts.some((p) => p.kind === "stop"));
    if (hit) return hit;
  }
  return null;
}

export const tryTripCommand = new Composer();

if (process.env.MAZKIR_SANDBOX === "1") {
  tryTripCommand.command("try_stop", async (ctx) => {
    const trip = await latestTrip(ctx.match?.trim());
    if (!trip) return void (await ctx.reply(NONE));
    const stops = trip.parts.filter((p) => p.kind === "stop");
    const stop = stops.find((p) => p.state === "asked") ?? stops[0]!;
    await sendTripScreen(ctx, trip, screenForStop(trip, stop.id));
  });

  tryTripCommand.command("try_home", async (ctx) => {
    const trip = await latestTrip(ctx.match?.trim());
    if (!trip) return void (await ctx.reply(NONE));
    await sendTripScreen(ctx, trip, cardScreen(trip));
  });
}
