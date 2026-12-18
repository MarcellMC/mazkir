import { shortDur } from "./stop-label.js";
import type { InputFile } from "grammy";
import type { InputRichMessage } from "@grammyjs/types";
import type { DailyResponse, DailyBlock, DailyGap, DailyIncomplete } from "@mazkir/shared-types";
import { config } from "../config.js";
import { escapeHtml, userText } from "./telegram.js";
import { button, cellButtons } from "./rich-buttons.js";
import type { TripCard } from "@mazkir/shared-types";
import { tgTime, treeRows, treeDepth, treeRow } from "./trip-tree.js";

/** Rich messages are authored as HTML here rather than markdown because
 *  button syntax (`<tg-button>`) has no markdown equivalent. That also means
 *  escapeHtml remains the right tool for user text — a miss renders wrong
 *  rather than losing the whole message, which is what HTML parse_mode did. */

// Sunday-first, matching the Hebrew week. Index 0 == Sunday (getUTCDay()'s
// own numbering) through index 6 == Saturday.
const WEEKDAY_LETTERS = ["א", "ב", "ג", "ד", "ה", "ו", "ש"];

// One icon per weekday position, Sunday->Saturday: red diamond opens the
// week, small diamonds carry the weekdays, the compass/diamond turns toward
// Friday, and the candle marks Shabbat. Replaces a "✨ש" prefix that used to
// widen Saturday's button past the others and wrap onto a second line.
const WEEKDAY_ICONS = ["♦️", "🔸", "🔸", "🔸", "🔸", "💠", "🕯"];

// LRI/PDI (U+2066/U+2069) and the hyphenation point (U+2027, not the middot
// U+00B7 the user rejected) are all invisible in a diff or terminal. Hebrew
// is a strong-RTL script, so a bare "30‧א" reorders to display as "א‧30" —
// the isolate pair pins the date to the left by containing bidi reordering
// to just this run, without the side effects of an override (LRO) or mark
// (LRM). Drop any of the three and the label silently reverts to
// letter-first, or the wrap comes back, with nothing failing to signal it.
const LRI = "⁦";
const PDI = "⁩";
const HYPHENATION_POINT = "‧";

// The four states a row can be in, as exactly the characters chosen from
// on-device renders (spec §5.1). Not emoji-presentation variants: `⚠` used to
// render at a size that dominated the row, which is why it is gone.
//
// `✓` folds in what used to be `✅` (completed). The two occupied the same
// slot with nearly the same meaning, and where they diverged — a Google entry
// Google marks green, which is `completed` yet machine-inferred — the honest
// answer is `●`, because "the source says it was done" is one input to
// approval, not approval itself.
export const GLYPH_CONFIRMED = "✓";   // U+2713 — settled, counts
export const GLYPH_PENDING = "●";     // U+25CF — happened, waiting on you
export const GLYPH_GAP = "░";         // U+2591 — unaccounted
export const GLYPH_AHEAD = "◌";       // U+25CC — still ahead, no buttons

// A centred table cell is the only centring the rich grammar offers: `<p>` has
// no alignment at all, which is why the old `─`-run divider only looked
// centred when the dash count happened to match the message width, and drifted
// whenever it did not. `<sub>` shrinks it; middle dots thin it.
export const NOW_DIVIDER =
  '<table><tr><td align="center"><sub>' +
  "·".repeat(12) + " now " + "·".repeat(12) +
  "</sub></td></tr></table>";

function hours(minutes: number): string {
  return `${(minutes / 60).toFixed(1)}h`;
}

