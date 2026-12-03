/**
 * The extractive/LLM answer can end with "Source: <url>". The citation card
 * already shows that link, so remove the duplicate only when it points at the
 * cited page. Every other sentence is rendered untouched.
 */
export function stripInlineSource(
  answer: string,
  citationUrl?: string,
): string {
  if (!citationUrl) return answer.trim();

  const escaped = citationUrl.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const pattern = new RegExp(`\\s*Source:\\s*${escaped}\\s*$`, "i");
  return answer.replace(pattern, "").trim();
}

export function formatLastUpdated(value: string): string {
  const date = new Date(`${value}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return value;

  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(date);
}

export function normaliseQuestion(value: string): string {
  return value.trim().replace(/\s+/g, " ");
}
