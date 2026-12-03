"use client";

import { useEffect } from "react";
import type { RefObject } from "react";
import type { KeyboardEvent } from "react";
import { MAX_QUESTION_CHARS } from "@/lib/chatReducer";
import { SendIcon, ShieldIcon } from "./icons";

export function Composer({
  value,
  onChange,
  onSubmit,
  disabled,
  inputRef,
}: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  disabled: boolean;
  inputRef: RefObject<HTMLTextAreaElement | null>;
}) {
  useEffect(() => {
    const element = inputRef.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 168)}px`;
  }, [value, inputRef]);

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      onSubmit();
    }
  }

  const canSend = !disabled && value.trim().length > 0;

  return (
    <div className="composer-wrap">
      <form
        className="composer"
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit();
        }}
      >
        <div className="composer__box">
          <textarea
            ref={inputRef}
            className="composer__input"
            aria-label="Your question about HDFC Mutual Fund schemes"
            aria-describedby="composer-help"
            placeholder={
              disabled ? "Searching official pages…" : "Ask a factual question…"
            }
            rows={1}
            maxLength={MAX_QUESTION_CHARS}
            value={value}
            disabled={disabled}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={handleKeyDown}
          />
          <button
            type="submit"
            className="send"
            disabled={!canSend}
            aria-label="Send question"
          >
            <SendIcon />
          </button>
        </div>

        <div className="composer__help" id="composer-help">
          <span className="composer__disclaimer">
            <ShieldIcon aria-hidden="true" />
            Facts-only. No investment advice.
          </span>
          <span className="composer__right">
            {value.length > 400 && (
              <span className="composer__count">
                {value.length}/{MAX_QUESTION_CHARS}
              </span>
            )}
            <span className="composer__hint">
              Enter to send · Shift+Enter for a new line
            </span>
          </span>
        </div>
      </form>
    </div>
  );
}