function shiftDate(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

function headerLabel(iso: string, today: string): string {
  const d = new Date(`${iso}T00:00:00Z`);
  const label = d.toLocaleDateString("en-GB", {
    weekday: "short", day: "numeric", month: "short", timeZone: "UTC",
  });
  return iso === today ? `${label} · today` : label;
}

/** Sources that mean "the user made this block directly", so its times are
 *  theirs to correct. Mirrors `_HUMAN_SOURCES` in
 *  `apps/vault-server/src/services/approval.py` — the same two values that
 *  make a block auto-approved are the ones whose times nothing upstream
 *  owns. */
const SELF_AUTHORED: ReadonlySet<string> = new Set(["manual", "photo"]);

function facetLabel(b: DailyBlock): string {
  // Render whichever facets exist: a block can have an activity without a
  // category (or vice versa) — Ship 6 populates them independently, and
  // discarding a partial classification throws away the only signal a
  // block has.
  if (b.activity && b.category) return `${escapeHtml(b.activity)} × ${escapeHtml(b.category)}`;
  if (b.activity) return escapeHtml(b.activity);
  if (b.category) return escapeHtml(b.category);
  return "";
}

/** A trip's stop or leg is drawn indented under the trip's own block
 *  (2026-12-02), and while the trip still waits on you its ✓ settles them
 *  too, so they carry only ✎. */
const CHILD_INDENT = "\u2003↳ ";

function tripParent(b: DailyBlock, blocks: DailyBlock[]): DailyBlock | undefined {
  if (!b.trip || b.trip.part === "trip") return undefined;
  return blocks.find((p) => p.trip?.id === b.trip!.id && p.trip.part === "trip");
}

function blockRow(b: DailyBlock, ahead: boolean, date: string, parent?: DailyBlock): string {
  const glyph = (parent ? CHILD_INDENT : "") + (ahead
    ? GLYPH_AHEAD
    : b.state === "approved" ? GLYPH_CONFIRMED : GLYPH_PENDING);
  // The later half of a block split at midnight says where it began. The row
  // itself cannot: storage keeps one row per calendar day, so a night's sleep
  // arrives here as 00:00–04:35 and reads as a start time Mazkir lost. It
  // goes beside the title rather than in the time cell, which is three
  // columns wide already. Outside `userText`'s isolate, so a Hebrew title
  // does not turn "(from 23:00)" around.
  const from = b.continues_from ? ` (from ${escapeHtml(b.continues_from)})` : "";
  const title = `<td>${userText(b.title)}${from}</td>`;
  const marker = b.habit_progress ? escapeHtml(b.habit_progress) : facetLabel(b);

  // Still going on: it runs to now (or on past midnight on the day it began),
  // and there is nothing to confirm or adjust until it ends.
  if (b.ongoing) {
    const end = b.end === "24:00" ? "…" : "now";
    return `<tr><td>${glyph} ${b.start}–${end}</td>${title}<td>ongoing</td></tr>`;
  }
  const time = `<td>${glyph} ${b.start}–${b.end}</td>`;

  // A still-ahead block gets no controls: it has not happened, so there is
  // nothing to confirm. That is what the `◌` is explaining.
  //
  // The exception is a proposal. A pending block the user authored can only be
  // one Mazkir proposed ("schedule these for later") — their own dictated
  // blocks auto-approve — and a proposal lives in the future by nature, so
  // hiding its controls until the time passed would leave it unadjustable.
  const proposal = b.state === "pending" && SELF_AUTHORED.has(b.source);
  if (ahead && !proposal) {
    return `<tr>${time}${title}<td>${marker}</td></tr>`;
  }

  if (b.state !== "pending") {
    // An approved block the *user authored* still gets ✎. Its times came from
    // a sentence ("05:00 - 15:00") or a tapped guess, so they are the times
    // most likely to be wrong, and approving is not the same as getting them
    // right. A calendar- or timeline-sourced row is deliberately excluded:
    // its times come from upstream, and this ship writes nothing back to
    // Google, so an edit there would silently disagree with the source.
    // There is nothing to confirm, so ✎ travels alone — no ✓, no ✕.
    if (SELF_AUTHORED.has(b.source)) {
      // The facet label moves in beside the title, because the third column
      // is now the button's and the table stays three columns wide. Nothing
      // is dropped: on the Sleep block that label is the activity.
      const titleWithMarker = marker
        ? `<td>${userText(b.title)} <sub>${marker}</sub></td>`
        : title;
      return `<tr>${time}${titleWithMarker}${cellButtons(
        button("✎", `block:edit:${date}:${b.id}`),
      )}</tr>`;
    }
    // Pending rows spend the third column on controls; approved rows spend it
    // on the facet label. The two are mutually exclusive, so the column never
    // holds both and the table stays three columns wide. Until Ship 6
    // populates activity/category that cell is usually empty on an approved
    // row, which matches the pre-Ship-5 rendering.
    return `<tr>${time}${title}<td>${marker}</td></tr>`;
  }

  if (parent && parent.state === "pending" && !parent.ongoing) {
    return `<tr>${time}${title}${cellButtons(button("✎", `block:edit:${date}:${b.id}`))}</tr>`;
  }

  // The date rides in the callback because the button must address the day it
  // was drawn for. Deriving "today" in the handler instead would make every
  // control on a browsed day act on the wrong date.
  return `<tr>${time}${title}${cellButtons(
    button(GLYPH_CONFIRMED, `block:approve:${date}:${b.id}`, "success"),
    button("✕", `block:dismiss:${date}:${b.id}`, "danger"),
    button("✎", `block:edit:${date}:${b.id}`),
  )}</tr>`;
}

function gapRow(g: DailyGap, date: string): string {
  const start = toMinutes(g.start);
  // `end` may be "24:00" — day_coverage emits it for a gap running to end of
  // day. toMinutes handles it arithmetically (1440), which is what the fill
  // endpoint wants anyway.
  const end = toMinutes(g.end);
  const time = `<td>${GLYPH_GAP} ${g.start}–${g.end}</td>`;

  if (g.proposal) {
    // A proposal is a question with a ✕ beside it, so it carries the same
    // controls as a pending block. The day count is shown so the guess can be
    // judged rather than trusted.
    // `days_seen: 0` is the overnight cold-start seed, not an observation —
    // gap_proposals.py returns it when a gap contains the core of the night
    // and history has nothing to say. Rendering it as "0/14" read as
    // "never seen this", which argues against the very guess it labels, so
    // the seed says what it is instead of showing a count it does not have.
    const seen = g.proposal.days_seen > 0
      ? `${g.proposal.days_seen}/14`
      : "a guess";
    // The guess is highlighted, never asked: no "?" in the UI (owner, 2026-12-14).
    return `<tr>${time}<td><mark>${userText(g.proposal.name)}</mark> <sub>${seen}</sub></td>` +
      cellButtons(
        button(GLYPH_CONFIRMED, `prop:approve:${date}:${start}:${end}`, "success"),
        button("✕", `prop:dismiss:${date}:${start}:${end}`, "danger"),
        button("✎", `prop:edit:${date}:${start}:${end}`),
      ) + "</tr>";
  }

  return `<tr>${time}<td>—</td>` + cellButtons(
    button(`+ ${hours(g.minutes)}`, `gap:fill:${date}:${start}:${end}`),
  ) + "</tr>";
}

const MINUTES_PER_DAY = 24 * 60;

/** "HH:MM" -> minutes since midnight. Deliberately not a `Date` parse — the
 *  spec is explicit that block/gap `start` values are wall-clock offsets,
 *  not calendar timestamps, and parsing them as dates would drag in a
 *  timezone this arithmetic has no business knowing about. */
function toMinutes(hhmm: string): number {
  const [h, m] = hhmm.split(":").map(Number);
  return (h ?? 0) * 60 + (m ?? 0);
}

/** Sunday of the week containing `iso`, computed with the same UTC-safe
 *  arithmetic as `shiftDate` (parse with an explicit `Z`, only
 *  `setUTCDate`/`getUTCDay`/`toISOString` — never a local-time getter, which
 *  would shift the result across a DST boundary). `getUTCDay()` already
 *  returns 0 for Sunday, so shifting back by that many days lands on it. */
function weekStart(iso: string): string {
  const d = new Date(`${iso}T00:00:00Z`);
  return shiftDate(iso, -d.getUTCDay());
}

/** Fixed Sunday->Saturday week, so a given weekday always sits in the same
 *  column and the arrows page a week at a time rather than sliding the
 *  centre day around. Button labels are plain text only — Bot API 10.3
 *  buttons accept "only plain text, RichTextCustomEmoji and
 *  RichTextDateTime entities" (@grammyjs/types 5.0.0), so there is no bold,
 *  superscript, or font-size markup available to mark Saturday gold; the
 *  per-day icon (see WEEKDAY_ICONS) is the deliberate substitute. Each label
 *  is two lines joined by a literal "\n" — icon on top, date+letter below —
 *  which Bot API renders as a line break inside the button. A single-line
 *  "✨ש5" label used to wrap onto a second line on-device because the
 *  sparkle made Saturday's label wider than the others; splitting the icon
 *  onto its own line removes the width mismatch that caused the wrap. */
function weekBar(selected: string): string {
  const sunday = weekStart(selected);
  const buttons = WEEKDAY_LETTERS.map((letter, offset) => {
    const iso = shiftDate(sunday, offset);
    const day = Number(iso.slice(8, 10));
    const icon = WEEKDAY_ICONS[offset];
    const style = iso === selected ? ' style="success"' : "";
    const label = `${icon}\n${LRI}${day}${HYPHENATION_POINT}${letter}${PDI}`;
    return `<tg-button type="callback_data" data="day:${iso}"${style}>${label}</tg-button>`;
  });
  return `<tg-button-row align="center">${buttons.join("")}</tg-button-row>`;
}

function navBar(selected: string): string {
  return (
    `<tg-button-row align="center">` +
    `<tg-button type="callback_data" data="day:${shiftDate(selected, -7)}">‹</tg-button>` +
    `<tg-button type="callback_data" data="day:today">today</tg-button>` +
    `<tg-button type="callback_data" data="day:${shiftDate(selected, 7)}">›</tg-button>` +
    `</tg-button-row>`
  );
}

// The server works in Asia/Jerusalem, which is ahead of UTC, so its date
// rolls over first. Deriving "today" from toISOString() here would drop the
// "· today" suffix for the first two or three hours of every local day.
// Read from VAULT_TIMEZONE (config.ts, same fallback as the server's
// VAULT_TIMEZONE default in apps/vault-server/src/config.py) rather than
// hardcoded: the two must agree, or this label silently diverges the moment
// either side's timezone changes.
function todayInVaultTimezone(): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: config.vaultTimezone }).format(new Date());
}

