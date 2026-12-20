import type { TripCard, TripCardPart } from "@mazkir/shared-types";
import { escapeHtml, userText } from "./telegram.js";
import { stopLabelHtml, stopWord, shortDur, spanMin } from "./stop-label.js";
import { button } from "./rich-buttons.js";

/** Glyphs by state: ✓ settled, ● a guess waiting for ✓, ○ not named yet. */
const GL: Record<string, string> = {
  approved: "✓", pending: "●", asked: "○", pause: "·", dismissed: "✕", route: "·",
};

const OP = /^[a-z0-9]{1,4}$/;
const PART = /^[a-z0-9]{1,8}$/;
const ARG = /^[-a-z0-9.]{1,12}$/;

/** `tc:` taps act on the card; `td:` (same grammar) are ✓/✕/↶ drawn in /day,
 *  which redraw /day instead (ruling R26). */
export type TapPrefix = "tc" | "td";

/** Callback data `tc:<id8>:<version>:<op>[:<part>[:<arg>]]`, or "" when it
 *  would break the grammar or Telegram's 64-byte limit. A part is `p<i>` (its
 *  index in card.parts) or `trip`, never a raw id. */
export function cb(card: TripCard, op: string, part?: string, arg?: string, prefix: TapPrefix = "tc"): string {
  const id8 = card.id.slice(0, 8);
  if (!id8 || id8.includes(":")) return "";
  if (!Number.isInteger(card.version) || card.version < 0) return "";
  if (!OP.test(op)) return "";
  let out = `${prefix}:${id8}:${card.version}:${op}`;
  if (part !== undefined) {
    if (!PART.test(part)) return "";
    out += `:${part}`;
    if (arg !== undefined) {
      if (!ARG.test(arg)) return "";
      out += `:${arg}`;
    }
  } else if (arg !== undefined) {
    return "";
  }
  return Buffer.byteLength(out, "utf8") > 64 ? "" : out;
}

/** A button, or "" when its callback data could not be built. */
export function btn(card: TripCard, label: string, op: string, part?: string, arg?: string, style?: string, prefix: TapPrefix = "tc"): string {
  const data = cb(card, op, part, arg, prefix);
  return data ? button(label, data, style) : "";
}

/** ✎ is one toggle in every menu. Pressed, it says
 *  Mazkir is waiting for you to type this screen's value; pressed again, it stops.
 *  The handler sets which value is awaited around the draw (`withTyping`). */
export type TypeKind = "s" | "c" | "r" | "t" | "x";
let typing: { trip8: string; target: string } | null = null;

export function withTyping<T>(t: { trip8: string; target: string } | null, fn: () => T): T {
  const prev = typing;
  typing = t;
  try { return fn(); } finally { typing = prev; }
}

/** What a ✎ on screen `kind` waits for: the stop's or the trip's name, a stop's times or its split. */
export function typeTarget(kind: TypeKind, partId: string | undefined): string {
  if (kind === "c" || kind === "r") return "name:trip";
  return `${kind === "s" ? "name" : kind === "t" ? "times" : "split"}:${partId ?? "?"}`;
}

const WAITING: Record<string, string> = {
  name: "the name", times: "the times, like 20:31–20:50", split: "when the second part began, like 21:10",
};

/** The ✎ toggle for screen `kind`, and the line saying what is awaited while it is pressed. */
export function typeToggle(card: TripCard, tok: string, kind: TypeKind, partId?: string): { button: string; note: string } {
  const target = typeTarget(kind, partId);
  const on = typing !== null && typing.trip8 === card.id.slice(0, 8) && typing.target === target;
  const what = WAITING[target.split(":")[0]!] ?? "it";
  return {
    button: btn(card, on ? "✎ Typing…" : "✎ Type it", "ty", tok, kind, on ? "primary" : undefined),
    note: on ? `<blockquote>✎ <b>Waiting for you to type ${what}.</b> Tap ✎ again to stop.</blockquote>` : "",
  };
}

