import type { TripCard, TripCardPart } from "@mazkir/shared-types";
import { escapeHtml } from "./telegram.js";
import { button } from "./rich-buttons.js";

/** Glyphs by state: ✓ settled, ● a guess waiting for ✓, ○ unnamed. */
const GL: Record<string, string> = {
  approved: "✓", pending: "●", asked: "○", pause: "·", dismissed: "✕",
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

function partText(p: TripCardPart, tripOpen: boolean): string {
  const name = p.name
    ? escapeHtml(p.name)
    : p.kind === "leg" ? "" : "<mark><i>unnamed</i></mark>";
  const arrow = p.kind === "leg" ? "↝  " : "";
  if (p.state === "dismissed") return `✕ <s>${tgTime(p.start)}  ${name}</s>`;
  const end = p.open && tripOpen ? "now" : tgTime(p.end);
  return `${GL[p.state] ?? "●"} ${arrow}${tgTime(p.start)}–${end}${name ? `  ${name}` : ""}`;
}

/** Where the taps drawn in /day go: ✓/✕/↶ are `td:`, everything else `tc:`. */
function pick(day: boolean, op: string): TapPrefix {
  return day && (op === "ok" || op === "no" || op === "rs" || op === "rm" || op === "all") ? "td" : "tc";
}

function partButtons(card: TripCard, p: TripCardPart, i: number, day: boolean): string[] {
  const tok = `p${i}`;
  const b = (label: string, op: string, style?: string) => btn(card, label, op, tok, undefined, style, pick(day, op));
  if (p.kind === "leg") {
    // A leg has no stop screen, name screen or remove (all stop-only on the
    // server): it is only confirmed, refused, or brought back.
    if (p.state === "pending") return [b("✓", "ok", "success"), b("✕", "no", "danger")];
    return p.state === "dismissed" ? [b("↶", "rs")] : [];
  }
  switch (p.state) {
    case "dismissed": return [b("↶", "rs")];
    case "asked": return [b("✕", "rm", "danger"), b("✎", "nm")];
    case "pending": return [b("✓", "ok", "success"), b("✕", "no", "danger"), b("✎", "ed")];
    default: return [b("✎", "ed")];
  }
}

/** One table row. `rails` leading cells each hold one `│`; the text cell spans
 *  the rest of the `cols` text columns, so a long name wraps inside its own
 *  indented column instead of back under the rails (ruling R28). */
export function treeRow(rails: number, cols: number, text: string, buttons: string[]): string {
  const bs = buttons.filter(Boolean);
  const cell = bs.length ? `<td align="right"><tg-button-row>${bs.join("")}</tg-button-row></td>` : "<td></td>";
  const span = cols - rails;
  const attr = span > 1 ? ` colspan="${span}"` : "";
  return `<tr>${"<td>│</td>".repeat(rails)}<td${attr}>${nb(text)}</td>${cell}</tr>`;
}

/** The trip as table rows: it opens, its parts sit inside, it closes. Row
 *  buttons are icons only; the trip's own row carries none unless `tripButtons`
 *  (the card's bottom menu does that job there). `day` draws the tree inside
 *  /day: ✓/✕/↶ are `td:` taps and `depth` is the table's shared tree depth, so
 *  the rows of other trips and blocks in that table line up. */
export function treeRows(
  card: TripCard,
  opts: { withButtons: boolean; tripButtons?: boolean; day?: boolean; depth?: number },
): string[] {
  const day = !!opts.day;
  const cols = Math.max(opts.depth ?? 0, treeDepth(card)) + 1;
  const name = escapeHtml(card.name ?? "Unnamed trip");
  const rows: string[] = [];
  if (card.state === "dismissed") {
    return [
      treeRow(0, cols, `┌ ✕ <s>${tgTime(card.left)}  ${name}</s>`, opts.withButtons && opts.tripButtons ? [btn(card, "✎", "ed", "trip")] : []),
      treeRow(0, cols, "└ <i>not a trip</i>", []),
    ];
  }
  // A trip still out can only be edited (✓ waits until it ends).
  const tripBs = opts.withButtons && opts.tripButtons
    ? card.open
      ? [btn(card, "✎", "ed", "trip")]
      : [
        btn(card, "✓", "ok", "trip", undefined, "success", pick(day, "ok")),
        btn(card, "✕", "no", "trip", undefined, "danger", pick(day, "no")),
        btn(card, "✎", "ed", "trip"),
      ]
    : [];
  rows.push(treeRow(0, cols, `┌ ${GL[card.state] ?? "●"} <b>${tgTime(card.left)}</b>  ${name}`, tripBs));
  card.parts.forEach((p, i) => {
    rows.push(treeRow(Math.max(1, p.depth), cols, partText(p, card.open), opts.withButtons ? partButtons(card, p, i, day) : []));
  });
  rows.push(treeRow(0, cols, card.open || !card.back ? "└ <i>still out</i>" : `└ ⌂ <b>${tgTime(card.back)}</b>  home`, []));
  return rows;
}