/** Everything under the timeline that /day and its tree version share: the
 *  approve-all button, todos, blocks that need a time, and notes. */
function appendTail(parts: string[], data: DailyResponse, elapsedMinutes: number): void {
  // The count is in the label deliberately: approve-all includes gap
  // proposals (spec §5.6), so the number tells you how many things it will
  // actually act on rather than hiding them behind the word "all". Only
  // elapsed pending blocks count — a still-ahead one has no buttons and
  // approve-all skips it server-side too.
  const pendingCount =
    data.blocks.filter(
      (b) => b.state === "pending" && !b.ongoing && toMinutes(b.start) < elapsedMinutes,
    ).length +
    data.gaps.filter((g) => g.proposal !== null).length;
  if (pendingCount > 0) {
    parts.push(
      `<p>&nbsp;</p><tg-button-row align="center">` +
      button(
        `${GLYPH_CONFIRMED} approve all ${pendingCount}`,
        `day:approveall:${data.date}`,
        "primary",
      ) +
      "</tg-button-row>",
    );
  }

  // Timed todos already appear above as blocks; showing them again here
  // would render the same commitment twice.
  const untimed = (data.todos ?? []).filter((t) => !t.scheduled_at);
  if (untimed.length > 0) {
    const items = untimed.map((t) => {
      const box = t.done ? '<input type="checkbox" checked>' : '<input type="checkbox">';
      const dur = t.duration_minutes != null ? ` (${t.duration_minutes}m)` : "";
      return `<li>${box}${escapeHtml(t.text)}${escapeHtml(dur)}</li>`;
    });
    parts.push(`<h3>☑️ Todos</h3>`);
    parts.push(`<ul>${items.join("")}</ul>`);
  }

  // Read-only text, no buttons: a block is completed by talking, and a
  // button that opens a conversation is machinery this view does not need.
  const incomplete = data.incomplete ?? [];
  if (incomplete.length > 0) {
    const items = incomplete.map((b: DailyIncomplete) => {
      const known = b.start ? `started ${b.start}` : b.end ? `ended ${b.end}` : "no times";
      const want = b.missing.includes("start_time") ? "no start time" : "no end time";
      return `<li>⏱ <b>${userText(b.title)}</b> — ${escapeHtml(known)}, ${escapeHtml(want)}</li>`;
    });
    parts.push(`<h3>⏱ Needs a time</h3>`);
    parts.push(`<ul>${items.join("")}</ul>`);
  }

  if (data.notes && data.notes.length > 0) {
    const items = data.notes.map((n) => {
      const text = n.text ?? (n.caption ? `📷 ${n.caption}` : "📷");
      return `<li>${escapeHtml(text)}</li>`;
    });
    parts.push(`<h3>📝 Notes</h3>`);
    parts.push(`<ul>${items.join("")}</ul>`);
  }
}

