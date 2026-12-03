"use client";

import { BrandMark, PlusIcon } from "./icons";

export function Header({
  onReset,
  canReset,
}: {
  onReset: () => void;
  canReset: boolean;
}) {
  return (
    <header className="header">
      <div className="header__inner">
        <div className="brand">
          <BrandMark className="brand__mark" />
          <div className="brand__text">
            <h1 className="brand__title">Mutual Fund FAQ</h1>
            <p className="brand__sub">HDFC schemes · official Groww pages</p>
          </div>
          <span className="pill pill--facts">Facts-only</span>
        </div>

        <div className="header__spacer" />

        <button
          type="button"
          className="button button--quiet"
          onClick={onReset}
          disabled={!canReset}
          aria-label="Start a new chat"
        >
          <PlusIcon aria-hidden="true" />
          <span>New chat</span>
        </button>
      </div>
    </header>
  );
}
