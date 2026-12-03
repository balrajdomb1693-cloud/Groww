/** Shapes mirrored from `backend/api/schemas.py`. Keep in sync. */

export interface Citation {
  title: string;
  url: string;
}

export interface ChatMeta {
  scheme: string | null;
  intent: string;
  latency_ms: number;
  mode: string | null;
  not_found: boolean;
  mixed: boolean;
  chunks: string[];
  scores: number[];
  timings: Record<string, number>;
}

export interface ChatResponse {
  answer: string;
  citations: Citation[];
  last_updated: string;
  refused: boolean;
  meta: ChatMeta;
}

export interface ExamplesResponse {
  examples: string[];
}

export type AnswerStatus =
  | "pending"
  | "answered"
  | "refused"
  | "not_found"
  | "blocked"
  | "error";

export type ChatPhase =
  | "idle"
  | "submitting"
  | "answered"
  | "refused"
  | "not_found"
  | "blocked"
  | "error";

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  /** User bubble text. Redacted after a PII rejection. */
  text?: string;
  /** The question this assistant reply belongs to; used by Retry. */
  question?: string;
  answer?: string;
  citations?: Citation[];
  lastUpdated?: string;
  status?: AnswerStatus;
  error?: string;
  retryable?: boolean;
  meta?: ChatMeta;
}

export interface ChatState {
  phase: ChatPhase;
  messages: ChatMessage[];
  pendingId: string | null;
}