export function buildDayRich(data: DailyResponse): InputRichMessage<InputFile> {
  const today = todayInVaultTimezone();
  const parts: string[] = [];

  parts.push(`<h2>${escapeHtml(headerLabel(data.date, today))}</h2>`);

  // The summary and the refresh button share a one-row table, because
  // `<td align="right">` is the only right-alignment the rich grammar offers.
  // The `<h2>` stays outside it: table cells take inline formatting only, so
  // a heading inside one degrades to bold body text.
  parts.push(
    "<table><tr>" +
    `<td><sub>${hours(data.coverage.confirmed_minutes)} confirmed · ` +
    `${hours(data.coverage.pending_minutes)} pending · ` +
    `${hours(data.coverage.unaccounted_minutes)} unaccounted</sub></td>` +
    `<td align="right"><tg-button-row>` +
    button("⟲", `day:refresh:${data.date}`) +
    "</tg-button-row></td>" +
    "</tr></table>",
  );

  // Blocks and gaps interleave in time order: a gap is a hole between
  // blocks, so reading them as one sequence is the whole point.
  //
  // `elapsed_minutes` carries the "is it today" signal for free (past day
  // -> 1440, future day -> 0, today -> strictly between), so there is no
  // timezone comparison here — a row is "ahead" purely by comparing its
  // start to that number.
  const elapsedMinutes = data.coverage.elapsed_minutes;
  const rows = [
    ...data.blocks.map((b) => {
      const ahead = toMinutes(b.start) >= elapsedMinutes;
      const parent = tripParent(b, data.blocks);
      // A child sorts right after its trip, in its own time order, so nothing
      // else that started meanwhile lands between them.
      const at = parent ? `${parent.start}|${b.start}` : b.start;
      return { at, ahead, html: blockRow(b, ahead, data.date, parent) };
    }),
    // Gap rows never carry `◌`: the server already excludes future time
    // from `unaccounted`, so a gap starting at or after `elapsed_minutes`
    // does not occur in practice, but the split still needs to place it on
    // the correct side if it ever did.
    ...data.gaps.map((g) => ({ at: g.start, ahead: toMinutes(g.start) >= elapsedMinutes, html: gapRow(g, data.date) })),
  ].sort((a, b) => a.at.localeCompare(b.at));

  if (rows.length === 0) {
    parts.push("<p>no blocks</p>");
  } else {
    // The divider only makes sense on today: on a past day everything is
    // elapsed, on a future day everything is ahead, and a rule that emits
    // above or below the whole table is noise rather than a divider.
    const isToday = elapsedMinutes > 0 && elapsedMinutes < MINUTES_PER_DAY;
    const elapsedRows = rows.filter((r) => !r.ahead);
    const aheadRows = rows.filter((r) => r.ahead);

    if (isToday && elapsedRows.length > 0 && aheadRows.length > 0) {
      parts.push(`<table>${elapsedRows.map((r) => r.html).join("")}</table>`);
      parts.push(NOW_DIVIDER);
      parts.push(`<table>${aheadRows.map((r) => r.html).join("")}</table>`);
    } else {
      parts.push(`<table>${rows.map((r) => r.html).join("")}</table>`);
    }
  }

  appendTail(parts, data, elapsedMinutes);

  // One rule for all navigation, week bar and nav grouped beneath it. This
  // removes an `<hr>` rather than adding one: with two rules in the message
  // the now divider stopped being unambiguous, which is what the comment on
  // this divider's predecessor recorded.
  parts.push("<p>&nbsp;</p><hr>");
  parts.push(weekBar(data.date));
  parts.push("<p>&nbsp;</p>");
  parts.push(navBar(data.date));

  return { html: parts.join("\n") };
}

