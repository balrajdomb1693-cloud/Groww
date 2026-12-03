import { formatLastUpdated, stripInlineSource } from "@/lib/format";
import type { ChatMessage } from "@/lib/types";
import { CitationCard } from "./CitationCard";
import { StatusBadge } from "./StatusBadge";

function AssistantMark() {
  return (
    <span className="assistant-mark" aria-hidden="true">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none">
        <path
          d="M12 19v-7"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinecap="round"
        />
        <path
          d="M12 13.5c0-2.5 2-4.5 4.5-4.5 0 2.5-2 4.5-4.5 4.5Z"
          fill="currentColor"
          opacity="0.55"
        />
        <path
          d="M12 16c0-2-1.6-3.5-3.5-3.5 0 2 1.6 3.5 3.5 3.5Z"
          fill="currentColor"
          opacity="0.8"
        />
      </svg>
    </span>
  );
}

function Pending() {
  return (
    <div className="pending" role="status" aria-label="Searching official pages">
      <div className="pending__line">
        <span className="typing" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        <span>Searching official pages…</span>
      </div>
      <div className="skeleton skeleton--1" aria-hidden="true" />
      <div className="skeleton skeleton--2" aria-hidden="true" />
    </div>
  );
}

export function Bubble({
  message,
  onRetry,
  retryDisabled = false,
}: {
  message: ChatMessage;
  onRetry?: (message: ChatMessage) => void;
  retryDisabled?: boolean;
}) {
  if (message.role === "user") {
    return (
      <div className="row row--user">
        <div className="bubble bubble--user">{message.text}</div>
      </div>
    );
  }

  const status = message.status ?? "pending";
  const citation = message.citations?.[0];
  const answer = stripInlineSource(message.answer ?? "", citation?.url);
  const showCitation =
    status === "answered" ||
    status === "refused" ||
    status === "not_found";

  return (
    <div className="row row--assistant">
      <article
        className={`bubble bubble--assistant bubble--${status}`}
        aria-label="Assistant answer"
      >
        <div className="bubble__meta">
          <AssistantMark />
          <span className="bubble__author">Groww FAQ</span>
          <StatusBadge status={status} />
        </div>

        {status === "pending" ? (
          <Pending />
        ) : (
          <>
            {status === "error" ? (
              <>
                <p className="answer answer--error">{message.error}</p>
                {message.retryable && onRetry && (
                  <button
                    type="button"
                    className="button button--retry"
                    onClick={() => onRetry(message)}
                    disabled={retryDisabled}
                  >
                    Retry
                  </button>
                )}
              </>
            ) : (
              <>
                {answer && <p className="answer">{answer}</p>}
                {status === "answered" && message.meta?.mixed && (
                  <p className="bubble__note">
                    Answered the factual part only.
                  </p>
                )}
                {status === "blocked" && (
                  <p className="bubble__note">
                    Remove personal details and ask again.
                  </p>
                )}
                {showCitation && <CitationCard citation={citation} />}
                {message.lastUpdated && (
                  <p className="answer__updated">
                    Last updated from sources:{" "}
                    <time dateTime={message.lastUpdated}>
                      {formatLastUpdated(message.lastUpdated)}
                    </time>
                  </p>
                )}
              </>
            )}
          </>
        )}
      </article>
    </div>
  );
}
