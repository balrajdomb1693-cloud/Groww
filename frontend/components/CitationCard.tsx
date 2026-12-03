import { isAllowedCitation, displayUrl } from "@/lib/allowlist";
import { ExternalIcon, LinkIcon, ShieldIcon } from "./icons";
import type { Citation } from "@/lib/types";

export function CitationCard({ citation }: { citation?: Citation }) {
  if (!citation) return null;

  // Never render a link until it passes the client-side allowlist.
  if (!isAllowedCitation(citation.url)) {
    return (
      <div className="citation citation--unverified">
        <span className="citation__icon">
          <ShieldIcon />
        </span>
        <span className="citation__body">
          <span className="citation__title">Source not verified</span>
          <span className="citation__url">
            A link was supplied, but it is not on the approved page list.
          </span>
        </span>
      </div>
    );
  }

  return (
    <a
      className="citation"
      href={citation.url}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={`${citation.title} on Groww (opens in a new tab)`}
    >
      <span className="citation__icon" aria-hidden="true">
        <LinkIcon />
      </span>
      <span className="citation__body">
        <span className="citation__eyebrow">Official source</span>
        <span className="citation__title">{citation.title}</span>
        <span className="citation__url">{displayUrl(citation.url)}</span>
      </span>
      <span className="citation__ext" aria-hidden="true">
        <ExternalIcon />
      </span>
    </a>
  );
}
