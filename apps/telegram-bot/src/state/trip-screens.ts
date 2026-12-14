/**
 * Which trip each menu message shows, and where you opened it from, so an
 * answer goes back to the screen you were in (owner, 2026-12-14: "after
 * renaming the stop don't show the current outdated menu, rather bring back
 * the menu I was in before").
 *
 * Two readers:
 *  - a tap that names, pauses or removes a stop returns the message to its
 *    origin: the /day it was opened over, or the trip's card;
 *  - a typed answer ("✎ Type it", then a message) changes the trip through the
 *    agent, and the bot redraws the message that asked, instead of sending the
 *    old-style trip receipt under the reply and leaving that message stale.
 *
 * In memory, like open-question.ts: after a restart a message has no origin,
 * and an answer then stays on the stop's screen, as before.
 */

export type Origin = { kind: "day"; date: string } | { kind: "card" };

export interface TripScreenShown {
  messageId: number;
  /** The trip's first eight hex characters, as in a `tc:` callback. */
  trip8: string;
  origin?: Origin;
  at: number;
}

/** How long a typed answer may still redraw the message that asked. */
export const SCREEN_TTL_MS = 60 * 60 * 1000;
const PER_CHAT = 8;

const shown = new Map<number, TripScreenShown[]>();

/** This message now shows that trip. An origin given replaces the one held;
 *  none keeps it (a crumb or a deeper screen does not change where you came from). */
export function noteTripScreen(
  chatId: number,
  messageId: number,
  trip8: string,
  origin?: Origin,
  now: number = Date.now(),
): void {
  const list = (shown.get(chatId) ?? []).filter((s) => s.messageId !== messageId);
  const prev = shown.get(chatId)?.find((s) => s.messageId === messageId);
  const keep = prev && prev.trip8 === trip8 ? prev.origin : undefined;
  list.push({ messageId, trip8, origin: origin ?? keep, at: now });
  shown.set(chatId, list.slice(-PER_CHAT));
}

/** Where the trip screen in this message was opened from, if known. */
export function originOf(chatId: number, messageId: number): Origin | undefined {
  return shown.get(chatId)?.find((s) => s.messageId === messageId)?.origin;
}

/** The newest message showing this trip, if it was drawn within the TTL. */
export function screenFor(chatId: number, tripId: string, now: number = Date.now()): TripScreenShown | undefined {
  const trip8 = tripId.slice(0, 8);
  const hits = (shown.get(chatId) ?? []).filter((s) => s.trip8 === trip8 && now - s.at <= SCREEN_TTL_MS);
  return hits[hits.length - 1];
}

/** Test seam. Never called in production. */
export function resetTripScreens(): void {
  shown.clear();
}
