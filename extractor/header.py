"""Page-1 header extraction: ref, date, customer, GSTIN, and the reconciliation figure."""

from __future__ import annotations

import re
from datetime import datetime

from dateutil import parser as date_parser

from .config import Config
from .models import InvoiceHeader
from .normalize import collapse_whitespace, normalize_label, parse_number

# Numbers as they appear in the raw page text, including Indian grouping.
_AMOUNT_RE = re.compile(r"\d[\d,]*\.\d{1,2}|\d[\d,]*")

# A date sitting on a 'Date:' line, either 18/02/2026 or June 15, 2024.
_DATE_VALUE_RE = re.compile(
    r"(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})"
    r"|([A-Za-z]{3,9}\s+\d{1,2}\s*,?\s*\d{4})"
    r"|(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})"
)


def extract_header(page1_text: str, source_file: str, cfg: Config) -> InvoiceHeader:
    """Read the header block from page-1 text."""
    header = InvoiceHeader(source_file=source_file)
    text = page1_text or ""
    lines = [ln for ln in text.splitlines() if ln.strip()]

    header.invoice_ref = _find_ref(text, cfg)
    if not header.invoice_ref:
        header.problems.append("No invoice reference (JI/JP .../CP/...) found on page 1.")

    raw_date, iso_date = _find_date(lines, cfg)
    header.invoice_date_raw = raw_date
    header.invoice_date = iso_date
    if not iso_date:
        header.problems.append(
            f"Could not parse an invoice date from page 1 (saw {raw_date!r})."
            if raw_date else "No invoice date found on page 1."
        )

    header.gstin = _find_gstin(text, cfg)
    header.customer = _find_customer(lines, cfg)
    header.seller_name = _find_seller(text, cfg)

    label, value, candidates = _find_basic_price(lines, cfg)
    header.basic_price_inr = value
    header.basic_price_label = label
    header.basic_price_candidates = candidates
    if value is None:
        header.problems.append(
            "No 'Basic Ex-Works' / 'As per Annexure' figure found on page 1, so the "
            "annexure line totals cannot be reconciled."
        )

    return header


def _find_ref(text: str, cfg: Config) -> str | None:
    for pattern in cfg.header_cfg.get("ref_patterns", []):
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            # Squeeze out spaces the PDF text layer may have inserted around separators.
            return re.sub(r"\s*/\s*", "/", match.group(0)).strip().upper()
    return None


def _find_date(lines: list[str], cfg: Config) -> tuple[str | None, str | None]:
    hints = [normalize_label(h) for h in cfg.header_cfg.get("date_label_hints", ["date"])]
    dayfirst = bool(cfg.header_cfg.get("dayfirst", True))

    candidate_lines = []
    for line in lines:
        norm = normalize_label(line)
        if any(norm == h or norm.startswith(h + " ") for h in hints):
            candidate_lines.append(line)
    # Fall back to any line mentioning a date hint at all.
    if not candidate_lines:
        candidate_lines = [ln for ln in lines if any(h in normalize_label(ln) for h in hints)]

    for line in candidate_lines:
        match = _DATE_VALUE_RE.search(line)
        if not match:
            continue
        raw = collapse_whitespace(match.group(0))
        iso = _to_iso(raw, cfg, dayfirst)
        if iso:
            return raw, iso
        return raw, None
    return None, None


def _to_iso(raw: str, cfg: Config, dayfirst: bool) -> str | None:
    """Parse with the configured explicit formats first, then dateutil as a backstop."""
    for fmt in cfg.header_cfg.get("date_formats", []):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    try:
        return date_parser.parse(raw, dayfirst=dayfirst).date().isoformat()
    except (ValueError, OverflowError, TypeError):
        return None


def _find_gstin(text: str, cfg: Config) -> str | None:
    pattern = cfg.header_cfg.get("gstin_pattern")
    if not pattern:
        return None
    match = re.search(pattern, text)
    return match.group(0) if match else None


def _find_customer(lines: list[str], cfg: Config) -> str | None:
    hints = [h.lower() for h in cfg.header_cfg.get("customer_hints", [])]
    for line in lines:
        low = line.lower()
        if any(h in low for h in hints):
            return collapse_whitespace(line)
    return None


def _find_seller(text: str, cfg: Config) -> str | None:
    """The seller name as printed. Used by the company guard, not for display."""
    guard = cfg.company_guard_cfg
    for name in guard.get("expected_name_tokens", []) + guard.get("known_foreign_names", []):
        if normalize_label(name) in normalize_label(text):
            return name
    return None


def _match_labelled_amount(
    lines: list[str], labels: list[str], exclude: list[str] | None = None
) -> list[tuple[str, float]]:
    """Every (label, amount) where a configured label appears on a page-1 line.

    `exclude` guards against a longer label swallowing a shorter one - the line
    'FINAL BASIC EX-WORKS ANKLESHWAR PRICE' contains 'basic ex-works ankleshwar price'
    in full, and must not be read as that shorter label.
    """
    found: list[tuple[str, float]] = []
    excl = [normalize_label(e) for e in (exclude or [])]

    for label in labels:
        norm_label = normalize_label(label)
        if not norm_label:
            continue
        for line in lines:
            norm_line = normalize_label(line)
            if norm_label not in norm_line:
                continue
            if any(e and e in norm_line for e in excl):
                continue
            value = _last_amount_on(line)
            if value is not None:
                found.append((label, value))
    return found


def _find_basic_price(
    lines: list[str], cfg: Config
) -> tuple[str | None, float | None, list[tuple[str, float]]]:
    """Find the figure the annexure line totals must reconcile against.

    This is the PRE-packing ex-works value. Packing (3%) and freight are added after it,
    so neither the post-packing 'FINAL BASIC EX-WORKS' line nor the CFR/CPT total is a
    valid target.

    Order of preference:
      1. the 'AS PER ANNEXURE' / 'Total Ex-works price' figure - the annexure sum itself
      2. a 'BASIC EX-WORKS' line, but only when the invoice has no packing line
      3. post-packing figure minus the packing charge, as a last resort
    """
    templates = cfg.templates
    annexure = _match_labelled_amount(lines, templates.get("annexure_total_labels", []))
    post_packing = _match_labelled_amount(lines, templates.get("post_packing_labels", []))
    packing = _match_labelled_amount(lines, templates.get("packing_labels", []))
    basic = _match_labelled_amount(
        lines,
        cfg.basic_price_labels,
        exclude=templates.get("post_packing_labels", []),
    )

    all_candidates = annexure + basic + post_packing + packing

    if annexure:
        return annexure[0][0], annexure[0][1], all_candidates

    if basic and not packing:
        return basic[0][0], basic[0][1], all_candidates

    if basic and packing:
        # A packing line exists, so a bare 'BASIC EX-WORKS' line is ambiguous about
        # whether packing is already inside it. Prefer the arithmetic reconstruction.
        reconstructed = basic[0][1] - packing[0][1]
        if reconstructed > 0:
            return f"{basic[0][0]} minus packing", reconstructed, all_candidates
        return basic[0][0], basic[0][1], all_candidates

    if post_packing and packing:
        reconstructed = post_packing[0][1] - packing[0][1]
        if reconstructed > 0:
            return "final basic minus packing", reconstructed, all_candidates

    if post_packing:
        return post_packing[0][0], post_packing[0][1], all_candidates

    return None, None, all_candidates


def _last_amount_on(line: str) -> float | None:
    """Rightmost number on the line - the amount column sits at the end of these rows."""
    matches = _AMOUNT_RE.findall(line)
    for raw in reversed(matches):
        value = parse_number(raw)
        if value is not None:
            return value
    return None
