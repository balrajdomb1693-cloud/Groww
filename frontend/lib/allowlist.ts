/**
 * Client-side copy of the five approved Groww pages.
 *
 * The backend already enforces this list. The UI checks again before turning
 * any citation into a clickable link, so a malformed or compromised response
 * cannot send a reader somewhere else.
 */
export const ALLOWED_CITATIONS = [
  "https://groww.in/mutual-funds/amc/hdfc-mutual-funds",
  "https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth",
  "https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth",
  "https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth",
  "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
] as const;

const ALLOWED_SET = new Set<string>(ALLOWED_CITATIONS);

export function isAllowedCitation(url: string | undefined): url is string {
  if (!url) return false;
  const normalised = url.trim().replace(/\/+$/, "");
  return ALLOWED_SET.has(normalised);
}

export function displayUrl(url: string): string {
  return url.replace(/^https?:\/\//, "").replace(/\/$/, "");
}