// ---------------------------------------------------------------------------
// The tree /day (trip card sandbox, spec 2026-12-07 §6.3), behind TRIP_CARD.
// ---------------------------------------------------------------------------

function offsetMinutes(ms: number): number {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: config.vaultTimezone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  }).formatToParts(new Date(ms));
  const g = (t: string) => Number(parts.find((x) => x.type === t)?.value);
  return Math.round((Date.UTC(g("year"), g("month") - 1, g("day"), g("hour"), g("minute"), g("second")) - ms) / 60000);
}

/** An ISO moment (with the vault zone's offset) for a wall-clock `HH:MM` on
 *  `date`; "24:00" is the next midnight. DST-safe: the offset is the zone's at
 *  that very instant. */
function isoAt(date: string, hhmm: string): string {
  const wall = Date.parse(`${date}T00:00:00Z`) + toMinutes(hhmm) * 60_000;
  let off = offsetMinutes(wall);
  off = offsetMinutes(wall - off * 60_000);
  const sign = off < 0 ? "-" : "+";
  const abs = Math.abs(off);
  const stamp = new Date(wall).toISOString().slice(0, 16);
  return `${stamp}:00${sign}${String(Math.floor(abs / 60)).padStart(2, "0")}:${String(abs % 60).padStart(2, "0")}`;
}

