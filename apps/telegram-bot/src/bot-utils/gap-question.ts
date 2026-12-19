/**
 * The question `/day` asks about a gap, and the interval read back out of it.
 *
 * Both halves live here so the wording and its parser cannot drift apart. The
 * answer to a gap question used to reach the agent as words only: "04:35–14:06
 * on 2026-12-18 is unaccounted — what was it?", answered "Sleep", was stored
 * as a sleep from 2026-12-17 04:35 — the agent re-derived the date from "after
 * the night out" (2026-12-18). Parsing the text rather than remembering what
 * was asked means a Telegram reply still carries the interval after a restart.
 */

const GAP_RE = /(\d{2}):(\d{2})–(\d{2}):(\d{2}) on (\d{4}-\d{2}-\d{2}) is unaccounted/;

/** The opening of every gap question. `start` and `end` are "HH:MM"; a gap
 *  running to midnight ends "24:00". */
export function gapQuestion(date: string, start: string, end: string): string {
  return `${start}–${end} on ${date} is unaccounted — what was it?`;
}

function nextDay(date: string): string {
  const d = new Date(`${date}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  return d.toISOString().slice(0, 10);
}

/** The interval a gap question asked about, as full local timestamps, or null
 *  when `text` is not one. "24:00" becomes 00:00 the next day. */
export function parseGapQuestion(text: string): { start: string; end: string } | null {
  const m = GAP_RE.exec(text);
  if (!m) return null;
  const [, sh, sm, eh, em, date] = m as unknown as [string, string, string, string, string, string];
  const start = `${date}T${sh}:${sm}:00`;
  const end = eh === "24" && em === "00"
    ? `${nextDay(date)}T00:00:00`
    : `${date}T${eh}:${em}:00`;
  return { start, end };
}
