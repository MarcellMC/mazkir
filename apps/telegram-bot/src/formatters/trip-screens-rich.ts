/** The trip card's other screens. Callback ops used here (grammar in
 *  trip-tree.ts `cb`; a part is `p<i>` or `trip`), for Task 14's handler:
 *
 *   bk            part-less    back to the trip card
 *   ed  p<i>      open that stop's screen (also used by "not right")
 *   ok  p<i>      ✓ Right (approve the stop)
 *   nm  p<i>      the stop's screen (an old message's ✎ name)
 *   se  p<i>      the stop's Edit screen (times, split, join, remove)
 *   rn  trip      Rename: the built name and the model's suggestions
 *   rp  trip      every stop still asking becomes a pause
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
 *   ty  p<i>|trip arg s|c|r|t|x  the ✎ toggle: wait for a typed name, times or split
 *   tm  trip      open the trip menu
 *   st  p<i>      split the trip so a new trip starts after this stop
 *   no  trip      dismiss the trip (not a trip at all)
 *   nr  trip      open the "what's not right" screen
 *   th  trip      toggle the map theme (◐)
 *   day:<date>    (not tc:) the day view: the first step of every screen's breadcrumbs
 *   noop          (not tc:) the stop screen's `n of N` pill: answered, does nothing
 */
import type { TripCard, TripCardPart } from "@mazkir/shared-types";
import { config } from "../config.js";
import { escapeHtml, userText } from "./telegram.js";
import { stopLabelHtml, stopTitle, shortDur, spanMin } from "./stop-label.js";
import { button, cellButtons } from "./rich-buttons.js";
import { btn, cb, stopLabel, tgTime, typeToggle } from "./trip-tree.js";
import { breadcrumbCell, breadcrumbs, longDay, short } from "./breadcrumbs.js";
import type { Crumb } from "./breadcrumbs.js";

export interface TripScreen {
  html: string;
  map: { view: "stop"; part: number } | { view: "trip" } | null;
}

const MAP = '<img src="tg://photo?id=map"/>';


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
 *  under it, each step a tap that redraws it in the same message. Every screen
 *  draws them last, at the bottom (owner, 2026-12-21); the map stays on top. */
export function tripPath(card: TripCard, opts: { stop?: number; leaf?: string } = {}): string {
  return breadcrumbs(tripCrumbs(card, opts));
}

/** `tripMax` cuts the trip's name shorter than a crumb's own limit. */
function tripCrumbs(card: TripCard, opts: { stop?: number; leaf?: string; tripMax?: number } = {}): Crumb[] {
  const day = calendarDay(card.left);
  const trip = card.name ?? "Trip";
  const path: Crumb[] = [
    { label: longDay(day), data: `day:${day}` },
    { label: opts.tripMax ? short(trip, opts.tripMax) : trip, data: cb(card, "bk") },
  ];
  if (opts.stop !== undefined) {
    const p = card.parts[opts.stop];
    path.push({ label: p?.activity ?? p?.place ?? p?.name ?? `Stop ${stopNo(card, opts.stop).n}`, data: cb(card, "ed", stopTok(card, opts.stop)) });
  }
  if (opts.leaf) path.push({ label: opts.leaf });
  return path;
}

function stopNo(card: TripCard, i: number): { n: number; total: number } {
  const stops = card.parts.map((p, k) => (p.kind === "stop" ? k : -1)).filter((k) => k >= 0);
  return { n: stops.indexOf(i) + 1, total: stops.length };
}

