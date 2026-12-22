import type { TripCard } from "@mazkir/shared-types";
import { escapeHtml, userText } from "./telegram.js";
import { btn, tgTime, treeRows, typeToggle } from "./trip-tree.js";
import { tripPath, tripNameGuesses } from "./trip-screens-rich.js";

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
  if (card.mode) facts.push(escapeHtml(card.mode));
  facts.push(card.open || !card.back ? "still out" : `⌂ ${tgTime(card.back, "r")}`);
  // ⟲ and the map's theme sit right under the map.
  if (opts.hasMap || card.has_map) {
    html += `<table><tr><td align="right"><tg-button-row>${btn(card, "⟲", "bk", "trip")}${btn(card, "◐", "th", "trip")}</tg-button-row></td></tr></table>`;
  }
  html += `<p><b>${name}</b>&nbsp;&nbsp;${tgTime(card.left, "wD")}<br/>${facts.join(" · ")}</p>`;
  const typed = typeToggle(card, "trip", "c");
  // An unnamed trip asks, and its guesses sit right here: one tap names it (review 2.1).
  const asking = card.state === "asked";
  if (asking) {
    html += "<p><b>What was this trip?</b></p>" + typed.note;
    const guesses = tripNameGuesses(card).slice(0, 3).map((g, k) => btn(card, userText(g.slice(0, 30)), `a${k}`, "trip"));
    html += `<table><tr><td><tg-button-row>${[...guesses, typed.button].join("")}</tg-button-row></td></tr></table>`;
  } else {
    html += typed.note;
  }
  html += `<table compact>${treeRows(card, { withButtons: true }).join("")}</table>`;
  if (opts.note) html += `<p><i>${escapeHtml(opts.note)}</i></p>`;

  const unsettled = card.state !== "dismissed" && (card.state !== "approved" || card.parts.some((p) => p.state === "pending" || p.state === "asked"));
  const stillAsking = card.parts.filter((p) => p.kind === "stop" && p.state === "asked").length;
  const row1 = unsettled ? [
    btn(card, "✓ All right", "all", "trip", undefined, "success"),
    btn(card, "✕ Not right", "nr", "trip", undefined, "danger"),
    ...(stillAsking >= 3 ? [btn(card, "○ Rest were pauses", "rp", "trip")] : []),
  ] : [];
  const row2 = [
    ...(asking ? [] : [typed.button]),
    btn(card, "Rename ›", "rn", "trip"),
    btn(card, "Edit ›", "tm", "trip"),
    ...(card.can_undo ? [btn(card, "↶", "un", "trip")] : []),
  ];
  for (const row of [row1, row2].filter((r) => r.some(Boolean))) {
    html += `<table><tr><td align="right"><tg-button-row>${row.filter(Boolean).join("")}</tg-button-row></td></tr></table>`;
  }
  // The breadcrumbs last, at the bottom (owner, 2026-12-21); the map stays on top.
  return html + tripPath(card);
}