/** The local date and clock time of an ISO moment, in the vault zone. */
function localOf(iso: string): { date: string; hhmm: string } {
  const ms = Date.parse(iso);
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: config.vaultTimezone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(new Date(ms));
  const g = (t: string) => parts.find((x) => x.type === t)?.value ?? "00";
  return { date: `${g("year")}-${g("month")}-${g("day")}`, hhmm: `${g("hour")}:${g("minute")}` };
}

function treeBlockRow(b: DailyBlock, ahead: boolean, date: string, rails: number, cols: number): string {
  const glyph = ahead ? GLYPH_AHEAD : b.state === "approved" ? GLYPH_CONFIRMED : GLYPH_PENDING;
  const sub = b.habit_progress ? ` <sub>${escapeHtml(b.habit_progress)}</sub>` : "";
  const t = (hhmm: string) => tgTime(isoAt(date, hhmm));
  // start, title, the length in small text; no end.
  const len = b.ongoing ? "now" : shortDur(toMinutes(b.end) - toMinutes(b.start));
  const text = `${glyph} ${t(b.start)}  ${userText(b.title)} <sub>${len}</sub>${sub}`;
  const edit = button("›", `block:edit:${date}:${b.id}`);
  const proposal = b.state === "pending" && SELF_AUTHORED.has(b.source);
  let bs: string[] = [];
  if (b.ongoing || (ahead && !proposal)) bs = [];
  else if (b.state === "pending") {
    bs = [
      button(GLYPH_CONFIRMED, `block:approve:${date}:${b.id}`, "success"),
      button("✕", `block:dismiss:${date}:${b.id}`, "danger"),
      edit,
    ];
  } else if (SELF_AUTHORED.has(b.source)) bs = [edit];
  return treeRow(rails, cols, text, bs);
}

function treeGapRow(g: DailyGap, date: string, cols: number): string {
  const start = toMinutes(g.start);
  const end = toMinutes(g.end);
  const span = `${tgTime(isoAt(date, g.start))}–${tgTime(isoAt(date, g.end))}`;
  if (g.proposal) {
    const seen = g.proposal.days_seen > 0 ? `${g.proposal.days_seen}/14` : "a guess";
    return treeRow(0, cols, `${GLYPH_PENDING} ${span}  <mark><i>${userText(g.proposal.name)}</i></mark> <sub>${seen}</sub>`, [
      button(GLYPH_CONFIRMED, `prop:approve:${date}:${start}:${end}`, "success"),
      button("✕", `prop:dismiss:${date}:${start}:${end}`, "danger"),
      button("✎", `prop:edit:${date}:${start}:${end}`),
    ]);
  }
  return treeRow(0, cols, `${GLYPH_GAP} ${span}  <sub>${hours(g.minutes)}</sub>`, [
    button("+", `gap:fill:${date}:${start}:${end}`),
  ]);
}

/** « -7 days, ‹ -1, today, › +1, » +7 around the selected date. */
function weekNav(selected: string): string {
  const b = (label: string, to: string) => `<tg-button type="callback_data" data="day:${to}">${label}</tg-button>`;
  return (
    `<tg-button-row align="center">` +
    b("«", shiftDate(selected, -7)) + b("‹", shiftDate(selected, -1)) +
    b("today", "today") +
    b("›", shiftDate(selected, 1)) + b("»", shiftDate(selected, 7)) +
    `</tg-button-row>`
  );
}