/** Runs of two or more spaces become non-breaking so the indent survives. */
function nb(text: string): string {
  return text.replace(/ {2,}/g, (m) => "&nbsp;".repeat(m.length));
}

/** A time Telegram draws in the reader's locale; the plain HH:MM is the fallback. */
export function tgTime(iso: string, format = "t"): string {
  const ms = Date.parse(iso);
  const fallback = escapeHtml(iso.slice(11, 16));
  if (Number.isNaN(ms)) return fallback;
  return `<tg-time unix="${Math.floor(ms / 1000)}" format="${format}">${fallback}</tg-time>`;
}

/** The depth of a trip's tree: how many rail columns its deepest part needs. */
export function treeDepth(card: TripCard): number {
  if (card.state === "dismissed") return 0;
  return card.parts.reduce((d, p) => Math.max(d, Math.max(1, p.depth)), 1);
}

/** a stop is what you did, its place a detail. */
export function stopLabel(p: TripCardPart): string {
  if (p.kind !== "stop") return p.name ? userText(p.name) : "";
  const where = p.place ? `${p.place_how === "by" ? "near " : ""}${userText(p.place)}` : "";
  if (p.state === "route" || p.state === "pause") return where ? `<i>· ${where}</i>` : "<i>· a pause</i>";
  if (p.activity) return where ? `${userText(p.activity)} <i>· ${where}</i>` : userText(p.activity);
  if (p.name) return userText(p.name);
  // Nobody named it: "5 min stop near X" (owner, 2026-12-14), never "?".
  if (!p.place) return stopLabelHtml(p);
  return `<i>${stopWord(p)}</i> ${p.place_how === "by" ? "near" : "at"} ${userText(p.place)}`;
}

function partText(p: TripCardPart, tripOpen: boolean): string {
  const name = p.kind === "leg" ? (p.name ? userText(p.name) : "") : stopLabel(p);
  const arrow = p.kind === "leg" ? "↝  " : "";
  if (p.state === "dismissed") return `✕ <s>${tgTime(p.start)}  ${name}</s>`;
  // start, name, then the length in small text, no end
  // (as /day's rows, 2026-12-08). An unnamed stop's label already says its length.
  const unnamed = p.kind === "stop" && !p.name && !p.activity && p.state !== "route" && p.state !== "pause";
  const len = p.open && tripOpen ? "now" : unnamed ? "" : shortDur(spanMin(p.start, p.end));
  return `${GL[p.state] ?? "●"} ${arrow}${tgTime(p.start)}${name ? `  ${name}` : ""}${len ? ` <sub>${len}</sub>` : ""}`;
}

/** Where the taps drawn in /day go: ✓/✕/↶ and a part's ✎/name are `td:`
 *  (they carry the viewed date), everything else `tc:`. */
function pick(day: boolean, op: string): TapPrefix {
  return day && /^(ok|no|rs|rm|all|ed|nm)$/.test(op) ? "td" : "tc";
}

/** A button of the trip or one of its parts; in /day a `td:` one carries the
 *  viewed date in the arg slot (ruling R31). */
function dayBtn(card: TripCard, label: string, op: string, part: string, style: string | undefined, day: string | undefined, forcePrefix?: TapPrefix): string {
  const prefix = forcePrefix ?? pick(day !== undefined, op);
  return btn(card, label, op, part, prefix === "td" ? day : undefined, style, prefix);
}

