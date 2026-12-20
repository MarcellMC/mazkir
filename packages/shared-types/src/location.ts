import type { Receipt } from "./receipt.js";

/** A message the server wants sent, riding back on a location point's response
 *  (location trips spec §6.1). Acknowledge it once sent, or it comes again. */
export interface LocationNotify {
  id: string;
  kind: "question" | "arrival" | "notice";
  receipt: Receipt;
  /** The trip it is about (null for a notice), and for a question the stop:
   *  the bot draws that trip card screen instead of the receipt. */
  trip_id?: string | null;
  stop?: string | null;
}

/** `POST /locations/points`. `notify` is present only with LOCATION_AWARENESS=on. */
export interface LocationIngestResponse {
  ok: boolean;
  notify?: LocationNotify[];
}

/** `POST /locations/trips/{id}/tap`: the redrawn message, a toast, and a question to hold. */
export interface TripTapResult {
  receipt: Receipt | null;
  toast: string | null;
  open_question: string | null;
}

// A trip is only ever approved, pending or asked; its parts also can be paused or dismissed.
export type TripCardState = "approved" | "pending" | "asked" | "dismissed";

/** A lettered map place near a stop; the distance is rounded to 10 m. No position. */
export interface TripCardPlace {
  letter: string;
  label: string;
  distance_m: number;
}

export interface TripCardPart {
  id: string;
  kind: "stop" | "leg" | "yours";
  name: string | null;
  state: "approved" | "pending" | "asked" | "pause" | "dismissed" | "route";
  start: string; // ISO with offset
  end: string;
  depth: number;
  guesses: string[];
  places: TripCardPlace[];
  /** A stop with no end yet: the tracker is still there. */
  open: boolean;
  /** What you did there (trip activities, 2026-12-19); null for a stop nobody named. */
  activity?: string | null;
  /** Where: a place you know or named ("at"), else the nearest map place ("by"). */
  place?: string | null;
  place_how?: "at" | "by";
  /** The first option, when it comes from your history at this place. */
  default?: string | null;
  /** The stop shows its default as a pending name: ✓ All right stores it. */
  defaulted?: boolean;
}

/** `GET /locations/trips/{id}/card` (trip card spec §4.1). */
export interface TripCard {
  id: string;
  version: number;
  name: string | null;
  state: TripCardState;
  left: string; // ISO with offset
  back: string | null; // null while the trip is open
  open: boolean;
  km: number | null;
  parts: TripCardPart[];
  can_undo: boolean;
  has_map: boolean;
  /** The name built from the activities ("Coffee and Sauna"), or how the trip moved. */
  built?: string | null;
  /** Where the stored name came from: `answer` (yours), `built`, `guess`, `user_block`… */
  source?: string | null;
  /** How the trip moved: "Walk", "Walk and bicycle". */
  mode?: string | null;
  /** Rename's suggestions for this card version (`POST /locations/trips/{id}/names`). */
  suggested?: string[];
}

/** `GET /locations/trips?date=YYYY-MM-DD`. */
export interface TripCardList {
  date: string;
  trips: TripCard[];
}

/** `POST /locations/trips/{id}/edit` body. `part` is a part id, `trip`, or `#<i>` (index into card.parts at `version`). */
export interface TripEditBody {
  version: number;
  op: string;
  part?: string;
  args?: Record<string, unknown>;
}

/** The 200 answer, and the body of a refusal (409, 404, 422, 500). A refusal's
 *  card is null when the server could not build one. */
export interface TripEditResult {
  card: TripCard | null;
  /** null when an applied edit has nothing to say (the server's ✓ with no habit tick, say). */
  toast: string | null;
}