/** /day with each trip drawn as its full tree, behind TRIP_CARD. Blocks that
 *  belong to a drawn trip are not drawn again; one whose trip is not among
 *  `trips` (the list failed, or it was joined away) is drawn as a plain block. */
export function buildDayTreeRich(data: DailyResponse, trips: TripCard[]): InputRichMessage<InputFile> {
  const today = todayInVaultTimezone();
  const parts: string[] = [];
  parts.push(`<h2>${escapeHtml(headerLabel(data.date, today))}</h2>`);
  parts.push(
    "<table><tr>" +
    `<td><sub>${hours(data.coverage.confirmed_minutes)} confirmed · ` +
    `${hours(data.coverage.pending_minutes)} pending · ` +
    `${hours(data.coverage.unaccounted_minutes)} unaccounted</sub></td>` +
    `<td align="right"><tg-button-row>` + button("⟲", `day:refresh:${data.date}`) + "</tg-button-row></td>" +
    "</tr></table>",
  );

  const elapsed = data.coverage.elapsed_minutes;
  // /day D is a calendar day, while the server's trip lists are logical days
  // (05:00 boundary): draw the trips D's blocks name, plus those that left on
  // calendar date D (ruling R30). A trip that began the day before sits at 00:00.
  const named = new Set(data.blocks.flatMap((b) => (b.trip ? [b.trip.id] : [])));
  const seen = new Set<string>();
  const shown = trips.filter((t) => {
    if (seen.has(t.id)) return false;
    seen.add(t.id);
    return named.has(t.id) || localOf(t.left).date === data.date;
  });
  const drawn = new Set(shown.map((t) => t.id));
  const depth = shown.reduce((d, t) => Math.max(d, treeDepth(t)), 0);
  const cols = depth + 1;

  const rows: { at: number; ahead: boolean; html: string }[] = [];
  for (const t of shown) {
    const l = localOf(t.left);
    const at = l.date === data.date ? toMinutes(l.hhmm) : 0;
    rows.push({
      at, ahead: !t.open && at >= elapsed,
      html: treeRows(t, { withButtons: true, tripButtons: true, day: data.date, depth }).join(""),
    });
  }
  // A block of yours a drawn trip already nests ("yours:<id>", cut to 40 characters) is not drawn twice.
  const nested = shown.flatMap((t) => t.parts.filter((p) => p.id.startsWith("yours:")).map((p) => p.id.slice(6)));
  for (const b of data.blocks) {
    if (b.trip && drawn.has(b.trip.id)) continue;
    if (nested.some((n) => n && b.id.startsWith(n))) continue;
    const at = toMinutes(b.start);
    const ahead = at >= elapsed;
    rows.push({ at, ahead, html: treeBlockRow(b, ahead, data.date, 0, cols) });
  }
  for (const g of data.gaps) {
    const at = toMinutes(g.start);
    rows.push({ at, ahead: at >= elapsed, html: treeGapRow(g, data.date, cols) });
  }
  rows.sort((a, b) => a.at - b.at);

  if (rows.length === 0) {
    parts.push("<p>no blocks</p>");
  } else {
    const isToday = elapsed > 0 && elapsed < MINUTES_PER_DAY;
    const past = rows.filter((r) => !r.ahead);
    const ahead = rows.filter((r) => r.ahead);
    if (isToday && past.length > 0 && ahead.length > 0) {
      parts.push(`<table compact>${past.map((r) => r.html).join("")}</table>`);
      parts.push(NOW_DIVIDER);
      parts.push(`<table compact>${ahead.map((r) => r.html).join("")}</table>`);
    } else {
      parts.push(`<table compact>${rows.map((r) => r.html).join("")}</table>`);
    }
  }

  appendTail(parts, data, elapsed);

  parts.push("<p>&nbsp;</p><hr>");
  parts.push(weekBar(data.date));
  parts.push("<p>&nbsp;</p>");
  parts.push(weekNav(data.date));
  return { html: parts.join("\n") };
}
