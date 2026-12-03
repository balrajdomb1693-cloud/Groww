"use client";

import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { ApiError, getExamples, postChat } from "@/lib/api";
import {
  chatReducer,
  createInitialState,
  MAX_QUESTION_CHARS,
} from "@/lib/chatReducer";
import { normaliseQuestion } from "@/lib/format";
import { newId } from "@/lib/id";
import { detectPii, piiRefusal } from "@/lib/pii";
import type { ChatMessage } from "@/lib/types";
import { Composer } from "./Composer";
import { EmptyState } from "./EmptyState";
import { Header } from "./Header";
import { MessageList } from "./MessageList";

const FALLBACK_EXAMPLES = [
  "Expense ratio of HDFC Flexi Cap?",
  "ELSS lock-in?",
  "Minimum SIP for HDFC Mid Cap?",
];

function userFacingError(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.status) {
      case 400:
        return `That question couldn't be sent. Keep it under ${MAX_QUESTION_CHARS} characters and try again.`;
      case 422:
        return error.detail;
      case 429:
        return "You're asking a little too quickly. Please wait a moment and try again.";
      case 503:
        return "The answer service is taking a break. Please try again in a few seconds.";
      default:
        return error.status >= 500
          ? "Something went wrong on our side. Please try again."
          : error.detail;
    }
  }
  return "I couldn't reach the answer service. Check that the backend is running, then try again.";
}

function isRetryable(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  return error.status === 0 || error.status === 429 || error.status >= 500;
}

export function ChatPage() {
  const [state, dispatch] = useReducer(chatReducer, undefined, createInitialState);
  const [draft, setDraft] = useState("");
  const [examples, setExamples] = useState<string[]>(FALLBACK_EXAMPLES);
  const abortRef = useRef<AbortController | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const previousPhase = useRef(state.phase);

  const isSubmitting = state.phase === "submitting";
  const isEmpty = state.messages.length === 0;

  useEffect(() => {
    const controller = new AbortController();
    getExamples(controller.signal)
      .then((payload) => {
        if (Array.isArray(payload.examples) && payload.examples.length > 0) {
          setExamples(payload.examples.slice(0, 3));
        }
      })
      .catch(() => {
        // The built-in examples keep the empty state useful if this fails.
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  // Return focus to the composer when an answer settles, so keyboard users can
  // keep going without tabbing back into the form.
  useEffect(() => {
    if (previousPhase.current === "submitting" && state.phase !== "submitting") {
      inputRef.current?.focus();
    }
    previousPhase.current = state.phase;
  }, [state.phase]);

  const run = useCallback(
    async (question: string, assistantId: string, userId: string) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      try {
        const response = await postChat(question, controller.signal);
        dispatch({ type: "RESOLVE", id: assistantId, response });
      } catch (error) {
        if (controller.signal.aborted) return;

        if (error instanceof ApiError && error.status === 422) {
          dispatch({
            type: "BLOCK",
            id: assistantId,
            userId,
            message: error.detail,
          });
          return;
        }

        dispatch({
          type: "FAIL",
          id: assistantId,
          error: userFacingError(error),
          retryable: isRetryable(error),
        });
      } finally {
        if (abortRef.current === controller) abortRef.current = null;
      }
    },
    [],
  );

  const submit = useCallback(
    (raw: string) => {
      const question = normaliseQuestion(raw);
      if (
        !question ||
        question.length > MAX_QUESTION_CHARS ||
        isSubmitting
      ) {
        return;
      }

      const userId = newId("user");
      const assistantId = newId("assistant");

      // Keep obvious PII in the browser: show the same neutral refusal the API
      // would return, redact the user bubble, and never make the request.
      const pii = detectPii(question);
      if (pii.length > 0) {
        dispatch({ type: "START", question, userId, assistantId });
        dispatch({
          type: "BLOCK",
          id: assistantId,
          userId,
          message: piiRefusal(pii),
        });
        setDraft("");
        return;
      }

      dispatch({ type: "START", question, userId, assistantId });
      setDraft("");
      void run(question, assistantId, userId);
    },
    [isSubmitting, run],
  );

  const retry = useCallback(
    (message: ChatMessage) => {
      if (!message.question || isSubmitting) return;
      dispatch({ type: "RETRY", id: message.id });
      void run(message.question, message.id, "");
    },
    [isSubmitting, run],
  );

  const reset = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    dispatch({ type: "RESET" });
    setDraft("");
    window.requestAnimationFrame(() => inputRef.current?.focus());
  }, []);

  return (
    <div className="app">
      <a className="skip-link" href="#main">
        Skip to conversation
      </a>

      <Header
        onReset={reset}
        canReset={state.messages.length > 0 || draft.length > 0}
      />

      <main className="main" id="main">
        <div className="main__inner">
          <div
            className="transcript-region"
            aria-live="polite"
            aria-relevant="additions text"
            aria-busy={isSubmitting}
          >
            {isEmpty ? (
              <EmptyState
                examples={examples}
                onPick={submit}
                disabled={isSubmitting}
              />
            ) : (
              <MessageList
                messages={state.messages}
                retryDisabled={isSubmitting}
                onRetry={retry}
              />
            )}
          </div>
        </div>
      </main>

      <Composer
        value={draft}
        onChange={setDraft}
        onSubmit={() => submit(draft)}
        disabled={isSubmitting}
        inputRef={inputRef}
      />
    </div>
  );
}
