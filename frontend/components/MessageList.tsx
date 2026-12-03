"use client";

import { useEffect, useRef } from "react";
import type { ChatMessage } from "@/lib/types";
import { Bubble } from "./Bubble";

export function MessageList({
  messages,
  retryDisabled,
  onRetry,
}: {
  messages: ChatMessage[];
  retryDisabled: boolean;
  onRetry: (message: ChatMessage) => void;
}) {
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    endRef.current?.scrollIntoView({
      behavior: reduced ? "auto" : "smooth",
      block: "end",
    });
  }, [messages]);

  return (
    <section className="transcript" aria-label="Conversation">
      <div className="message-list">
        {messages.map((message) => (
          <Bubble
            key={message.id}
            message={message}
            onRetry={onRetry}
            retryDisabled={retryDisabled}
          />
        ))}
        <div ref={endRef} aria-hidden="true" />
      </div>
    </section>
  );
}
