import { escapeHtml } from "./telegram.js";
import { button } from "./rich-buttons.js";

/** One step of the path: a tap target, or the screen you are on (no `data`). */
export interface Crumb {
  label: string;
  data?: string;
}

const MAX = 18;

function short(s: string): string {
  return s.length > MAX ? `${s.slice(0, MAX - 1).trimEnd()}…` : s;
}

/** A calendar day as the breadcrumbs name it: `Sun 6 Dec`. */
export function longDay(day: string): string {
  // Built from parts: en-GB writes "Sept", en-US puts a comma in.
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" })
    .formatToParts(new Date(`${day}T12:00:00Z`));
  const get = (t: string) => parts.find((x) => x.type === t)?.value ?? "";
  return `${get("weekday")} ${get("day")} ${get("month")}`;
}

/** The path to a screen, `[Sun 6 Dec ›] [Bike ride ›] **Sauna**`, at its top
 *  (look b, the owner's pick in the sandbox, 2026-12-10). Every step but the
 *  last is a pill in one button row in one cell, and redraws that screen in the
 *  same message; the last is where you are, in bold in the next cell. */
export function breadcrumbs(path: Crumb[]): string {
  if (!path.length) return "";
  const last = path[path.length - 1]!;
  const up = path.slice(0, -1).filter((c) => c.data);
  const btns = up.map((c) => button(`${escapeHtml(short(c.label))} ›`, c.data!)).join("");
  const cell = btns ? `<td><tg-button-row>${btns}</tg-button-row></td>` : "";
  return `<table><tr>${cell}<td><b>${escapeHtml(short(last.label))}</b></td></tr></table>`;
}