function partButtons(card: TripCard, p: TripCardPart, i: number, day: string | undefined): string[] {
  const tok = `p${i}`;
  const b = (label: string, op: string, style?: string) => dayBtn(card, label, op, tok, style, day);
  if (p.kind === "yours") return [];
  if (p.defaulted) return [b("✓", "a0", "success"), b("›", "ed")];
  if (p.state === "route") return [b("›", "ed")];
  if (p.kind === "leg") {
    // A leg has no stop screen, name screen or remove (all stop-only on the
    // server): it is only confirmed, refused, or brought back.
    if (p.state === "pending") return [b("✓", "ok", "success"), b("✕", "no", "danger")];
    return p.state === "dismissed" ? [b("↶", "rs")] : [];
  }
  switch (p.state) {
    case "dismissed": return [b("↶", "rs")];
    case "asked": return [b("✕", "rm", "danger"), b("›", "ed")];
    case "pending": return [b("✓", "ok", "success"), b("✕", "no", "danger"), b("›", "ed")];
    default: return [b("›", "ed")];
  }
}

/** One table row. `rails` is how deep the part sits: a single `│` cell, then
 *  empty indent cells for each further level (spec §6.3). The text cell spans
 *  the rest of the `cols` columns, so a long name wraps inside its own
 *  indented column instead of back under the rails (ruling R28). */
export function treeRow(rails: number, cols: number, text: string, buttons: string[]): string {
  const bs = buttons.filter(Boolean);
  const cell = bs.length ? `<td align="right"><tg-button-row>${bs.join("")}</tg-button-row></td>` : "<td></td>";
  const span = cols - rails;
  const attr = span > 1 ? ` colspan="${span}"` : "";
  const lead = rails > 0 ? "<td>│</td>" + "<td></td>".repeat(rails - 1) : "";
  return `<tr>${lead}<td${attr}>${nb(text)}</td>${cell}</tr>`;
}

/** The trip as table rows: it opens, its parts sit inside, it closes. Row
 *  buttons are icons only; the trip's own row carries none unless `tripButtons`
 *  (the card's bottom menu does that job there). `day` draws the tree inside
 *  /day: ✓/✕/↶ are `td:` taps and `depth` is the table's shared tree depth, so
 *  the rows of other trips and blocks in that table line up. */
export function treeRows(
  card: TripCard,
  opts: { withButtons: boolean; tripButtons?: boolean; day?: string; depth?: number },
): string[] {
  const day = opts.day;
  const cols = Math.max(opts.depth ?? 0, treeDepth(card)) + 1;
  const name = card.name ? userText(card.name) : "Unnamed trip";
  const rows: string[] = [];
  const on = opts.withButtons && opts.tripButtons;
  const edit = btn(card, "〉", "ed", "trip");
  if (card.state === "dismissed") {
    const bs = on ? [day !== undefined ? dayBtn(card, "↶", "rs", "trip", undefined, day) : edit] : [];
    return [
      treeRow(0, cols, `┌ ✕ <s>${tgTime(card.left)}  ${name}</s>`, bs),
      treeRow(0, cols, "└ <i>not a trip</i>", []),
    ];
  }
  // Spec §6.3: pending ✓ ✕ ✎, unnamed ✕ ✎, settled ✎; a trip still out can
  // only be edited (✓ waits until it ends).
  const ok = dayBtn(card, "✓", "ok", "trip", "success", day, day === undefined ? "tc" : undefined);
  const no = dayBtn(card, "✕", "no", "trip", "danger", day, day === undefined ? "tc" : undefined);
  const tripBs = !on ? []
    : card.open ? [edit]
    : card.state === "pending" ? [ok, no, edit]
    : card.state === "asked" ? [no, edit]
    : [edit];
  const tripLen = card.open || !card.back ? "" : ` <sub>${shortDur(spanMin(card.left, card.back))}</sub>`;
  rows.push(treeRow(0, cols, `┌ ${GL[card.state] ?? "●"} <b>${tgTime(card.left)}</b>  ${name}${tripLen}`, tripBs));
  card.parts.forEach((p, i) => {
    rows.push(treeRow(Math.max(1, p.depth), cols, partText(p, card.open), opts.withButtons ? partButtons(card, p, i, day) : []));
  });
  rows.push(treeRow(0, cols, card.open || !card.back ? "└ <i>still out</i>" : `└ ⌂ <b>${tgTime(card.back)}</b>`, []));
  return rows;
}
