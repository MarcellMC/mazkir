/** The trip card's other screens. Callback ops used here (grammar in
 *  trip-tree.ts `cb`; a part is `p<i>` or `trip`), for Task 14's handler:
 *
 *   bk            part-less    back to the trip card
 *   ed  p<i>      open that stop's screen (also used by "not right")
 *   ok  p<i>      ✓ Right (approve the stop)
 *   nm  p<i>      open the name screen
 *   tt  p<i>      [arg <ds>.<de>]  open the times screen with that draft
 *                 (signed minutes); the nudge buttons are this op too
 *   ts  p<i>      arg <ds>.<de>    save the times draft
 *                 (no `trip` part: the server has no op for the whole trip's
 *                 times, ruling R25, so no screen offers them)
 *   sp  p<i>      open the split screen
 *   sa  p<i> arg <min>   split at <min> minutes after the stop's start
 *   jn  p<i>      join the stop with the immediately previous stop (offered
 *                 only when that stop is not ✕'d: merge_stops needs neighbours)
 *   jn  trip      join the trip with the next trip (offered only on a closed
 *                 trip with a closed trip after it: tripMenu's hasNextTrip)
 *
 *  Every op on a `p<i>` above except ok/no/rs is stop-only: no screen draws it
 *  for a leg, and a leg has no stop screen or stop map.
 *   rm  p<i>      remove (not a stop)
 *   rs  p<i>      restore a removed stop
 *   pz  p<i>      just a pause
 *   a<i> p<i>|trip   pick guess i (stop: part.guesses[i]; trip: tripNameGuesses(card)[i])
 *   p<L> p<i>     pick map place with letter L (pa..pe), as lettered on the pin
 *   ty  p<i>|trip type a name (arms the open question)
 *   tm  trip      open the trip menu
 *   st  p<i>      split the trip so a new trip starts after this stop
 *   no  trip      dismiss the trip (not a trip at all)
 *   nr  trip      open the "what's not right" screen
 *   th  trip      toggle the map theme (◐)
 *   day:<date>    (not tc:) the day view: the first step of every screen's breadcrumbs
 */
import type { TripCard, TripCardPart } from "@mazkir/shared-types";
import { config } from "../config.js";
import { escapeHtml } from "./telegram.js";
import { cellButtons } from "./rich-buttons.js";
import { btn, cb, tgTime } from "./trip-tree.js";
import { breadcrumbs, longDay } from "./breadcrumbs.js";
import type { Crumb } from "./breadcrumbs.js";

export interface TripScreen {
  html: string;
  map: { view: "stop"; part: number } | { view: "trip" } | null;
}

const MAP = '<img src="tg://photo?id=map"/>';
const PAUSE_NAMES = new Set(["Just a pause", "Home"]);

function partIndex(card: TripCard, part: number | string): number {
  return typeof part === "number" ? part : card.parts.findIndex((p) => p.id === part);
}

/** The logical day of a moment: a day ends at 05:00 in the vault timezone. */
export function logicalDay(iso: string): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: config.vaultTimezone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", hourCycle: "h23",
  }).formatToParts(new Date(Date.parse(iso)));
  const get = (t: string) => Number(parts.find((x) => x.type === t)?.value);
  const d = new Date(Date.UTC(get("year"), get("month") - 1, get("day")));
  if (get("hour") < 5) d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}

/** The calendar day of a moment in the vault timezone: the /day a trip is drawn
 *  on (ruling R30 places a trip on the calendar day it left). */
export function calendarDay(iso: string): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: config.vaultTimezone, year: "numeric", month: "2-digit", day: "2-digit",
  }).format(new Date(Date.parse(iso)));
}

/** Wall-clock HH:MM of an ISO moment shifted by `deltaMin`, in the ISO's own offset. */
function hm(iso: string, deltaMin = 0): string {
  const m = /([+-])(\d\d):(\d\d)$/.exec(iso);
  const off = m ? (m[1] === "-" ? -1 : 1) * (Number(m[2]) * 60 + Number(m[3])) : 0;
  const ms = Date.parse(iso) + (deltaMin + off) * 60_000;
  return new Date(ms).toISOString().slice(11, 16);
}

function minutes(a: string, b: string): number {
  return Math.max(0, Math.round((Date.parse(b) - Date.parse(a)) / 60000));
}

function dur(min: number): string {
  return min >= 60 ? `${Math.floor(min / 60)} h ${min % 60} min` : `${min} min`;
}

