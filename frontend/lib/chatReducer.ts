import type { ChatMessage, ChatPhase, ChatResponse, ChatState } from "./types";

export const MAX_QUESTION_CHARS = 500;

export type ChatAction =
  | {
      type: "START";
      question: string;
      userId: string;
      assistantId: string;
    }
  | { type: "RESOLVE"; id: string; response: ChatResponse }
  | { type: "FAIL"; id: string; error: string; retryable: boolean }
  | { type: "BLOCK"; id: string; userId: string; message: string }
  | { type: "RETRY"; id: string }
  | { type: "RESET" };

export function createInitialState(): ChatState {
  return { phase: "idle", messages: [], pendingId: null };
}

type SettledPhase = Extract<
  ChatPhase,
  "answered" | "refused" | "not_found"
>;

function phaseFor(response: ChatResponse): SettledPhase {
  if (response.refused) return "refused";
  if (response.meta?.not_found) return "not_found";
  return "answered";
}

function replace(
  messages: ChatMessage[],
  id: string,
  update: (message: ChatMessage) => ChatMessage,
): ChatMessage[] {
  return messages.map((message) =>
    message.id === id ? update(message) : message,
  );
}

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case "START":
      return {
        phase: "submitting",
        pendingId: action.assistantId,
        messages: [
          ...state.messages,
          {
            id: action.userId,
            role: "user",
            text: action.question,
          },
          {
            id: action.assistantId,
            role: "assistant",
            question: action.question,
            status: "pending",
          },
        ],
      };

    case "RESOLVE": {
      const phase = phaseFor(action.response);
      return {
        phase,
        pendingId: null,
        messages: replace(state.messages, action.id, (message) => ({
          ...message,
          status: phase,
          answer: action.response.answer,
          citations: action.response.citations,
          lastUpdated: action.response.last_updated,
          meta: action.response.meta,
          error: undefined,
          retryable: false,
        })),
      };
    }

    case "FAIL":
      return {
        phase: "error",
        pendingId: null,
        messages: replace(state.messages, action.id, (message) => ({
          ...message,
          status: "error",
          error: action.error,
          retryable: action.retryable,
          answer: undefined,
        })),
      };

    case "BLOCK":
      // Remove the submitted PII from both bubbles as soon as the API rejects
      // it. The assistant keeps a neutral explanation, never the raw value.
      return {
        phase: "blocked",
        pendingId: null,
        messages: state.messages.map((message) => {
          if (message.id === action.userId) {
            return {
              ...message,
              text: "Message hidden because it contained personal information.",
            };
          }
          if (message.id === action.id) {
            return {
              ...message,
              status: "blocked",
              question: undefined,
              answer: action.message,
              citations: [],
              error: undefined,
              retryable: false,
            };
          }
          return message;
        }),
      };

    case "RETRY":
      return {
        phase: "submitting",
        pendingId: action.id,
        messages: replace(state.messages, action.id, (message) => ({
          ...message,
          status: "pending",
          error: undefined,
          answer: undefined,
        })),
      };

    case "RESET":
      return createInitialState();

    default:
      return state;
  }
}
