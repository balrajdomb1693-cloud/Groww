import { ArrowRightIcon } from "./arrow";
import { ShieldIcon, SparkIcon } from "./icons";

export function EmptyState({
  examples,
  onPick,
  disabled,
}: {
  examples: string[];
  onPick: (question: string) => void;
  disabled: boolean;
}) {
  return (
    <section className="empty" aria-labelledby="empty-title">
      <div className="empty__mark" aria-hidden="true">
        <SparkIcon />
      </div>

      <h2 className="empty__title" id="empty-title">
        Ask me factual questions about HDFC Mutual Fund schemes
      </h2>
      <p className="empty__lede">
        Expense ratio, exit load, minimum SIP, ELSS lock-in, riskometer,
        benchmark, and statement details — answered from five official Groww
        pages.
      </p>

      <div className="chips" aria-label="Example questions">
        {examples.map((example) => (
          <button
            key={example}
            type="button"
            className="chip"
            onClick={() => onPick(example)}
            disabled={disabled}
          >
            <span>{example}</span>
            <ArrowRightIcon />
          </button>
        ))}
      </div>

      <div className="empty__notes">
        <span className="empty__note">
          <ShieldIcon aria-hidden="true" />
          Facts-only. No investment advice.
        </span>
        <span className="empty__privacy">
          Please don&apos;t share PAN, Aadhaar, account numbers, OTPs, or contact
          details.
        </span>
      </div>
    </section>
  );
}