function table(rows: string[][]): string {
  const rs = rows.map((r) => r.filter(Boolean)).filter((r) => r.length);
  return rs.length ? `<table>${rs.map((r) => `<tr>${cellButtons(...r)}</tr>`).join("")}</table>` : "";
}

/** The breadcrumbs `Sun 6 Dec / <trip> / <stop> / <leaf>`: the calendar day
 *  the trip left (the /day it is drawn on, R30), the trip, a stop and the screen
 *  under it, each step a tap that redraws it in the same message. */
export function tripPath(card: TripCard, opts: { stop?: number; leaf?: string } = {}): string {
  const day = calendarDay(card.left);
  const path: Crumb[] = [
    { label: longDay(day), data: `day:${day}` },
    { label: card.name ?? "Trip", data: cb(card, "bk") },
  ];
  if (opts.stop !== undefined) {
    const p = card.parts[opts.stop];
    path.push({ label: p?.name ?? `Stop ${stopNo(card, opts.stop).n}`, data: cb(card, "ed", stopTok(card, opts.stop)) });
  }
  if (opts.leaf) path.push({ label: opts.leaf });
  return breadcrumbs(path);
}

function stopNo(card: TripCard, i: number): { n: number; total: number } {
  const stops = card.parts.map((p, k) => (p.kind === "stop" ? k : -1)).filter((k) => k >= 0);
  return { n: stops.indexOf(i) + 1, total: stops.length };
}

function title(p: TripCardPart): string {
  return p.name ? escapeHtml(p.name) : "<mark><i>unnamed</i></mark>";
}

function head(card: TripCard, map: TripScreen["map"]): string {
  return map && card.has_map ? MAP : "";
}

/** How a stop's own screens address it: by its stop id (`s2`), which stays the
 *  same while the trip moves on, so a question answered after you have left the
 *  stop still lands on it (the bot re-reads the card for an id). Anything that
 *  is not a plain stop id falls back to its index at this version (`p<i>`). */
export function stopTok(card: TripCard, i: number): string {
  const id = card.parts[i]?.id ?? "";
  return /^s\d{1,7}$/.test(id) ? id : `p${i}`;
}

/** The stop addressed, or null for a part that is gone or is a leg (stop screens only). */
function pick(card: TripCard, part: number | string): { i: number; p: TripCardPart } | null {
  const i = partIndex(card, part);
  const p = card.parts[i];
  return p && p.kind === "stop" ? { i, p } : null;
}

function empty(card: TripCard, part?: number | string): TripScreen {
  const leg = part !== undefined && card.parts[partIndex(card, part)]?.kind === "leg";
  return { html: `${tripPath(card, { leaf: leg ? "Leg" : "Gone" })}<p><i>${leg ? "That is a leg, not a stop." : "That part is gone."}</i></p>`, map: null };
}

/** The stop just before stop `i` (legs between are skipped), or -1 when there
 *  is none or it is ✕'d: merge_stops joins only neighbouring stops. */
export function prevStopIndex(card: TripCard, i: number): number {
  for (let k = i - 1; k >= 0; k--) {
    const q = card.parts[k]!;
    if (q.kind === "stop") return q.state === "dismissed" ? -1 : k;
  }
  return -1;
}

/** Rows of buttons for the name choices, two to a row. */
function nameButtons(card: TripCard, p: TripCardPart, i: number): string[][] {
  const tok = stopTok(card, i);
  const have = new Set(p.guesses.map((g) => g.toLowerCase()));
  const opts = [
    ...p.guesses.slice(0, 4).map((g, k) => btn(card, escapeHtml(g.slice(0, 38)), `a${k}`, tok)),
    ...p.places
      .filter((pl) => !have.has(pl.label.toLowerCase()))
      .slice(0, 5)
      .map((pl) => btn(card, escapeHtml(`${pl.letter.toUpperCase()} · ${pl.label}`.slice(0, 38)), `p${pl.letter.toLowerCase()}`, tok)),
  ];
  const rows: string[][] = [];
  for (let k = 0; k < opts.length; k += 2) rows.push(opts.slice(k, k + 2));
  return rows;
}

