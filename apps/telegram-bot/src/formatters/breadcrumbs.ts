import { ltrLine, userText } from "./telegram.js";
import { button } from "./rich-buttons.js";

/** One step of the path: a tap target, or the screen you are on (no `data`). */
export interface Crumb {
  label: string;
  data?: string;
}

const MAX = 18;

/** Cut to `max` characters as the reader counts them, so an emoji or a letter
 *  with its marks is never split in half. */
export function short(s: string, max = MAX): string {
  const chars = [...new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(s)].map((g) => g.segment);
  return chars.length > max ? `${chars.slice(0, max - 1).join("").trimEnd()}…` : s;
}

/** A calendar day as the breadcrumbs name it: `Sun 6 Dec`. */
export function longDay(day: string): string {
  // Built from parts: en-GB writes "Sept", en-US puts a comma in.
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" })
    .formatToParts(new Date(`${day}T12:00:00Z`));
  const get = (t: string) => parts.find((x) => x.type === t)?.value ?? "";
  return `${get("weekday")} ${get("day")} ${get("month")}`;
}

/** The way back from a screen, `[‹ Sun 6 Dec] [‹ Bike ride]`, drawn at its
 *  bottom (owner, 2026-12-21). `path` ends with the screen you are on, which is
 *  not drawn: the screen's own title says where you are. Every step before it
 *  is a pill pointing back (‹ before the label; the LRM in front keeps it a ‹
 *  when the label is Hebrew), all in one left-aligned button row in one cell,
 *  each redrawing that screen in the same message. */
export function breadcrumbRow(path: Crumb[]): string {
  const cell = breadcrumbCell(path);
  return cell ? `<tr>${cell}</tr>` : "";
}

/** The breadcrumbs as one left-aligned cell, for a row that has other cells too. */
export function breadcrumbCell(path: Crumb[]): string {
  const up = path.slice(0, -1).filter((c) => c.data);
  if (!up.length) return "";
  const btns = up.map((c) => button(ltrLine(`‹ ${userText(short(c.label))}`), c.data!)).join("");
  return `<td><tg-button-row>${btns}</tg-button-row></td>`;
}

/** `breadcrumbRow` as a table of its own; "" when there is no way back. */
export function breadcrumbs(path: Crumb[]): string {
  const row = breadcrumbRow(path);
  return row ? `<table>${row}</table>` : "";
}
