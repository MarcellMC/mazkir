import { Composer } from "grammy";
import type { Context } from "grammy";
import type { TripCard, TripEditBody } from "@mazkir/shared-types";
import { api, ApiError } from "../api/client.js";
import { tripCardRich } from "../formatters/trip-card-rich.js";
import {
  stopScreen, nameScreen, timesScreen, splitScreen, tripMenu, notRightScreen, tripNameGuesses, logicalDay,
} from "../formatters/trip-screens-rich.js";
import type { TripScreen } from "../formatters/trip-screens-rich.js";
import { editRichWithPhoto, sendRichWithPhoto } from "../bot-utils/send-rich.js";
import type { RichPhoto } from "../bot-utils/send-rich.js";
import { getMapFileId, mapCacheKey } from "../state/map-file-ids.js";
import { getMapTheme, setMapTheme } from "../state/map-theme.js";
import { takeOpenQuestion, noteOpenQuestion } from "../state/open-question.js";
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
 *  version; otherwise it redraws the current card and sends nothing. */
export const TRIP_CARD_TAP =
  /^tc:([0-9a-f]{8}):(\d+):([a-z0-9]{1,4})(?::([a-z0-9]{1,8}))?(?::([-a-z0-9.]{1,12}))?$/;

const GONE = "That trip is gone";
const STALE = "That trip changed; here it is now";
const FAILED = "❌ That didn't work.";
const TYPE_IT = "Type what it was — your next message is the answer.";
const NO_CHOICE = "That choice is gone; here is the trip now";
const NO_NEXT = "No later trip to join";
const NO_CHANGE = "No change";
const BACKWARDS = "The end must be after the start";
const TRIP_TIMES = "The whole trip's times can't be changed yet: change a stop's times instead";
const IMG = '<img src="tg://photo?id=map"/>';

/** What a tap leads to: a card to draw (and how), or only a toast. */
interface Outcome {
  toast?: string;
  card?: TripCard;
  draw?: (card: TripCard) => TripScreen;
  asNew?: boolean;
  question?: string;
}

const cardScreen = (card: TripCard): TripScreen => ({
  html: tripCardRich(card, { hasMap: false }),
  map: card.has_map ? { view: "trip" } : null,
});

/** The stop screen of the part with this id, or the card when it is gone. */
const stopById = (id: string | undefined) => (card: TripCard): TripScreen => {
  const i = id === undefined ? -1 : card.parts.findIndex((p) => p.id === id);
  return i >= 0 ? stopScreen(card, i) : cardScreen(card);
};

/** Edit ops whose server op and part come from the callback alone. */
const DIRECT: Record<string, string> = {
  ok: "approve", all: "approve", no: "dismiss", rm: "remove_stop", rs: "restore_block",
  pz: "pause", eh: "end_trip_at", un: "undo", st: "split_trip",
};
const NAV = new Set(["ed", "nm", "tt", "sp", "tm", "nr", "bk", "th"]);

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