export function stopScreen(card: TripCard, part: number | string): TripScreen {
  const hit = pick(card, part);
  if (!hit) return empty(card, part);
  const { i, p } = hit;
  const tok = stopTok(card, i);
  const map: TripScreen["map"] = card.has_map ? { view: "stop", part: i } : null;
  const { n, total } = stopNo(card, i);
  const end = p.open && card.open ? "now" : tgTime(p.end);
  const glyph = { approved: "✓", pending: "●", asked: "○", pause: "·", dismissed: "✕" }[p.state] ?? "●";
  let html = head(card, map) + tripPath(card, { stop: i });
  html += `<p><b>Stop ${n} of ${total} · ${title(p)}</b>  ${glyph}<br/>${tgTime(p.start)}–${end} · ${dur(minutes(p.start, p.end))}</p>`;
  if (p.places.length) {
    html += `<p>Nearby: ${p.places.slice(0, 4).map((pl) => `<b>${escapeHtml(pl.letter.toUpperCase())}</b> ${escapeHtml(pl.label)} (${pl.distance_m} m)`).join(" · ")}</p>`;
  }
  if (p.state === "dismissed") {
    html += "<p><i>Not counted: it was marked ✕.</i></p>";
    return { html: html + table([[btn(card, "↶ It was a stop", "rs", tok)]]), map };
  }
  if (p.state === "asked") html += "<p><b>What's this stop?</b></p>";

  const prevStop = prevStopIndex(card, i) >= 0;
  const rows: string[][] = [];
  if (p.state === "asked") rows.push(...nameButtons(card, p, i));
  rows.push([
    ...(p.state === "pending" && p.name && p.kind === "stop" ? [btn(card, "✓ Right", "ok", tok, undefined, "success")] : []),
    btn(card, "✎ Name it", "nm", tok),
    btn(card, "⏱ Times", "tt", tok, "0.0"),
  ]);
  rows.push([
    btn(card, "✂ Split", "sp", tok),
    ...(prevStop ? [btn(card, "⇄ Join with previous", "jn", tok)] : []),
    btn(card, "🗑 Remove", "rm", tok),
  ]);
  rows.push([btn(card, "Just a pause", "pz", tok)]);
  html += table(rows);
  html += "<p><i>Just a pause: a stop that was not a place. It stays inside the trip and Mazkir will not ask about this spot again.</i></p>";
  return { html, map };
}

export function nameScreen(card: TripCard, part: number | string): TripScreen {
  const hit = pick(card, part);
  if (!hit) return empty(card, part);
  const { i, p } = hit;
  const map: TripScreen["map"] = card.has_map ? { view: "stop", part: i } : null;
  const rows = nameButtons(card, p, i);
  rows.push([btn(card, "✎ Type it", "ty", stopTok(card, i))]);
  const html = head(card, map) + tripPath(card, { stop: i, leaf: "Name" })
    + `<p><b>What was stop ${stopNo(card, i).n}?</b><br/>Now: ${p.name ? escapeHtml(p.name) : "<i>unnamed</i>"}. Pick a place, or type it.</p>`
    + table(rows);
  return { html, map };
}

function signed(m: number): string {
  return m ? ` (${m > 0 ? "+" : "−"}${Math.abs(m)})` : "";
}

const MAX_DRAFT = 180;
const clamp = (m: number) => Math.max(-MAX_DRAFT, Math.min(MAX_DRAFT, m));

/** A stop's times draft. The whole trip has none (R25): `"trip"` is not a part. */
export function timesScreen(card: TripCard, part: number | string, ds: number, de: number): TripScreen {
  ds = clamp(ds); de = clamp(de);
  const hit = part === "trip" ? null : pick(card, part);
  if (!hit) return empty(card, part);
  const a = hit.p.start, b = hit.p.end, stopIdx = hit.i, tok = stopTok(card, hit.i);
  const label = `stop ${stopNo(card, hit.i).n} · ${hit.p.name ? escapeHtml(hit.p.name) : "unnamed"}`;
  const map: TripScreen["map"] = card.has_map ? { view: "stop", part: stopIdx } : null;
  const length = minutes(a, b) + de - ds;
  let html = head(card, map) + tripPath(card, { stop: stopIdx, leaf: "Times" })
    + `<p><b>Times · ${label}</b><br/>Start  <b>${hm(a, ds)}</b>${signed(ds)}<br/>End  <b>${hm(b, de)}</b>${signed(de)}  · ${length} min</p>`;
  if (length <= 0) html += "<p><i>The end is before the start.</i></p>";
  const pad = (which: "s" | "e") =>
    [-15, -5, 5, 15].map((m) => {
      const nds = which === "s" ? clamp(ds + m) : ds;
      const nde = which === "e" ? clamp(de + m) : de;
      return btn(card, `${m > 0 ? "+" : "−"}${Math.abs(m)}`, "tt", tok, `${nds}.${nde}`);
    });
  const labelled = (label: string, bs: string[]) => `<tr><td>${label}</td>${cellButtons(...bs.filter(Boolean))}</tr>`;
  html += `<table>${labelled("Start", pad("s"))}${labelled("End", pad("e"))}</table>`;
  html += table([ds || de ? (length > 0 ? [btn(card, "✓ Save", "ts", tok, `${ds}.${de}`, "success")] : []) : []]);
  return { html, map };
}

