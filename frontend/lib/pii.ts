/**
 * Conservative client-side mirror of `backend/rag/guards.py::detect_pii`.
 *
 * Checking before the request means an obvious PAN, Aadhaar number, OTP,
 * email, phone, or account number never leaves the browser. The API keeps its
 * own check as the authoritative guard, including anything this misses.
 */
interface PiiRule {
  category: string;
  label: string;
  pattern: RegExp;
}

const RULES: PiiRule[] = [
  {
    category: "pan",
    label: "PAN",
    pattern: /(?<![A-Z0-9])[A-Z]{5}[0-9]{4}[A-Z](?![A-Z0-9])/i,
  },
  {
    category: "aadhaar",
    label: "Aadhaar",
    pattern: /(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)/,
  },
  {
    category: "otp",
    label: "OTP",
    pattern:
      /\b(?:otp|one[\s-]?time(?:\s*(?:password|code|pin))?)\b\D{0,10}\d{4,6}\b/i,
  },
  {
    category: "email",
    label: "email address",
    pattern: /\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b/i,
  },
  {
    category: "phone",
    label: "phone number",
    pattern:
      /(?<!\d)(?:\+91[\s-]?)?[6-9]\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\d)|(?<!\d)(?:\+91[\s-]?)?[6-9]\d{4}[\s-]\d{5}(?!\d)/,
  },
  {
    category: "account",
    label: "account number",
    pattern: /\b(?:account|a\/c|acct|bank account)\b\D{0,20}\d{9,18}\b/i,
  },
];

export function detectPii(text: string): string[] {
  if (!text) return [];
  return RULES.filter((rule) => rule.pattern.test(text)).map(
    (rule) => rule.label,
  );
}

function joinLabels(labels: string[]): string {
  if (labels.length === 1) return labels[0];
  if (labels.length === 2) return `${labels[0]} and ${labels[1]}`;
  return `${labels.slice(0, -1).join(", ")}, and ${labels.at(-1)}`;
}

export function piiRefusal(labels: string[]): string {
  const unique = [...new Set(labels)].sort((a, b) => a.localeCompare(b));
  if (unique.length === 0) {
    return "I can't process messages containing personal information. Please remove it and ask your fund question again.";
  }
  return `I can't process messages containing personal information (${joinLabels(
    unique,
  )}). Please remove it and ask your fund question again — I only need the scheme fact you're looking for.`;
}
