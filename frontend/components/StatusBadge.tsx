import type { AnswerStatus } from "@/lib/types";

const LABELS: Record<AnswerStatus, string> = {
  pending: "Searching",
  answered: "Verified source",
  refused: "Facts only",
  not_found: "Not in indexed pages",
  blocked: "Personal info hidden",
  error: "Couldn't answer",
};

export function StatusBadge({ status }: { status: AnswerStatus }) {
  return (
    <span className={`status status--${status}`}>
      <span className="status__dot" aria-hidden="true" />
      {LABELS[status]}
    </span>
  );
}
