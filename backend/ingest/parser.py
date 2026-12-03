"""Stage 2a — Parsing.

Turns cached HTML into a structured ``ParsedDoc``.

Two extraction paths, chosen by page type:

* **Scheme pages** — Groww embeds an authoritative ``mfServerSideData`` JSON
  object in the page (expense ratio, exit load, lock-in, benchmark, AUM,
  riskometer, fund managers, minimum investment). We read that object rather
  than fragile CSS selectors, so the facts stay exact.
* **AMC overview** — parsed from the visible DOM: the hero section (AUM,
  scheme count, AMC description), the "Key information" table, and the
  "How to invest" block.

Deliberately excluded: returns/performance tables, peer comparisons, holdings,
navigation, sidebars, and every non-allowlisted scheme. PRD §13 forbids
performance claims, and the corpus must stay scoped to the five pages.
"""

from __future__ import annotations

import json
import re
from typing import Any

from bs4 import BeautifulSoup
from config import AMC_SLUG, PAGE_TITLES, slug_for
from ingest.schema import ParsedDoc, RawPage, Section


class ParseError(RuntimeError):
    """Raised when a page cannot be turned into a usable document."""


# --------------------------------------------------------------------------- #
# Text helpers
# --------------------------------------------------------------------------- #
def _clean(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _remove_riskometer_suffix(value: str) -> str:
    return re.sub(r"\s*riskometer\s*$", "", _clean(value), flags=re.IGNORECASE)


def _indian_number(value: Any) -> str:
    """Format 110441.27 as '1,10,441.27' (Indian digit grouping)."""
    if value is None:
        return ""
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    negative = text.startswith("-")
    text = text.lstrip("-")
    whole, _, frac = text.partition(".")
    if len(whole) > 3:
        last3, rest = whole[-3:], whole[:-3]
        groups: list[str] = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        whole = ",".join(groups) + "," + last3
    result = whole + (f".{frac}" if frac else "")
    return f"-{result}" if negative else result


def _rupees(value: Any) -> str:
    return f"₹{_indian_number(value)}"


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


# --------------------------------------------------------------------------- #
# Scheme pages — embedded JSON
# --------------------------------------------------------------------------- #
def _extract_mf_data(soup: BeautifulSoup) -> dict[str, Any]:
    for script in soup.find_all("script"):
        text = script.string if script.string is not None else script.get_text()
        if not text or '"mfServerSideData"' not in text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            continue
        data = (
            payload.get("props", {})
            .get("pageProps", {})
            .get("mfServerSideData")
        )
        if isinstance(data, dict):
            return data
    raise ParseError("mfServerSideData JSON not found in page")


def _lock_in_text(name: str, lock_in: Any) -> str:
    if not isinstance(lock_in, dict):
        return ""
    parts: list[str] = []
    for unit in ("years", "months", "days"):
        value = lock_in.get(unit)
        if value:
            parts.append(f"{int(value)} {unit if value != 1 else unit[:-1]}")
    if not parts:
        return f"{name} has no lock-in period."
    return f"The lock-in period for {name} is {' '.join(parts)}."


def _fund_manager_text(data: dict[str, Any], name: str) -> str:
    details = data.get("fund_manager_details") or []
    people: list[str] = []
    for person in details:
        if not isinstance(person, dict):
            continue
        person_name = _clean(person.get("person_name"))
        if not person_name:
            continue
        date_from = _clean(person.get("date_from"))
        match = re.match(r"(\d{4})-(\d{2})", date_from)
        if match:
            year, month = match.groups()
            months = (
                "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
            )
            person_name = f"{person_name} (since {months[int(month) - 1]} {year})"
        people.append(person_name)
    people = _dedupe(people)
    if not people:
        fallback = _clean(data.get("fund_manager"))
        people = [fallback] if fallback else []
    if not people:
        return ""
    return f"{name} is managed by {', '.join(people)}."


def _scheme_sections(data: dict[str, Any]) -> list[Section]:
    name = _clean(data.get("scheme_name")) or "This scheme"
    sections: list[Section] = []

    def add(heading: str, section: str, text: str, is_table: bool = False) -> None:
        text = _clean(text)
        if text:
            sections.append(
                Section(heading=heading, text=text, section=section, is_table=is_table)  # type: ignore[arg-type]
            )

    plan = _clean(data.get("plan_type"))
    scheme_type = _clean(data.get("scheme_type"))
    category = _clean(data.get("category"))
    sub_category = _clean(data.get("sub_category"))
    launch = _clean(data.get("launch_date"))
    fund_house = _clean(data.get("fund_house"))
    description = _clean(data.get("description"))

    overview_bits = [f"{name} is a {plan} plan, {scheme_type} option"]
    if category or sub_category:
        overview_bits.append(
            f"in the {category}{' / ' + sub_category if sub_category else ''} category"
        )
    if fund_house:
        overview_bits.append(f"from {fund_house}")
    if launch:
        overview_bits.append(f"launched on {launch}")
    overview = ", ".join(overview_bits) + "."
    if description:
        overview += f" {description}"
    add("Overview", "overview", overview)

    expense = data.get("expense_ratio")
    base_expense = data.get("base_expense_ratio")
    if expense is not None:
        text = f"The expense ratio of {name} is {_clean(expense)}%."
        if base_expense is not None:
            text += f" Its base expense ratio is {_clean(base_expense)}%."
        add("Expense Ratio", "expense_ratio", text)

    exit_load = _clean(data.get("exit_load"))
    if exit_load:
        add("Exit Load", "exit_load", f"Exit load for {name}: {exit_load.rstrip('.')}.")

    min_lump = data.get("min_investment_amount")
    min_sip = data.get("min_sip_investment")
    min_additional = data.get("mini_additional_investment")
    if min_lump is not None or min_sip is not None:
        bits: list[str] = []
        if min_lump is not None:
            bits.append(f"The minimum lump-sum investment is {_rupees(min_lump)}")
        if min_sip is not None:
            bits.append(f"the minimum SIP amount is {_rupees(min_sip)}")
        if min_additional is not None:
            bits.append(f"the minimum additional investment is {_rupees(min_additional)}")
        add("Minimum Investment", "minimum_investment", ", ".join(bits) + ".")

    lock_in = _lock_in_text(name, data.get("lock_in"))
    if lock_in:
        add("Lock-in", "lock_in", lock_in)

    benchmark_name = _clean(data.get("benchmark_name"))
    benchmark = _clean(data.get("benchmark"))
    if benchmark_name or benchmark:
        if benchmark_name and benchmark and benchmark_name != benchmark:
            text = f"The benchmark index for {name} is {benchmark_name} ({benchmark})."
        else:
            text = f"The benchmark index for {name} is {benchmark_name or benchmark}."
        add("Benchmark", "benchmark", text)

    aum = data.get("aum")
    if aum is not None:
        add("Fund Size (AUM)", "aum", f"The fund size (AUM) of {name} is {_rupees(aum)} crore.")

    risk = _remove_riskometer_suffix(_clean(data.get("nfo_risk")))
    if risk:
        add("Riskometer", "riskometer", f"The riskometer level for {name} is {risk}.")

    managers = _fund_manager_text(data, name)
    if managers:
        add("Fund Manager", "fund_manager", managers)

    return sections


def _parse_scheme(raw: RawPage, soup: BeautifulSoup, slug: str) -> ParsedDoc:
    data = _extract_mf_data(soup)
    name = _clean(data.get("scheme_name")) or PAGE_TITLES.get(slug, "")
    return ParsedDoc(
        url=raw.url,
        page_title=name,
        scheme_name=slug,
        source_type="scheme_page",
        sections=_scheme_sections(data),
    )


# --------------------------------------------------------------------------- #
# AMC overview — visible DOM
# --------------------------------------------------------------------------- #
_AMC_STAT_LABELS = {"AUM", "No of Schemes", "AMC Age"}


def _amc_overview_text(hero) -> str:
    lines = [
        _clean(line) for line in hero.get_text("\n", strip=True).splitlines()
    ]
    lines = [line for line in lines if line]
    if not lines:
        return ""
    name, body = lines[0], lines[1:]
    stats: list[str] = []
    index = 0
    while index + 1 < len(body) and body[index] in _AMC_STAT_LABELS:
        stats.append(f"{body[index]}: {body[index + 1]}")
        index += 2
    paragraphs = " ".join(body[index:])
    lead = name + "."
    if stats:
        lead += " " + "; ".join(stats) + "."
    return f"{lead} {paragraphs}".strip()


def _parse_amc(raw: RawPage, soup: BeautifulSoup) -> ParsedDoc:
    sections: list[Section] = []
    title = PAGE_TITLES.get(AMC_SLUG, "HDFC Mutual Fund")

    heading = soup.find("h1", class_=re.compile("amcMainPage_heading"))
    if heading is None:
        heading = soup.find("h1", string=re.compile(r"HDFC Mutual Fund", re.I))
    hero = heading.find_parent("section") if heading else None
    if hero is not None:
        text = _amc_overview_text(hero)
        if text:
            sections.append(
                Section(heading="AMC Snapshot", text=text, section="overview")
            )

    key_table = soup.find("table", class_=re.compile("seoKeyInformation"))
    if key_table is not None:
        rows: list[str] = []
        for tr in key_table.find_all("tr"):
            cells = [
                _clean(cell.get_text(" ", strip=True))
                for cell in tr.find_all(["td", "th"])
            ]
            if len(cells) >= 2 and cells[0]:
                rows.append(f"{cells[0]}: {' | '.join(cells[1:])}")
        if rows:
            sections.append(
                Section(
                    heading="Key Information",
                    text="\n".join(rows),
                    section="amc_details",
                    is_table=True,
                )
            )

    how_to = None
    for candidate in soup.find_all("h3"):
        if "How to Invest in HDFC MF on Groww" in _clean(candidate.get_text()):
            how_to = candidate
            break
    if how_to is not None and how_to.parent is not None:
        lines = [
            _clean(line)
            for line in how_to.parent.get_text("\n", strip=True).splitlines()
        ]
        text = "\n".join(line for line in lines if line)
        if text:
            sections.append(
                Section(
                    heading="How to Invest",
                    text=text,
                    section="how_to_invest",
                )
            )

    if not sections:
        raise ParseError("No usable AMC content found")

    return ParsedDoc(
        url=raw.url,
        page_title=title,
        scheme_name=None,
        source_type="amc_overview",
        sections=sections,
    )


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def parse(raw: RawPage) -> ParsedDoc:
    """Parse one raw page into a structured document."""
    if not raw.ok:
        raise ParseError(f"Cannot parse non-200/empty page: {raw.url}")
    soup = BeautifulSoup(raw.html, "lxml")
    slug = raw.slug or slug_for(raw.url)
    if slug == AMC_SLUG:
        return _parse_amc(raw, soup)
    if not slug:
        raise ParseError(f"URL is not in the allowlist: {raw.url}")
    return _parse_scheme(raw, soup, slug)


def parse_all(pages: list[RawPage]) -> list[ParsedDoc]:
    docs: list[ParsedDoc] = []
    for page in pages:
        try:
            docs.append(parse(page))
        except ParseError as exc:
            print(f"[parse-fail] {page.slug or page.url}: {exc}")
    return docs
