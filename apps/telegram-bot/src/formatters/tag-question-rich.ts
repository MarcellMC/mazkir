import type { InputFile } from "grammy";
import type { InputRichMessage } from "@grammyjs/types";
import type { TagQuestionAction, TagQuestionShown } from "@mazkir/shared-types";
import { escapeHtml, ltrLine, userText } from "./telegram.js";
import { button, cellButtons } from "./rich-buttons.js";

/** The one-tap line under a reply about a tag not on the owner's list (tags spec §5):
 *  ✓ adds it to the list, `#closest` swaps it on the item, ✕ drops it. Each question
 *  is its own message, so a tap edits only its own line.
 *
 *  Callback data is `tq:<id>:<a|s|x>`. The id is the server's 8 hex, so the data is
 *  16 bytes whatever the tag; the tag and the items stay on the server. */

const CODE: Record<TagQuestionAction, string> = { add: "a", swap: "s", remove: "x" };
export const ACTION_OF: Record<string, TagQuestionAction> = { a: "add", s: "swap", x: "remove" };

const QUESTION_ID = /^[0-9a-f]{8}$/;
export const TAG_QUESTION_TAP = /^tq:([0-9a-f]{8}):([asx])$/;

export function tagQuestionData(id: string, action: TagQuestionAction): string {
  return `tq:${id}:${CODE[action]}`;
}

function hashtag(tag: string): string {
  return `#${userText(tag)}`;
}

function line(text: string, buttons: string[]): InputRichMessage<InputFile> {
  const cells = buttons.length ? cellButtons(...buttons) : "";
  return { html: `<table><tr><td>${ltrLine(text)}</td>${cells}</tr></table>` };
}

export function buildTagQuestionRich(q: TagQuestionShown): InputRichMessage<InputFile> {
  // An id the server could not have made would put arbitrary text in the data attribute.
  const tap = (label: string, action: TagQuestionAction) =>
    QUESTION_ID.test(q.id) ? [button(escapeHtml(label), tagQuestionData(q.id, action))] : [];
  if (q.kind === "propose") {
    return line(`tag this ${hashtag(q.tag)}? It's not on your list`, [
      ...tap("✓", "add"), ...tap("✕", "remove"),
    ]);
  }
  if (q.closest) {
    return line(`did you mean ${hashtag(q.closest)}?`, [
      ...tap(`#${q.closest}`, "swap"), ...tap(`✓ Add #${q.tag}`, "add"), ...tap("✕", "remove"),
    ]);
  }
  return line(`${hashtag(q.tag)} is new`, [...tap("✓ Add", "add"), ...tap("✕", "remove")]);
}

/** The line once a tap settled it: no buttons left. */
export function buildTagSettledRich(q: TagQuestionShown, action: TagQuestionAction): InputRichMessage<InputFile> {
  const text =
    action === "add" ? `✓ ${hashtag(q.tag)} added`
    : action === "swap" ? hashtag(q.closest ?? q.tag)
    : "✕";
  return { html: `<p>${ltrLine(text)}</p>` };
}
