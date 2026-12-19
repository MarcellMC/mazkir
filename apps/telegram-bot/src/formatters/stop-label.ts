import type { TripCardPart } from "@mazkir/shared-types";
import { userText } from "./telegram.js";

// What a stop is called (owner, 2026-12-14): its name, or for a stop nobody has
// named, simply "stop" with how long it lasted and the nearest place, as in
// "5 min stop near Corner Café". No "?" and no "unnamed".

/** "5 min", "1 h", "1 h 25 min"; null for a stop still going on. */
function length(p: TripCardPart): string | null {
  if (p.open || !p.end) return null;
  const mins = Math.round((Date.parse(p.end) - Date.parse(p.start)) / 60_000);
  if (!Number.isFinite(mins) || mins < 0) return null;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  if (!h) return `${m} min`;
  return m ? `${h} h ${m} min` : `${h} h`;
}

function nearest(p: TripCardPart): string | null {
  const [hit] = [...p.places].sort((a, b) => a.distance_m - b.distance_m);
  return hit?.label ?? null;
}

export const stopWord = (p: TripCardPart): string => [length(p), "stop"].filter(Boolean).join(" ");

/** The stop as plain text, for a crumb or a button. */
export function stopTitle(p: TripCardPart): string {
  if (p.name) return p.name;
  const near = nearest(p);
  return near ? `${stopWord(p)} near ${near}` : stopWord(p);
}

/** The stop for a screen's body: its name, or an italic "5 min stop" and where. */
export function stopLabelHtml(p: TripCardPart): string {
  if (p.name) return userText(p.name);
  const near = nearest(p);
  return `<i>${stopWord(p)}</i>${near ? ` near ${userText(near)}` : ""}`;
}

/** a row's length in small text, "28m", "1h 28m", "2h". */
export function shortDur(mins: number): string {
  if (!Number.isFinite(mins) || mins < 0) return "";
  const h = Math.floor(mins / 60);
  const m = Math.round(mins % 60);
  return h ? (m ? `${h}h ${m}m` : `${h}h`) : `${m}m`;
}

/** Minutes between two ISO times. */
export function spanMin(a: string, b: string): number {
  return Math.round((Date.parse(b) - Date.parse(a)) / 60_000);
}
