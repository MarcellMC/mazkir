import { Composer } from "grammy";
import type { Context } from "grammy";
import type { TripCard, TripEditBody } from "@mazkir/shared-types";
import { api, ApiError } from "../api/client.js";
import { tripCardRich } from "../formatters/trip-card-rich.js";
import {
  stopScreen, stopEditScreen, timesScreen, splitScreen, tripMenu, notRightScreen, tripNameGuesses, logicalDay, renameScreen,
  prevStopIndex,
} from "../formatters/trip-screens-rich.js";
import type { TripScreen } from "../formatters/trip-screens-rich.js";
import { editRichWithPhoto, sendRichWithPhoto } from "../bot-utils/send-rich.js";
import type { RichPhoto } from "../bot-utils/send-rich.js";
import { getMapFileId, mapCacheKey } from "../state/map-file-ids.js";
import { getMapTheme, setMapTheme } from "../state/map-theme.js";
import { takeOpenQuestion, noteOpenQuestion, peekOpenQuestion } from "../state/open-question.js";
import { setTyping, getTyping, clearTyping } from "../state/typing.js";
import { withTyping, typeTarget } from "../formatters/trip-tree.js";
import type { TypeKind } from "../formatters/trip-tree.js";
import { noteTripScreen, originOf, screenFor } from "../state/trip-screens.js";
import type { Origin } from "../state/trip-screens.js";
import { rerender } from "./day-actions.js";
import { markActiveSpanError } from "../tracing-utils.js";
import { logger } from "../logger.js";

/** Taps on the trip card and its screens (trip card spec §6.1), as
 *  `tc:<trip8>:<version>:<op>[:<part>[:<arg>]]`. The op table is the header
 *  of formatters/trip-screens-rich.ts; a part is `p<i>` (an index into
 *  card.parts at that version) or `trip`, and goes to the server as `#<i>`.
 *
 *  Navigation fetches the card and draws locally. An edit is sent at the
 *  callback's version, so a tap on an old message is refused by the server
 *  (409, with the current card) rather than landing on a part that moved.
 *  An edit whose arguments come from the card (a guess, a place, times, the
 *  stop before) reads them from the card only when it is still at that
 *  version; otherwise it redraws the current card and sends nothing.
 *
 *  The edit step is `applyTripTap`, exported with `parseTripTap` so /day's
 *  `td:` taps (same grammar, Task 15) apply edits exactly as the card does
 *  and only redraw differently. */
export const TRIP_CARD_TAP =
  /^tc:([0-9a-f]{8}):(\d+):([a-z0-9]{1,4})(?::([a-z0-9]{1,8}))?(?::([-a-z0-9.]{1,12}))?$/;

const GONE = "That trip is gone";
const STALE = "That trip changed; here it is now";
const FAILED = "❌ That didn't work.";
const TYPE_IT = "Type what it was — your next message is the answer.";
const NO_CHOICE = "That choice is gone; here is the trip now";
const NO_NEXT = "No later trip to join";
const NOT_A_STOP = "That is a leg, not a stop";
const PART_GONE = "That part is gone; here is the trip now";
const NO_CHANGE = "No change";
const BACKWARDS = "The end must be after the start";
const IMG = '<img src="tg://photo?id=map"/>';

/** The same grammar under either prefix: `tc:` (the card) or `td:` (✓/✕ drawn in /day). */
const ANY_TAP =
  /^t[cd]:([0-9a-f]{8}):(\d+):([a-z0-9]{1,4})(?::([a-z0-9]{1,8}))?(?::([-a-z0-9.]{1,12}))?$/;

export interface TripTap { id: string; version: number; op: string; part?: string; arg?: string }

/** A `tc:` or `td:` callback, or null when it breaks the grammar. */
export function parseTripTap(data: string): TripTap | null {
  const m = ANY_TAP.exec(data);
  if (!m) return null;
  return { id: m[1]!, version: Number(m[2]), op: m[3]!, part: m[4], arg: m[5] };
}

/** What an edit tap did. `card` is the card to draw now (the server's, which
 *  after a join can be another trip's), or null when there is none; `applied`
 *  is false for a refusal or for a tap that sent nothing; `partId` is the
 *  addressed part's id at the tap's version, when it was read. */
