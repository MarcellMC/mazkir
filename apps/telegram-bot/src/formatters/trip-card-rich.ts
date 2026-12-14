import type { TripCard } from "@mazkir/shared-types";
import { escapeHtml, userText } from "./telegram.js";
import { btn, tgTime, treeRows } from "./trip-tree.js";
import { tripPath } from "./trip-screens-rich.js";

function duration(card: TripCard): string {
  if (!card.back) return "";
  const mins = Math.round((Date.parse(card.back) - Date.parse(card.left)) / 60000);
  if (!Number.isFinite(mins) || mins < 0) return "";
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return h ? `${h} h ${m} min` : `${m} min`;
}

/** The trip card as rich HTML. With `hasMap` it begins with the literal image
 *  tag `sendRichWithPhoto` looks for. */
export function tripCardRich(card: TripCard, opts: { hasMap: boolean; note?: string }): string {
  let html = opts.hasMap ? '<img src="tg://photo?id=map"/>' : "";
  const name = card.name ? userText(card.name) : "Unnamed trip";
  const facts: string[] = [];
  const dur = duration(card);
  if (dur) facts.push(dur);
  if (card.km !== null && card.km !== undefined) facts.push(`${card.km.toFixed(1)} km`);
  facts.push(card.open || !card.back ? "still out" : `home ${tgTime(card.back, "r")}`);
  html += tripPath(card);
  html += `<p><b>${name}</b>&nbsp;&nbsp;${tgTime(card.left, "wD")}<br/>${facts.join(" · ")}</p>`;
  // An unnamed trip asks, as its message did: a typed answer names it (✎ Edit trip offers guesses).
  if (card.state === "asked") html += "<p><b>What was this trip?</b></p>";
  html += `<table compact>${treeRows(card, { withButtons: true }).join("")}</table>`;
  if (opts.note) html += `<p><i>${escapeHtml(opts.note)}</i></p>`;

  const unsettled = card.state !== "dismissed" && (card.state !== "approved" || card.parts.some((p) => p.state === "pending" || p.state === "asked"));
  const menu = [
    ...(unsettled
      ? [btn(card, "✓ All right", "all", "trip", undefined, "success"), btn(card, "✕ Not right", "nr", "trip", undefined, "danger")]
      : []),
    btn(card, "✎ Edit trip", "tm", "trip"),
    ...(card.can_undo ? [btn(card, "↶ Undo", "un", "trip")] : []),
  ].filter(Boolean);
  html += `<table><tr><td align="right"><tg-button-row>${menu.join("")}</tg-button-row></td></tr></table>`;
  return html;
}