/** The trip after this one, from its logical day's list (then the next day's). */
async function nextTrip(card: TripCard): Promise<string | undefined> {
  const after = Date.parse(card.left);
  const day = logicalDay(card.left);
  const d = new Date(`${day}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  for (const date of [day, d.toISOString().slice(0, 10)]) {
    const { trips } = await api.tripsOn(date);
    const later = trips
      .filter((t) => t.id !== card.id && t.state !== "dismissed" && Date.parse(t.left) > after)
      .sort((a, b) => Date.parse(a.left) - Date.parse(b.left));
    if (later[0]) return later[0].id;
  }
  return undefined;
}

async function edit(
  id: string, body: TripEditBody, after: (card: TripCard) => TripScreen = cardScreen,
): Promise<Outcome> {
  const res = await api.tripEdit(id, body);
  if (res.ok) return { card: res.card, draw: after, toast: res.toast };
  // A refusal with a card redraws it: it may be another trip's (after a join),
  // and the redrawn buttons address that one.
  if (res.card) return { card: res.card, draw: cardScreen, toast: res.toast };
  return { toast: res.status === 404 ? GONE : res.toast };
}

async function handle(chatId: number | undefined, id: string, version: number, op: string,
  tok: string | undefined, arg: string | undefined): Promise<Outcome> {
  const i = partIndex(tok);
  const part = serverPart(tok);

  if (DIRECT[op]) {
    const body: TripEditBody = { version, op: DIRECT[op]! };
    if (part !== undefined) body.part = part;
    return edit(id, body);
  }

  const card = await api.tripCard(id);
  // A part index, a times draft or a guess index means something only at the
  // version it was drawn for.
  const stale = card.version !== version;

  if (NAV.has(op)) {
    if (stale && (i !== undefined || op === "tt")) return { card, draw: cardScreen, toast: STALE };
    switch (op) {
      case "ed": return tok === "trip" || i === undefined
        ? { card, draw: cardScreen, asNew: tok === "trip" }
        : { card, draw: (c) => stopScreen(c, i) };
      case "nm": return i === undefined ? { card, draw: cardScreen } : { card, draw: (c) => nameScreen(c, i) };
      case "tt": {
        const [ds, de] = draft(arg);
        return { card, draw: (c) => timesScreen(c, i ?? "trip", ds, de) };
      }
      case "sp": return i === undefined ? { card, draw: cardScreen } : { card, draw: (c) => splitScreen(c, i) };
      case "tm": return { card, draw: tripMenu };
      case "nr": return { card, draw: notRightScreen };
      case "th":
        if (chatId !== undefined) setMapTheme(chatId, getMapTheme(chatId) === "dark" ? "light" : "dark");
        return { card, draw: tripMenu };
      default: return { card, draw: cardScreen };
    }
  }

  if (stale) return { card, draw: cardScreen, toast: STALE };
  const p = i !== undefined ? card.parts[i] : undefined;
  if (i !== undefined && !p) return { card, draw: cardScreen, toast: NO_CHOICE };

  if (op === "ty") {
    const question = p
      ? `What was stop ${card.parts.slice(0, i! + 1).filter((q) => q.kind === "stop").length}? [trip ${id} · stop ${p.id}]`
      : `What was this trip? [trip ${id}]`;
    return { toast: TYPE_IT, question };
  }

  const guess = /^a(\d)$/.exec(op);
  if (guess) {
    const k = Number(guess[1]);
    if (tok === "trip") {
      const name = tripNameGuesses(card)[k];
      if (!name) return { card, draw: cardScreen, toast: NO_CHOICE };
      return edit(id, { version, op: "name_trip", part: "trip", args: { name } });
    }
    const name = p?.guesses[k];
    if (!name) return { card, draw: cardScreen, toast: NO_CHOICE };
    return edit(id, { version, op: "name_stop", part: part!, args: { name } }, stopById(p!.id));
  }

  const letter = /^p([a-e])$/.exec(op);
  if (letter) {
    const place = p?.places.find((pl) => pl.letter.toLowerCase() === letter[1]);
    if (!place) return { card, draw: cardScreen, toast: NO_CHOICE };
    return edit(id, { version, op: "name_stop", part: part!, args: { name: place.label } }, stopById(p!.id));
  }

  if (op === "ts") {
    if (tok === "trip") return { toast: TRIP_TIMES };
    if (!p) return { card, draw: cardScreen, toast: NO_CHOICE };
    const [ds, de] = draft(arg);
    if (!ds && !de) return { toast: NO_CHANGE };
    if (Date.parse(p.end) + de * 60_000 <= Date.parse(p.start) + ds * 60_000) return { toast: BACKWARDS };
    const args: Record<string, unknown> = {};
    if (ds) args.start = shiftIso(p.start, ds);
    if (de) args.end = shiftIso(p.end, de);
    return edit(id, { version, op: "set_stop_times", part: part!, args }, stopById(p.id));
  }

  if (op === "sa") {
    const m = Number(arg);
    if (!p || !Number.isInteger(m) || m <= 0) return { card, draw: cardScreen, toast: NO_CHOICE };
    return edit(id, { version, op: "split_stop", part: part!, args: { at: shiftIso(p.start, m) } }, stopById(p.id));
  }

  if (op === "jn") {
    if (tok === "trip") {
      const other = await nextTrip(card);
      if (!other) return { toast: NO_NEXT };
      return edit(id, { version, op: "join_trips", part: "trip", args: { other_trip_id: other } });
    }
    let j = -1;
    for (let k = i! - 1; k >= 0; k--) {
      const q = card.parts[k]!;
      if (q.kind === "stop" && q.state !== "dismissed") { j = k; break; }
    }
    if (j < 0) return { card, draw: cardScreen, toast: NO_CHOICE };
    return edit(id, { version, op: "merge_stops", part: part!, args: { stop_ids: [`#${j}`] } });
  }

  return { toast: FAILED };
}