export interface TripTapResult {
  card: TripCard | null;
  /** null when the server applied the edit and had nothing to say. */
  toast: string | null;
  gone?: boolean;
  applied: boolean;
  partId?: string;
}

/** The server op of each edit whose op and part come from the callback alone. */
const DIRECT: Record<string, string> = {
  ok: "approve", all: "approve", no: "dismiss", rm: "remove_stop", rs: "restore_block",
  pz: "pause", un: "undo", st: "split_trip",
};
/** Edits whose arguments are read from the card at the tap's version. */
const FROM_CARD = /^(a\d|p[a-e]|ts|sa|jn)$/;
const NAV = new Set(["ed", "se", "nm", "tt", "sp", "tm", "nr", "bk", "th", "rn"]);

export function isTripEdit(op: string): boolean {
  return op in DIRECT || FROM_CARD.test(op);
}

function partIndex(tok: string | undefined): number | undefined {
  const m = tok ? /^p(\d{1,3})$/.exec(tok) : null;
  return m ? Number(m[1]) : undefined;
}

function serverPart(tok: string | undefined): string | undefined {
  if (tok === "trip") return "trip";
  const i = partIndex(tok);
  return i === undefined ? undefined : `#${i}`;
}

function draft(arg: string | undefined): [number, number] {
  const m = arg ? /^(-?\d{1,4})\.(-?\d{1,4})$/.exec(arg) : null;
  return m ? [Number(m[1]), Number(m[2])] : [0, 0];
}

/** An ISO moment moved by `deltaMin`, written in its own offset. */
export function shiftIso(iso: string, deltaMin: number): string {
  const m = /([+-])(\d\d):(\d\d)$/.exec(iso);
  const off = m ? (m[1] === "-" ? -1 : 1) * (Number(m[2]) * 60 + Number(m[3])) : 0;
  const wall = new Date(Date.parse(iso) + (deltaMin + off) * 60_000).toISOString().slice(0, 19);
  return wall + (m ? `${m[1]}${m[2]}:${m[3]}` : "Z");
}

function errType(err: unknown): string {
  return err instanceof Error ? err.name : typeof err;
}

type TripApi = Pick<typeof api, "tripCard" | "tripsOn" | "tripEdit">;

/** The closed trip that began first after this one came back, from the day
 *  lists (its logical day, then the next): what `join_trips` accepts, since the
 *  server needs both closed and `left >= back`. The lists leave out a trip
 *  already joined into another. None for a trip still out. */