function title(p: TripCardPart): string {
  return stopLabelHtml(p);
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
  return { html: `<p><i>${leg ? "That is a leg, not a stop." : "That part is gone."}</i></p>${tripPath(card, { leaf: leg ? "Leg" : "Gone" })}`, map: null };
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

/** What you did here: the default first, marked ★ (trip activities §2). */
function nameButtons(card: TripCard, p: TripCardPart, i: number): string[][] {
  const tok = stopTok(card, i);
  const opts = p.guesses.slice(0, 3).map((g, k) => {
    const mine = p.default && k === 0;
    return btn(card, (mine ? "★ " : "") + userText(g.slice(0, 36)), `a${k}`, tok, undefined, mine ? "primary" : undefined);
  });
  return opts.length ? [opts] : [];
}

/** The map places, for when the place itself is wrong ("Not here?"). */
function placeButtons(card: TripCard, p: TripCardPart, i: number): string[][] {
  const tok = stopTok(card, i);
  const here = (p.place ?? "").toLowerCase();
  const opts = p.places
    .filter((pl) => pl.label.toLowerCase() !== here)
    .slice(0, 4)
    .map((pl) => btn(card, `${escapeHtml(pl.letter.toUpperCase())} · ${userText(pl.label.slice(0, 34))}`, `p${pl.letter.toLowerCase()}`, tok));
  const rows: string[][] = [];
  for (let k = 0; k < opts.length; k += 2) rows.push(opts.slice(k, k + 2));
  return rows;
}

/** A stop-screen row of text, in a cell like the pill rows, so every row starts at one left edge. */
const textRow = (html: string) => `<tr><td>${html}</td></tr>`;
const pillRow = (bs: string[], align = "") =>
  bs.some(Boolean) ? `<tr><td${align}><tg-button-row>${bs.filter(Boolean).join("")}</tg-button-row></td></tr>` : "";

/** The stop screen, in four sections (owner, 2026-12-21):
 *  1. what: the stop's label as the title, `glyph start · length` small under it;
 *  2. answer: the question, the answer row, then "Not <place>?" and the map options;
 *  3. edit: `[Edit stop ›]` centred on its own (a dismissed stop: `[↶ It was a stop]`);
 *  4. navigation, last, under a rule: the way back left, `[‹] [n of N] [›]` right.
 *  Sections 1–3 are rows of one table: separate tables and `<p>` spacers each
 *  added their own margin, which is where the big gaps came from. */
export function stopScreen(card: TripCard, part: number | string): TripScreen {
  const hit = pick(card, part);
  if (!hit) return empty(card, part);
  const { i, p } = hit;
  const tok = stopTok(card, i);
  const map: TripScreen["map"] = card.has_map ? { view: "stop", part: i } : null;
  const glyph = ({ approved: "✓", pending: "●", asked: "○", pause: "·", dismissed: "✕", route: "·" } as Record<string, string>)[p.state] ?? "●";
  const unnamed = !p.name && !p.activity && p.state !== "route" && p.state !== "pause";
  const len = p.open && card.open ? "now" : unnamed ? "" : shortDur(spanMin(p.start, p.end));
  const nav = `<hr/>${stopNav(card, i)}`;

  // 1. What.
  const what = textRow(`<b>${stopLabel(p)}</b><br/><sub>${glyph} ${tgTime(p.start)}${len ? ` · ${len}` : ""}</sub>`);

  if (p.state === "dismissed") {
    const rows = [what, textRow("<i>Not counted: it was marked ✕.</i>"), pillRow([btn(card, "↶ It was a stop", "rs", tok)], ' align="center"')];
    return { html: `${head(card, map)}<table>${rows.join("")}</table>${nav}`, map };
  }

  // 2. Answer.
  const asking = p.state === "asked" || p.defaulted;
  const question = p.defaulted
    ? textRow("<b>What did you do there?</b><br/><i>★ is what you usually do here. It stays as a guess until you tap ✓.</i>")
    : asking ? textRow(`<b>${p.open && card.open ? "What are you doing there?" : "What did you do there?"}</b>`) : "";
  const typed = typeToggle(card, tok, "s", p.id);
  // ✓ for a named guess, your options, Just a pause, ✎: one row while it fits a
  // phone (4 buttons); else the guesses above, the rest under them.
  const guesses = nameButtons(card, p, i)[0] ?? [];
  const rest = [
    ...(p.state === "pending" && p.name && p.kind === "stop" && !p.defaulted ? [btn(card, "✓ Right", "ok", tok, undefined, "success")] : []),
    ...(p.state === "pause" ? [] : [btn(card, "Just a pause", "pz", tok)]),
    typed.button,
  ];
  const answers = guesses.length + rest.length > 4 ? [pillRow(guesses), pillRow(rest)] : [pillRow([...guesses, ...rest])];
  const others = placeButtons(card, p, i);
  const places = others.length
    ? [textRow(`<b>Not ${p.place ? userText(p.place) : "this place"}?</b>`), ...others.map((r) => pillRow(r))]
    : [];

  // 3. Edit, apart from the navigation: it changes the stop, it does not move.
  const edit = pillRow([btn(card, "Edit stop ›", "se", tok)], ' align="center"');

  // The ✎ note is a blockquote, which cannot sit in a cell: the table breaks around it.
  const top = [what, question];
  const bottom = [...answers, ...places, edit];
  const body = typed.note
    ? `<table>${top.join("")}</table>${typed.note}<table>${bottom.join("")}</table>`
    : `<table>${[...top, ...bottom].join("")}</table>`;
  return { html: head(card, map) + body + nav, map };
}

/** The stop screen's navigation, one row: the way back (`‹ Sat 19 Dec`
 *  `‹ <trip>`, the trip cut to 14 characters so the row fits a phone) in a left
 *  cell, and `[‹] [n of N] [›]` in a right-aligned cell. ‹ › go to the stops
 *  either side; the counter is a pill that does nothing (`noop`, answered silently in
 *  callbacks/index.ts); an arrow with nowhere to go is left out. */
function stopNav(card: TripCard, i: number): string {
  const stops = card.parts.map((q, k) => (q.kind === "stop" ? k : -1)).filter((k) => k >= 0);
  const at = stops.indexOf(i);
  const prev = at > 0 ? stops[at - 1]! : -1;
  const next = at >= 0 && at < stops.length - 1 ? stops[at + 1]! : -1;
  // The leaf stands for this screen: breadcrumbCell drops a path's last step, so
  // without it the trip's own step would be dropped instead. The day step always
  // has data, so the cell is never empty.
  const back = breadcrumbCell(tripCrumbs(card, { leaf: "Stop", tripMax: 14 }));
  const pager = [
    prev >= 0 ? btn(card, "‹", "ed", stopTok(card, prev)) : "",
    button(`${at + 1} of ${stops.length}`, "noop"),
    next >= 0 ? btn(card, "›", "ed", stopTok(card, next)) : "",
  ].filter(Boolean).join("");
  return `<table><tr>${back}<td align="right"><tg-button-row>${pager}</tg-button-row></td></tr></table>`;
}

/** The stop's own fixes, one level under its screen. */
export function stopEditScreen(card: TripCard, part: number | string): TripScreen {
  const hit = pick(card, part);
  if (!hit) return empty(card, part);
  const { i, p } = hit;
  const tok = stopTok(card, i);
  const map: TripScreen["map"] = card.has_map ? { view: "stop", part: i } : null;
  const end = p.open && card.open ? "now" : tgTime(p.end);
  const html = head(card, map)
    + `<p>${stopLabel(p)}<br/>${tgTime(p.start)}–${end} · ${dur(minutes(p.start, p.end))}</p>`
    + table([
      [btn(card, "⏱ Times", "tt", tok, "0.0"), btn(card, "✂ Split", "sp", tok)],
      [...(prevStopIndex(card, i) >= 0 ? [btn(card, "⇄ Join with previous", "jn", tok)] : []), btn(card, "🗑 Remove", "rm", tok, undefined, "danger")],
    ])
    + tripPath(card, { stop: i, leaf: "Edit" });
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
  const label = `stop ${stopNo(card, hit.i).n} · ${stopLabelHtml(hit.p)}`;
  const map: TripScreen["map"] = card.has_map ? { view: "stop", part: stopIdx } : null;
  const length = minutes(a, b) + de - ds;
  let html = head(card, map)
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
  const typedT = typeToggle(card, tok, "t", hit.p.id);
  html += typedT.note;
  html += table([[...(ds || de ? (length > 0 ? [btn(card, "✓ Save", "ts", tok, `${ds}.${de}`, "success")] : []) : []), typedT.button]]);
  html += tripPath(card, { stop: stopIdx, leaf: "Times" });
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
  let html = head(card, map)
    + `<p><b>Split stop ${stopNo(card, i).n} · ${title(p)}</b><br/>${tgTime(p.start)}–${tgTime(p.end)}</p>`
    + "<p>Two things happened here? Where does the second begin?</p>";
  if (!at.length) html += "<p><i>Too short to split.</i></p>";
  const typedX = typeToggle(card, stopTok(card, i), "x", p.id);
  html += typedX.note;
  html += table([at.map((m) => btn(card, `at ${hm(p.start, m)}`, "sa", stopTok(card, i), String(m))), [typedX.button]]);
  html += tripPath(card, { stop: i, leaf: "Split" });
  return { html, map };
}

/** Names offered on Rename: the built name when the current name is not it, then the
 *  model's suggestions for this card version (trip activities §4). */
export function tripNameGuesses(card: TripCard): string[] {
  const out: string[] = [];
  if (card.built && card.built !== card.name) out.push(card.built);
  for (const s of card.suggested ?? []) if (s !== card.name && !out.includes(s)) out.push(s);
  return out.slice(0, 4);
}

export function renameScreen(card: TripCard, opts: { loading?: boolean } = {}): TripScreen {
  const map: TripScreen["map"] = card.has_map ? { view: "trip" } : null;
  const guesses = tripNameGuesses(card);
  const rows = guesses.map((g, k) => [btn(card, userText(g.slice(0, 40)), `a${k}`, "trip", undefined, k === 0 && g === card.built ? "primary" : undefined)]);
  const typedR = typeToggle(card, "trip", "r");
  rows.push([typedR.button]);
  let html = head(card, map) + typedR.note
    + `<p><b>Rename · ${card.name ? userText(card.name) : "Unnamed trip"}</b></p>`;
  if (card.built && card.built === card.name) html += "<p><i>Mazkir built this name from what you did. It changes as you add things, until you pick or type one.</i></p>";
  if (opts.loading) html += "<p><i>Looking for suggestions…</i></p>";
  else if (!card.suggested?.length) html += "<p><i>No suggestions right now.</i></p>";
  return { html: html + table(rows) + tripPath(card, { leaf: "Rename" }), map };
}

/** `hasNextTrip`: a closed trip begins after this one came back (the handler
 *  looks it up); without it "Join with next trip" is not offered. */
export function tripMenu(card: TripCard, opts: { hasNextTrip?: boolean } = {}): TripScreen {
  const map: TripScreen["map"] = card.has_map ? { view: "trip" } : null;
  const live = card.parts.map((p, i) => ({ p, i })).filter((x) => x.p.kind === "stop" && x.p.state !== "dismissed");
  // The trip's structure only: Rename and the theme are on the card.
  let html = head(card, map)
    + `<p><b>${card.name ? userText(card.name) : "Unnamed trip"}</b> · ${tgTime(card.left)}`
    + `${card.back && !card.open ? ` <sub>${shortDur(spanMin(card.left, card.back))}</sub>` : " · still out"} · ${live.length} stops</p>`;
  if (live.length > 1) {
    html += "<p><b>Split at a stop</b><br/><i>The trip ends there; a new one starts after it.</i></p>";
    const bs = live.slice(0, 12).map(({ p, i }) => btn(card, `${userText(stopTitle(p).slice(0, 24))} · ${hm(p.start)}`, "st", `p${i}`));
    const rows: string[][] = [];
    for (let k = 0; k < bs.length; k += 2) rows.push(bs.slice(k, k + 2));
    html += table(rows);
  }
  html += table([
    [...(!card.open && card.back && opts.hasNextTrip ? [btn(card, "⇄ Join with next trip", "jn", "trip")] : [])],
    [btn(card, "✕ Not a trip", "no", "trip", undefined, "danger")],
  ]);
  html += tripPath(card, { leaf: "Edit" });
  return { html, map };
}

export function notRightScreen(card: TripCard): TripScreen {
  const map: TripScreen["map"] = card.has_map ? { view: "trip" } : null;
  const html = head(card, map)
    + `<p><b>What's not right about ${card.name ? userText(card.name) : "this trip"}?</b></p>`
    + table([
      [btn(card, "The name ›", "rn", "trip"), btn(card, "It's two trips ›", "tm", "trip")],
      [btn(card, "✕ Not a trip at all", "no", "trip", undefined, "danger")],
    ])
    + tripPath(card, { leaf: "Not right" });
  return { html, map };
}
