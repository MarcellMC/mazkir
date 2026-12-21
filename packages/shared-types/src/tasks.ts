export interface Task {
  name: string;
  status: string;
  priority: number;
  /** The deadline (a card's `due`), YYYY-MM-DD; null with none */
  due_date?: string | null;
  category?: string;
  google_event_id?: string | null;
  /** Vault path, e.g. "40-tasks/active/buy-groceries.md" */
  path?: string;
}

/** A distinct wikilink in a task's body, with the label its button shows. */
export interface TaskLink {
  target: string;
  /** The link's alias, else the note's frontmatter `name`, else the filename in words */
  label: string;
}

/** Full task detail from GET /tasks/{slug} — frontmatter + note body. */
export interface TaskDetail extends Task {
  /** Filename stem, e.g. "Renew passport" — stable id for callbacks */
  slug: string;
  path: string;
  tokens_on_completion?: number;
  created?: string | null;
  updated?: string | null;
  /** Markdown body of the task note (without frontmatter) */
  content: string;
  /** The card's free-form `state` (waiting_on, next, follow_up, …), dates as YYYY-MM-DD */
  state: Record<string, unknown> | null;
  links: TaskLink[];
}

/** GET /tasks/{slug}/links/{i}: the note the i-th distinct wikilink names. */
export interface TaskNote {
  name: string;
  content: string;
}

export type BoardKind = "coming_up" | "overdue" | "missed" | "idle" | "other";
export type BoardReason = "due" | "follow_up" | "overdue" | "missed" | "idle";

/** A pending row on the board. */
export interface BoardItem {
  name: string;
  slug: string;
  priority: number;
  /** YYYY-MM-DD, or null with no deadline */
  due: string | null;
  reason: BoardReason | null;
  kind: BoardKind;
  /** Days until due (coming_up), overdue or missed, or idle; null otherwise */
  days: number | null;
  repeating: boolean;
  /** False for a card listed for its `state.follow_up` that is not a task: it opens, never done or dropped */
  task: boolean;
}

/** A done-today or dropped-today row. */
export interface BoardDoneItem {
  name: string;
  slug: string;
  priority: number;
}

/** GET /tasks/board — paused tasks are left out; a task appears in one section only. */
export interface TaskBoard {
  /** YYYY-MM-DD */
  today: string;
  coming_up: BoardItem[];
  needs_decision: BoardItem[];
  by_priority: BoardItem[];
  repeating: BoardItem[];
  done_today: BoardDoneItem[];
  dropped: BoardDoneItem[];
}

export type TaskAction = "done" | "drop" | "pause" | "resume" | "skip" | "new_date";

/** POST /tasks/{slug}/decide body. */
export interface TaskDecision {
  action: TaskAction;
  /** YYYY-MM-DD, with new_date */
  new_due?: string;
}

/** What POST /tasks/{slug}/undo takes back: held by the bot, sent back as the body. */
export interface TaskUndo {
  action: "done" | "drop";
  /** A repeating task's due before its ✓ */
  prev_due?: string | null;
}

export interface TaskDecisionResult {
  ok: boolean;
  name: string;
  toast: string;
  /** Present after done and drop */
  undo?: TaskUndo;
}

/** POST /tasks/{slug}/undo and /restore. */
export interface TaskToast {
  ok: boolean;
  toast: string;
}

export interface TasksResponse {
  tasks: Task[];
}