async function nextTrip(client: TripApi, card: TripCard): Promise<string | undefined> {
  if (card.open || !card.back) return undefined;
  const back = Date.parse(card.back);
  const day = logicalDay(card.left);
  const d = new Date(`${day}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  for (const date of [day, d.toISOString().slice(0, 10)]) {
    const { trips } = await client.tripsOn(date);
    const later = trips
      .filter((t) => t.id !== card.id && !t.open && t.back && t.state !== "dismissed" && Date.parse(t.left) >= back)
      .sort((a, b) => Date.parse(a.left) - Date.parse(b.left));
    if (later[0]) return later[0].id;
  }
  return undefined;
}

/** A card fetched for `id` is the one the tap was drawn on: the same trip
 *  (a joined trip's card is the other trip's) at the same version. */
function sameCard(card: TripCard, id: string, version: number): boolean {
  return card.id.slice(0, 8) === id && card.version === version;
}

async function send(client: TripApi, id: string, body: TripEditBody, partId?: string): Promise<TripTapResult> {
  const res = await client.tripEdit(id, body);
  if (res.ok) return { card: res.card, toast: res.toast, applied: true, partId };
  if (res.card) return { card: res.card, toast: res.toast, applied: false };
  return res.status === 404
    ? { card: null, toast: GONE, gone: true, applied: false }
    : { card: null, toast: res.toast, applied: false };
}

async function editStep(client: TripApi, tap: TripTap): Promise<TripTapResult> {
  const { id, version, op, part: tok, arg } = tap;
  const i = partIndex(tok);
  const part = serverPart(tok);

  if (op in DIRECT) {
    const body: TripEditBody = { version, op: DIRECT[op]! };
    if (part !== undefined) body.part = part;
    return send(client, id, body);
  }
  if (!FROM_CARD.test(op)) return { card: null, toast: FAILED, applied: false };

  // A guess index, a place letter, a draft or "the stop before" means
  // something only at the version it was drawn for: never read it off a newer card.
  const card = await client.tripCard(id);
  if (!sameCard(card, id, version)) return { card, toast: STALE, applied: false };
  const p = i !== undefined ? card.parts[i] : undefined;
  const missing: TripTapResult = { card, toast: NO_CHOICE, applied: false };
  // Everything below that addresses a part is stop-only on the server.
  if (p && p.kind !== "stop") return { card, toast: NOT_A_STOP, applied: false };

  const guess = /^a(\d)$/.exec(op);
  if (guess) {
    const k = Number(guess[1]);
    if (tok === "trip") {
      const name = tripNameGuesses(card)[k];
      return name ? send(client, id, { version, op: "name_trip", part: "trip", args: { name } }) : missing;
    }
    const name = p?.guesses[k];
    return name ? send(client, id, { version, op: "name_stop", part: part!, args: { name, ...(p?.place && p.place_how === "at" ? { place: p.place } : {}) } }, p!.id) : missing;
  }

  const letter = /^p([a-e])$/.exec(op);
  if (letter) {
    const place = p?.places.find((pl) => pl.letter.toLowerCase() === letter[1]);
    // The server looks the letter up, names the stop and learns the place (with its map id).
    return place ? send(client, id, { version, op: "name_stop", part: part!, args: { letter: letter[1] } }, p!.id) : missing;
  }

  if (op === "ts") {
    if (!p) return missing;
    const [ds, de] = draft(arg);
    if (!ds && !de) return { card: null, toast: NO_CHANGE, applied: false };
    if (Date.parse(p.end) + de * 60_000 <= Date.parse(p.start) + ds * 60_000) {
      return { card: null, toast: BACKWARDS, applied: false };
    }
    const args: Record<string, unknown> = {};
    if (ds) args.start = shiftIso(p.start, ds);
    if (de) args.end = shiftIso(p.end, de);
    return send(client, id, { version, op: "set_stop_times", part: part!, args }, p.id);
  }

  if (op === "sa") {
    const m = Number(arg);
    if (!p || !Number.isInteger(m) || m <= 0) return missing;
    // The server names the halves `<id>a` and `<id>b`; the first is the one to show.
    return send(client, id, { version, op: "split_stop", part: part!, args: { at: shiftIso(p.start, m) } }, `${p.id}a`);
  }

  // jn
  if (tok === "trip") {
    const other = await nextTrip(client, card);
    if (!other) return { card: null, toast: NO_NEXT, applied: false };
    return send(client, id, { version, op: "join_trips", part: "trip", args: { other_trip_id: other } });
  }
  if (i === undefined || !p) return missing;
  const j = prevStopIndex(card, i);
  if (j < 0) return missing;
  return send(client, id, { version, op: "merge_stops", part: part!, args: { stop_ids: [`#${j}`] } });
}

/** One edit tap, applied with no redraw: the card's handler and /day's `td:`
 *  taps (Task 15) both go through here, so the two cannot drift. A trip that
 *  is gone answers `gone`; any other failure throws (ApiError or network). */
export async function applyTripTap(client: TripApi, tap: TripTap): Promise<TripTapResult> {
  try {
    return await editStep(client, tap);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return { card: null, toast: GONE, gone: true, applied: false };
    throw err;
  }
}

/** What a tap leads to: a card to draw (and how), /day to redraw, or only a toast. */
interface Outcome {
  toast?: string | null;
  card?: TripCard;
  draw?: (card: TripCard) => TripScreen;
  /** Redraw /day for this date instead of a trip screen: where the answer goes back to. */
  day?: string;
  question?: string;
  /** ✎ pressed again: stop waiting, and do not put the question back. */
  dropQuestion?: boolean;
  /** drawn right after this one (Rename's suggestions, once they arrive). */
  followUp?: () => Promise<Outcome>;
}

/** Answers to "what was this stop": a guess, a map letter, a pause or a removal.
 *  Each goes back to where the stop was opened from (owner, 2026-12-14). */
const ANSWER = /^(a\d|p[a-e]|pz|rm)$/;

export const cardScreen = (card: TripCard): TripScreen => ({
  html: tripCardRich(card, { hasMap: false }),
  map: card.has_map ? { view: "trip" } : null,
});

/** The stop screen of the part with this id, or the card when it is gone. */
const stopById = (id: string | undefined) => (card: TripCard): TripScreen => {
  const i = id === undefined ? -1 : card.parts.findIndex((p) => p.id === id);
  return i >= 0 ? stopScreen(card, i) : cardScreen(card);
};

const STOP_ID = /^s\d{1,7}$/;

/** A tap from a stop's own screen names the stop by id (`stopTok`): re-read the
 *  card and address that stop by its index now, at the current version. Leaving
 *  the stop bumps the version, and a question answered after walking on must
 *  still land (owner's main flow; final review). `gone` when the stop is not on
 *  the card any more (removed, merged, or the trip joined into another). */
async function rebase(tap: TripTap): Promise<{ tap: TripTap } | { gone: TripCard }> {
  if (!tap.part || !STOP_ID.test(tap.part)) return { tap };
  const card = await api.tripCard(tap.id);
  const i = card.id.slice(0, 8) === tap.id ? card.parts.findIndex((p) => p.id === tap.part && p.kind === "stop") : -1;
  return i < 0 ? { gone: card } : { tap: { ...tap, version: card.version, part: `p${i}` } };
}

async function handle(chatId: number | undefined, drawnTap: TripTap, messageId?: number): Promise<Outcome> {
  const based = await rebase(drawnTap);
  if ("gone" in based) return { card: based.gone, draw: cardScreen, toast: PART_GONE };
  const tap = based.tap;
  const { op, part: tok, arg } = tap;
  const i = partIndex(tok);

  if (isTripEdit(op)) {
    const r = await applyTripTap(api, tap);
    if (!r.card) return { toast: r.toast };
    const from = r.applied && ANSWER.test(op) && tok !== "trip" && chatId !== undefined && messageId !== undefined
      ? originOf(chatId, messageId) : undefined;
    if (from?.kind === "day") return { card: r.card, toast: r.toast, day: from.date };
    if (from?.kind === "card") {
      // the next stop that still asks, else the card.
      const next = r.card.parts.findIndex((q) => q.kind === "stop" && q.state === "asked");
      return { card: r.card, toast: r.toast, draw: next >= 0 ? (c) => stopScreen(c, next) : cardScreen };
    }
    // A named, retimed or split stop stays on its own screen; anything else,
    // and every refusal, shows the whole card.
    return { card: r.card, toast: r.toast, draw: r.applied && r.partId ? stopById(r.partId) : cardScreen };
  }

  const card = await api.tripCard(tap.id);
  // A part index or a times draft means something only on the card it was drawn on.
  if (!sameCard(card, tap.id, tap.version) && (i !== undefined || op === "tt" || op === "ty")) {
    return { card, draw: cardScreen, toast: STALE };
  }
  const p = i !== undefined ? card.parts[i] : undefined;
  // A leg has no stop screen, stop map or name to type: show the trip.
  if (p && p.kind !== "stop" && op !== "tm" && op !== "nr" && op !== "bk" && op !== "th" && op !== "rn") {
    return { card, draw: cardScreen, toast: NOT_A_STOP };
  }

  if (op === "ty") {
    if (i !== undefined && !p) return { card, draw: cardScreen, toast: NO_CHOICE };
    // ✎ is a toggle on the screen it sits on.
    const kind: TypeKind = (["s", "c", "r", "t", "x"] as const).find((k) => k === arg) ?? (p ? "s" : "c");
    const n = p ? card.parts.slice(0, i! + 1).filter((q) => q.kind === "stop").length : 0;
    const ref = p ? `[trip ${tap.id} · stop ${p.id}]` : `[trip ${tap.id}]`;
    const question = kind === "t" && p ? `What were the times of stop ${n}? ${ref}`
      : kind === "x" && p ? `When did the second part of stop ${n} begin? ${ref}`
      : p && kind === "s" ? `What was stop ${n}? ${ref}`
      : `What was this trip? [trip ${tap.id}]`;
    const target = typeTarget(kind, p?.id);
    let screen: (c: TripCard) => TripScreen = cardScreen;
    let shown = card;
    if (kind === "s" && i !== undefined) screen = (c) => stopScreen(c, i);
    else if (kind === "t" && i !== undefined) screen = (c) => timesScreen(c, i, 0, 0);
    else if (kind === "x" && i !== undefined) screen = (c) => splitScreen(c, i);
    else if (kind === "r") { shown = await api.tripNames(tap.id).catch(() => card); screen = renameScreen; }
    const held = chatId !== undefined ? getTyping(chatId) : undefined;
    if (chatId !== undefined && held && held.messageId === messageId && held.trip8 === tap.id
        && held.target === target && peekOpenQuestion(chatId) === held.question) {
      clearTyping(chatId);
      return { card: shown, draw: screen, toast: "Stopped waiting", dropQuestion: true };
    }
    if (chatId !== undefined && messageId !== undefined) setTyping(chatId, { messageId, trip8: tap.id, target, question });
    return { card: shown, draw: screen, toast: TYPE_IT, question };
  }
  if (op === "rp") {
    // every stop that still asks becomes a pause, one edit each.
    let c = card;
    let done = 0;
    for (;;) {
      const k = c.parts.findIndex((q) => q.kind === "stop" && q.state === "asked");
      if (k < 0) break;
      const res = await api.tripEdit(tap.id, { version: c.version, op: "pause", part: `#${k}` });
      if (!res.ok || !res.card) {
        if (res.card) c = res.card;          // refused (the trip moved on): show it as it is now
        break;
      }
      c = res.card;
      done += 1;
    }
    return { card: c, draw: cardScreen, toast: done ? `${done} marked as pauses` : "Nothing to mark" };
  }
  if (!NAV.has(op)) return { toast: FAILED };

  switch (op) {
    case "ed": return tok === "trip" || i === undefined
      ? { card, draw: cardScreen }
      : { card, draw: (c) => stopScreen(c, i) };
    // The name screen is folded into the stop screen; an old message's ✎ still lands there.
    case "nm": return i === undefined ? { card, draw: cardScreen } : { card, draw: (c) => stopScreen(c, i) };
    case "se": return i === undefined ? { card, draw: cardScreen } : { card, draw: (c) => stopEditScreen(c, i) };
    case "tt": {
      // Only a stop has a times screen (R25).
      if (i === undefined) return { card, draw: cardScreen };
      const [ds, de] = draft(arg);
      return { card, draw: (c) => timesScreen(c, i, ds, de) };
    }
    case "sp": return i === undefined ? { card, draw: cardScreen } : { card, draw: (c) => splitScreen(c, i) };
    case "tm":
    case "th": {
      if (op === "th" && chatId !== undefined) setMapTheme(chatId, getMapTheme(chatId) === "dark" ? "light" : "dark");
      // ◐ sits under the card's map now, so it redraws the card.
      if (op === "th") return { card, draw: cardScreen };
      const hasNextTrip = await nextTrip(api, card).then(Boolean, (err) => {
        logger.warn({ event_type: "trip_card_next_trip_failed", err_type: errType(err) }, "trip_card_next_trip_failed");
        return false;
      });
      return { card, draw: (c) => tripMenu(c, { hasNextTrip }) };
    }
    case "nr": return { card, draw: notRightScreen };
    case "rn": {
      // one model call when Rename opens; the server keeps the answer for this version.
      // draw at once; the suggestions come in when the model answers.
      return {
        card, draw: (c) => renameScreen(c, { loading: true }),
        followUp: async () => ({ card: await api.tripNames(tap.id).catch(() => card), draw: renameScreen }),
      };
    }
    default: return { card, draw: cardScreen };
  }
}

/** The map for a screen: the cached file_id when Telegram has it, else the PNG.
 *  A missing or failed map draws the card without one. */
async function photoFor(chatId: number | undefined, card: TripCard, map: TripScreen["map"]): Promise<RichPhoto | null> {
  if (!map || !card.has_map) return null;
  const stop = map.view === "stop" ? card.parts[map.part]?.id : null;
  if (stop === undefined) return null;
  const theme = chatId !== undefined ? getMapTheme(chatId) : "light";
  const key = mapCacheKey(card.id, card.version, map.view, stop, theme);
  // An open trip's new points do not bump its version, so its cached image may be behind.
  if (!card.open && getMapFileId(key)) return { key };
  try {
    const bytes = await api.tripMap(card.id, map.view, stop, theme);
    return bytes ? { key, bytes } : null;
  } catch (err) {
    logger.warn({ event_type: "trip_map_failed", err_type: errType(err) }, "trip_map_failed");
    return null;
  }
}

/** A trip screen sent as a new message, led by its map: the question at a stop
 *  opens on the stop's screen and the message when you are home on the card
 *  (trip messages spec §1–2). Taps on it then edit it in place, as on the card. */
export async function sendTripScreen(ctx: Context, card: TripCard, screen: TripScreen, origin?: Origin): Promise<void> {
  const html = screen.html.startsWith(IMG) ? screen.html.slice(IMG.length) : screen.html;
  const photo = await photoFor(ctx.chat?.id, card, screen.map);
  const sent = await sendRichWithPhoto(ctx, html, photo);
  const chatId = ctx.chat?.id;
  if (chatId !== undefined && sent?.message_id !== undefined) noteTripScreen(chatId, sent.message_id, card.id.slice(0, 8), origin);
}

/** `ctx`, but editing the message `messageId` rather than the one it came with:
 *  a typed answer arrives as a new message, and the screen to redraw is the
 *  one that asked. */
function atMessage(ctx: Context, chatId: number, messageId: number): Context {
  const at = Object.create(ctx) as Context;
  (at as unknown as { editMessageText: unknown }).editMessageText = (text: unknown, other?: unknown) =>
    ctx.api.editMessageText(chatId, messageId, text as never, other as never);
  return at;
}

/** After a typed answer changed a trip (the agent's `edit_trip`), show the trip
 *  where the question was asked: the message that shows it goes back to where
 *  it was opened from (its /day, else the card), in place; with no such
 *  message, the card is sent. False when the card cannot be had, so the
 *  caller sends the old-style receipt instead (owner, 2026-12-14). */
export async function showTripAfterTypedAnswer(ctx: Context, chatId: number, tripId: string): Promise<boolean> {
  try {
    const shown = screenFor(chatId, tripId);
    if (shown?.origin?.kind === "day") {
      await rerender(atMessage(ctx, chatId, shown.messageId), shown.origin.date);
      return true;
    }
    const card = await api.tripCard(tripId);
    if (shown) {
      await draw(atMessage(ctx, chatId, shown.messageId), { card, draw: cardScreen });
      noteTripScreen(chatId, shown.messageId, card.id.slice(0, 8));
      return true;
    }
    await sendTripScreen(ctx, card, cardScreen(card), { kind: "card" });
    return true;
  } catch (err) {
    markActiveSpanError(err);
    logger.warn({ event_type: "trip_typed_redraw_failed", err_type: errType(err) }, "trip_typed_redraw_failed");
    return false;
  }
}

/** The stop screen for a stop id, or the card when that stop is gone (removed or merged meanwhile). */
export function screenForStop(card: TripCard, stopId: string | null | undefined): TripScreen {
  return stopById(stopId ?? undefined)(card);
}

async function draw(ctx: Context, out: Outcome, armed?: string): Promise<void> {
  const card = out.card!;
  // ✎ draws pressed while this message's awaited value is still the open question.
  const chatId = ctx.chat?.id;
  const held = chatId !== undefined ? getTyping(chatId) : undefined;
  const on = held && armed !== undefined && held.question === armed
    && held.messageId === ctx.callbackQuery?.message?.message_id ? { trip8: held.trip8, target: held.target } : null;
  const screen = withTyping(on, () => (out.draw ?? cardScreen)(card));
  // The screens lead with the image tag themselves; the send adds it with the media.
  const html = screen.html.startsWith(IMG) ? screen.html.slice(IMG.length) : screen.html;
  const photo = await photoFor(ctx.chat?.id, card, screen.map);
  await editRichWithPhoto(ctx, html, photo);
}

/** Draw `out` (an edit or a send, either of which clears the open question:
 *  bot.ts, dropPerMessageHints) and put back what was pending after, or the
 *  question the tap asks. Shared by the `tc:` handler and `openScreen`. */
async function drawKeepingQuestion(ctx: Context, out: Outcome): Promise<void> {
  const chatId = ctx.chat?.id;
  const pending = chatId !== undefined ? takeOpenQuestion(chatId) : undefined;
  const armed = out.question ?? (out.dropQuestion ? undefined : pending);
  try {
    if (out.day) await rerender(ctx, out.day);
    else if (out.card) await draw(ctx, out, armed);
  } finally {
    if (chatId !== undefined) {
      const question = armed;
      if (question !== undefined) noteOpenQuestion(chatId, question);
    }
  }
}

async function answer(ctx: Context, toast: string | null | undefined): Promise<void> {
  try {
    await ctx.answerCallbackQuery(toast ? { text: toast } : undefined);
  } catch (err) {
    logger.warn({ event_type: "trip_card_answer_failed", err_type: errType(err) }, "trip_card_answer_failed");
  }
}

/** A screen of the trip (a stop, its name) drawn over /day in the same message:
 *  /day's `td:` ✎ and name taps draw exactly what the card would, and every
 *  screen's "↑ <day>" crumb draws the day back (owner, 2026-12-09: one menu
 *  message, not a new one per edit; replaces rulings R26, R29).
 *  The tap is answered once, after the draw: with the error toast when the
 *  draw fails. A failed fetch throws before anything is answered, so the
 *  caller answers it. */
export async function openScreen(ctx: Context, tap: TripTap, origin?: Origin): Promise<void> {
  const chatId = ctx.chat?.id;
  const messageId = ctx.callbackQuery?.message?.message_id;
  const out = await handle(chatId, tap, messageId);
  let toast = out.toast;
  try {
    await drawKeepingQuestion(ctx, out);
    if (chatId !== undefined && messageId !== undefined) noteTripScreen(chatId, messageId, tap.id, origin);
  } catch (err) {
    markActiveSpanError(err);
    logger.warn({ event_type: "trip_day_open_failed", op: tap.op, err_type: errType(err) }, "trip_day_open_failed");
    toast = FAILED;
  }
  await answer(ctx, toast);
}

export const tripCardHandlers = new Composer();

tripCardHandlers.callbackQuery(TRIP_CARD_TAP, async (ctx) => {
  const tap = parseTripTap(ctx.callbackQuery.data)!;
  const op = tap.op;
  const chatId = ctx.chat?.id;
  const messageId = ctx.callbackQuery.message?.message_id;
  let out: Outcome;
  try {
    out = await handle(chatId, tap, messageId);
  } catch (err) {
    markActiveSpanError(err);
    const gone = err instanceof ApiError && err.status === 404;
    logger.warn({ event_type: "trip_card_tap_failed", op, gone, err_type: errType(err) }, "trip_card_tap_failed");
    try {
      await ctx.answerCallbackQuery({ text: gone ? GONE : FAILED });
    } catch {
      // already answered; the original failure is the one that matters
    }
    return;
  }

  await answer(ctx, out.toast);

  try {
    await drawKeepingQuestion(ctx, out);
    if (out.followUp) await drawKeepingQuestion(ctx, await out.followUp());
    // The card's ✎ on a part (`p<i>`) or its crumb back to the card makes the
    // card where you came from; a stop's own crumb (`s<n>`) keeps what was held.
    const fromCard = (op === "ed" && /^p\d+$/.test(tap.part ?? "")) || op === "bk";
    if (chatId !== undefined && messageId !== undefined) {
      noteTripScreen(chatId, messageId, tap.id, fromCard ? { kind: "card" } : undefined);
    }
  } catch (err) {
    markActiveSpanError(err);
    logger.warn({ event_type: "trip_card_redraw_failed", op, err_type: errType(err) }, "trip_card_redraw_failed");
  }
});