/** The map for a screen: the cached file_id when Telegram has it, else the PNG.
 *  A missing or failed map draws the card without one. */
async function photoFor(chatId: number | undefined, card: TripCard, map: TripScreen["map"]): Promise<RichPhoto | null> {
  if (!map || !card.has_map) return null;
  const stop = map.view === "stop" ? card.parts[map.part]?.id : null;
  if (stop === undefined) return null;
  const theme = chatId !== undefined ? getMapTheme(chatId) : "light";
  const key = mapCacheKey(card.id, card.version, map.view, stop, theme);
  if (getMapFileId(key)) return { key };
  try {
    const bytes = await api.tripMap(card.id, map.view, stop, theme);
    return bytes ? { key, bytes } : null;
  } catch (err) {
    logger.warn({ event_type: "trip_map_failed", err_type: errType(err) }, "trip_map_failed");
    return null;
  }
}

async function draw(ctx: Context, out: Outcome): Promise<void> {
  const card = out.card!;
  const screen = (out.draw ?? cardScreen)(card);
  // The screens lead with the image tag themselves; the send adds it with the media.
  const html = screen.html.startsWith(IMG) ? screen.html.slice(IMG.length) : screen.html;
  const photo = await photoFor(ctx.chat?.id, card, screen.map);
  if (out.asNew) await sendRichWithPhoto(ctx, html, photo);
  else await editRichWithPhoto(ctx, html, photo);
}

export const tripCardHandlers = new Composer();

tripCardHandlers.callbackQuery(TRIP_CARD_TAP, async (ctx) => {
  const [, id, v, op, tok, arg] = ctx.match! as unknown as [string, string, string, string, string?, string?];
  const chatId = ctx.chat?.id;
  let out: Outcome;
  try {
    out = await handle(chatId, id, Number(v), op, tok, arg);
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

  try {
    await ctx.answerCallbackQuery(out.toast ? { text: out.toast } : undefined);
  } catch (err) {
    logger.warn({ event_type: "trip_card_answer_failed", err_type: errType(err) }, "trip_card_answer_failed");
  }

  // A redraw is an edit or a send, and either clears the open question
  // (bot.ts, dropPerMessageHints): whatever was pending is put back after.
  const pending = chatId !== undefined ? takeOpenQuestion(chatId) : undefined;
  try {
    if (out.card) await draw(ctx, out);
  } catch (err) {
    markActiveSpanError(err);
    logger.warn({ event_type: "trip_card_redraw_failed", op, err_type: errType(err) }, "trip_card_redraw_failed");
  } finally {
    if (chatId !== undefined) {
      const question = out.question ?? pending;
      if (question !== undefined) noteOpenQuestion(chatId, question);
    }
  }
});
