import type { Receipt } from "./receipt.js";

export type Intent =
  | "HABIT_COMPLETION"
  | "HABIT_CREATION"
  | "TASK_CREATION"
  | "TASK_COMPLETION"
  | "GOAL_CREATION"
  | "QUERY"
  | "GENERAL_CHAT";

export interface Attachment {
  type: "photo" | "location";
  /** base64-encoded image bytes (photo only) */
  data?: string;
  /** MIME type, e.g. "image/jpeg" (photo only) */
  mime_type?: string;
  /** e.g. "photo_2026-03-04_14-30.jpg" (photo only) */
  filename?: string;
  /** Telegram message timestamp ISO string — fallback when EXIF is stripped (photo only) */
  telegram_date?: string;
  /** Location fields */
  latitude?: number;
  longitude?: number;
  /** Venue name if sent as venue */
  title?: string;
}

export interface ReplyContext {
  /** Text of the message being replied to */
  text: string;
  /** Whether the original was from user or assistant (bot) */
  from: "user" | "assistant";
  /** The interval, as full local timestamps, when the message answered is
   *  the bot's own gap question ("04:35–14:06 on 2026-12-18 is unaccounted").
   *  Its words named the date and the agent still re-derived it (2026-12-18). */
  gap?: { start: string; end: string };
}

export interface ForwardContext {
  /** Name of the original sender/channel */
  from_name: string;
  /** Text content of the forwarded message */
  text: string;
  /** Original message date ISO string */
  date?: string;
}

export interface MessageRequest {
  text: string;
  chat_id: number;
  attachments?: Attachment[];
  reply_to?: ReplyContext;
  forwarded_from?: ForwardContext;
  selected_date?: string;
  /** Telegram's message id: a repeat is answered from the first turn (fast-lane spec §10). */
  message_id?: number;
}

/** An item a tag question is about: a vault file, or a ledger block on its date. */
export type TagItemRef =
  | { kind: "file"; path: string }
  | { kind: "event"; date: string; event_id: string };

/** A tag not on the owner's list (tags spec §5). `new`: the owner typed it, it was
 *  written and is asked about. `propose`: Mazkir wanted it, and nothing is written
 *  until ✓. One per tag per turn; `refs` lists every item it was for. */
export interface TagQuestion {
  id: string;
  kind: "new" | "propose";
  tag: string;
  /** The nearest listed tag, offered as "did you mean". */
  closest: string | null;
  refs: TagItemRef[];
}

export type TagQuestionAction = "add" | "swap" | "remove";

/** A tag question as the tap route answers about it: what was asked, and how it settled. */
export interface TagQuestionShown {
  id: string;
  kind: "new" | "propose";
  tag: string;
  closest: string | null;
  settled?: TagQuestionAction | null;
}

/** `POST /tags/questions/{id}/{action}`. `line` is the question to draw again while it is
 *  still open, null once settled; `question` is what was asked, for the settled line. */
export interface TagQuestionTapResult {
  toast: string;
  line: TagQuestionShown | null;
  question: TagQuestionShown;
}

export interface MessageResponse {
  intent: Intent;
  response: string;
  data?: Record<string, unknown>;
  awaiting_confirmation?: boolean;
  pending_action_id?: string;
  /** Options this confirmation offers. Absent/empty means a plain
   *  free-text yes/no gate. */
  confirmation_choices?: { value: string; label: string }[] | null;
  /** Present when the fast lane acted (FAST_LANE_MODE=on). */
  receipt?: Receipt | null;
  /** Receipts for trips the agent edited this turn, sent under the reply. */
  trip_receipts?: Receipt[];
  /** Tags this turn wrote or wanted that are not on the owner's list; one question line each. */
  tag_questions?: TagQuestion[];
  /** Set when the fast lane is on. "in_flight": the same message_id is still
   *  being handled, and nothing ran for this delivery. */
  route?: "fast" | "mixed" | "fallthrough" | "router_fallback" | "error" | "in_flight";
}

export interface ConfirmationRequest {
  chat_id: number;
  action_id: string;
  response: string;
}
