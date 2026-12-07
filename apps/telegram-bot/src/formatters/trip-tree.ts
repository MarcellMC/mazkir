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

/** Callback data `tc:<id8>:<version>:<op>[:<part>[:<arg>]]`, or "" when it
 *  would break the grammar or Telegram's 64-byte limit. A part is `p<i>` (its
 *  index in card.parts) or `trip`, never a raw id. */
export function cb(card: TripCard, op: string, part?: string, arg?: string): string {
  const id8 = card.id.slice(0, 8);
  if (!id8 || id8.includes(":")) return "";
  if (!Number.isInteger(card.version) || card.version < 0) return "";
  if (!OP.test(op)) return "";
  let out = `tc:${id8}:${card.version}:${op}`;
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
export function btn(card: TripCard, label: string, op: string, part?: string, arg?: string, style?: string): string {
  const data = cb(card, op, part, arg);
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

function partText(p: TripCardPart, tripOpen: boolean): string {
  const name = p.name
    ? escapeHtml(p.name)
    : p.kind === "leg" ? "" : "<mark><i>unnamed</i></mark>";
  const pad = "&nbsp;".repeat(3 * Math.max(1, p.depth));
  const arrow = p.kind === "leg" ? "↝  " : "";
  if (p.state === "dismissed") return `│${pad}✕ <s>${tgTime(p.start)}  ${name}</s>`;
  const end = p.open && tripOpen ? "now" : tgTime(p.end);
  return `│${pad}${GL[p.state] ?? "●"} ${arrow}${tgTime(p.start)}–${end}${name ? `  ${name}` : ""}`;
}

function partButtons(card: TripCard, p: TripCardPart, i: number): string[] {
  const tok = `p${i}`;
  if (p.kind === "leg") {
    // A leg has no stop screen, name screen or remove (all stop-only on the
    // server): it is only confirmed, refused, or brought back.
    if (p.state === "pending") return [btn(card, "✓", "ok", tok, undefined, "success"), btn(card, "✕", "no", tok, undefined, "danger")];
    return p.state === "dismissed" ? [btn(card, "↶", "rs", tok)] : [];
  }
  switch (p.state) {
    case "dismissed": return [btn(card, "↶", "rs", tok)];
    case "asked": return [btn(card, "✕", "rm", tok, undefined, "danger"), btn(card, "✎", "nm", tok)];
    case "pending":
      return [btn(card, "✓", "ok", tok, undefined, "success"), btn(card, "✕", "no", tok, undefined, "danger"), btn(card, "✎", "ed", tok)];
    default: return [btn(card, "✎", "ed", tok)];
  }
}

function row(text: string, buttons: string[]): string {
  const bs = buttons.filter(Boolean);
  const cell = bs.length ? `<td align="right"><tg-button-row>${bs.join("")}</tg-button-row></td>` : "<td></td>";
  return `<tr><td>${nb(text)}</td>${cell}</tr>`;
}

/** The trip as table rows: it opens, its parts sit inside, it closes. Row
 *  buttons are icons only; the trip's own row carries none here (the card's
 *  bottom menu does that job). */
export function treeRows(card: TripCard, opts: { withButtons: boolean; tripButtons?: boolean }): string[] {
  const name = escapeHtml(card.name ?? "Unnamed trip");
  const rows: string[] = [];
  if (card.state === "dismissed") {
    return [
      row(`┌ ✕ <s>${tgTime(card.left)}  ${name}</s>`, opts.withButtons && opts.tripButtons ? [btn(card, "✎", "ed", "trip")] : []),
      row("└ <i>not a trip</i>", []),
    ];
  }
  const tripBs = opts.withButtons && opts.tripButtons
    ? [btn(card, "✓", "ok", "trip", undefined, "success"), btn(card, "✕", "no", "trip", undefined, "danger"), btn(card, "✎", "ed", "trip")]
    : [];
  rows.push(row(`┌ ${GL[card.state] ?? "●"} <b>${tgTime(card.left)}</b>  ${name}`, tripBs));
  card.parts.forEach((p, i) => {
    rows.push(row(partText(p, card.open), opts.withButtons ? partButtons(card, p, i) : []));
  });
  rows.push(row(card.open || !card.back ? "└ <i>still out</i>" : `└ ⌂ <b>${tgTime(card.back)}</b>  home`, []));
  return rows;
}