export function splitScreen(card: TripCard, part: number | string): TripScreen {
  const hit = pick(card, part);
  if (!hit) return empty(card, part);
  const { i, p } = hit;
  const map: TripScreen["map"] = card.has_map ? { view: "stop", part: i } : null;
  const span = minutes(p.start, p.end);
  const at: number[] = [];
  for (const f of [0.25, 0.5, 0.75]) {
    const m = Math.round((span * f) / 5) * 5;
    if (m > 0 && m < span && !at.includes(m)) at.push(m);
  }
  let html = head(card, map) + tripPath(card, { stop: i, leaf: "Split" })
    + `<p><b>Split stop ${stopNo(card, i).n} · ${title(p)}</b><br/>${tgTime(p.start)}–${tgTime(p.end)}</p>`
    + "<p>Two things happened here? Where does the second begin?</p>";
  if (!at.length) html += "<p><i>Too short to split.</i></p>";
  html += table([at.map((m) => btn(card, `at ${hm(p.start, m)}`, "sa", stopTok(card, i), String(m)))]);
  return { html, map };
}

/** Names offered when renaming the trip: the names of its longest stops. */
export function tripNameGuesses(card: TripCard): string[] {
  const byLen = card.parts
    .filter((p) => p.kind === "stop" && p.state !== "dismissed" && p.name)
    .sort((x, y) => minutes(y.start, y.end) - minutes(x.start, x.end));
  const names = byLen.map((p) => p.name as string).filter((n) => n !== card.name && !PAUSE_NAMES.has(n));
  return [...new Set(names)].slice(0, 3);
}

/** `hasNextTrip`: a closed trip begins after this one came back (the handler
 *  looks it up); without it "Join with next trip" is not offered. */
export function tripMenu(card: TripCard, opts: { hasNextTrip?: boolean } = {}): TripScreen {
  const map: TripScreen["map"] = card.has_map ? { view: "trip" } : null;
  const live = card.parts.map((p, i) => ({ p, i })).filter((x) => x.p.kind === "stop" && x.p.state !== "dismissed");
  const rows: string[][] = tripNameGuesses(card).map((g, k) => [btn(card, escapeHtml(g.slice(0, 40)), `a${k}`, "trip")]);
  rows.push([btn(card, "✎ Type it", "ty", "trip")]);
  const html0 = `<p><b>Edit the whole trip · ${escapeHtml(card.name ?? "Unnamed trip")}</b><br/>`
    + `${tgTime(card.left)} → ${card.back && !card.open ? tgTime(card.back) : "now"} · ${live.length} stops</p>`
    + "<p><b>Rename</b></p>";
  let html = head(card, map) + tripPath(card, { leaf: "Edit" }) + html0 + table(rows);
  if (live.length > 1) {
    html += "<p><b>Split trip at a stop</b> <i>(the trip ends there; a new one starts after it)</i></p>";
    html += table(live.slice(0, 12).map(({ p, i }) => [btn(card, `${stopNo(card, i).n} · ${hm(p.start)}–${hm(p.end)}`, "st", `p${i}`)]));
  }
  html += table([[
    ...(!card.open && card.back && opts.hasNextTrip ? [btn(card, "⇄ Join with next trip", "jn", "trip")] : []),
    btn(card, "◐", "th", "trip"),
  ]]);
  return { html, map };
}

export function notRightScreen(card: TripCard): TripScreen {
  const map: TripScreen["map"] = card.has_map ? { view: "trip" } : null;
  const first = card.parts.findIndex((p) => p.kind === "stop" && p.state !== "dismissed");
  const html = head(card, map) + tripPath(card, { leaf: "Not right" })
    + `<p><b>What's not right about ${escapeHtml(card.name ?? "this trip")}?</b></p>`
    + table([
      [first >= 0 ? btn(card, "A stop is wrong", "ed", `p${first}`) : "", btn(card, "The name is wrong", "tm", "trip")],
      [btn(card, "It's two trips", "tm", "trip")],
      [btn(card, "✕ Not a trip at all", "no", "trip", undefined, "danger")],
    ]);
  return { html, map };
}
