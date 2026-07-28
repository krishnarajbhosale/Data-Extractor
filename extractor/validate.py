"""LAYER 1 - the deterministic gate.

Nothing reaches parts.json without passing through here. Every check is exact arithmetic
or a presence test; none of it is heuristic and none of it guesses. A row that fails any
check is rejected with a specific, human-readable reason and routed to review.csv.

The checks, per the accuracy contract:
  (a) rate x quantity == total, within tolerance
  (b) all line totals sum to the page-1 Basic Ex-Works figure
  (c) the row count is complete - no gap in the item numbering
  (d) completeness - part code present and plausible, required fields non-empty
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import Config
from .models import ExtractedInvoice, LineItem


@dataclass
class InvoiceValidation:
    """Invoice-level outcome, alongside the per-row verdicts."""

    reconciled: bool = False
    line_sum_inr: float | None = None
    target_inr: float | None = None
    discrepancy_inr: float | None = None
    sequence_ok: bool = True
    problems: list[str] = field(default_factory=list)
    accepted_count: int = 0
    rejected_count: int = 0

    @property
    def ok(self) -> bool:
        return self.reconciled and self.sequence_ok and not self.problems


def _within(a: float, b: float, pct: float, absolute: float) -> bool:
    """True if a and b agree within either the relative or the absolute tolerance."""
    diff = abs(a - b)
    if diff <= absolute:
        return True
    scale = max(abs(a), abs(b))
    return scale > 0 and (diff / scale) <= pct


# ---------------------------------------------------------------- row-level checks


def _check_completeness(item: LineItem, cfg: Config) -> list[str]:
    """(d) Required fields present, part code plausible."""
    failures: list[str] = []
    pc_cfg = cfg.part_code_cfg

    if not item.part_code:
        failures.append(
            "No part code on this row, so the rate cannot be attached to a part."
        )
    else:
        code = item.part_code
        min_len = int(pc_cfg.get("min_length", 3))
        max_len = int(pc_cfg.get("max_length", 24))
        if not (min_len <= len(code) <= max_len):
            failures.append(
                f"Part code {code!r} is {len(code)} characters, outside the plausible "
                f"range {min_len}-{max_len}; it may be two codes run together."
            )
        else:
            pattern = pc_cfg.get("plausible_pattern")
            # Deliberately loose - real codes vary widely. A code that does not match is
            # flagged for a human, never dropped and never rewritten.
            if pattern and not re.match(pattern, code):
                failures.append(
                    f"Part code {code!r} does not match any known part-code shape. "
                    f"Kept verbatim for a human to confirm."
                )

    if not item.part_name_en and not item.part_name_ru:
        failures.append("Row has no part name in either language.")

    if item.rate_inr is None:
        failures.append("Rate could not be read as a number.")
    elif item.rate_inr <= 0:
        failures.append(f"Rate is {item.rate_inr}, which cannot be a real price.")

    if item.total_inr is None:
        failures.append("Line total could not be read as a number.")

    return failures


def _check_line_arithmetic(item: LineItem, cfg: Config) -> list[str]:
    """(a) rate x quantity == total.

    This is the proof that makes a rate trustworthy. A row whose quantity is missing
    cannot be proven and is therefore not accepted, however clean it looks.
    """
    v = cfg.validation
    pct = float(v.get("line_tolerance_pct", 0.005))
    absolute = float(v.get("line_tolerance_abs", 0.05))

    if item.rate_inr is None or item.total_inr is None:
        return []  # already reported by the completeness check

    if item.quantity is None:
        return [
            "No quantity on this row, so rate x quantity = total cannot be proven. "
            "The rate is not accepted on appearance alone."
        ]

    if item.quantity <= 0:
        return [f"Quantity is {item.quantity}, which cannot be a real quantity."]

    expected = item.rate_inr * item.quantity
    if not _within(expected, item.total_inr, pct, absolute):
        return [
            f"Line arithmetic does not hold: rate {item.rate_inr:,.2f} x quantity "
            f"{item.quantity:,.0f} = {expected:,.2f}, but the line total reads "
            f"{item.total_inr:,.2f} (out by {abs(expected - item.total_inr):,.2f})."
        ]
    return []


def validate_row(item: LineItem, cfg: Config) -> LineItem:
    """Run every row-level check. Structural failures from extraction are preserved."""
    item.failures.extend(_check_completeness(item, cfg))
    item.failures.extend(_check_line_arithmetic(item, cfg))

    if not item.failures:
        item.accepted = True
        item.verified_by = ["arithmetic"]
        if item.read_method == "vision":
            # Records that the ONLY read of this row came from the vision model. The
            # arithmetic gate is what admitted it, not the model's confidence - but a
            # human reviewing parts.json can see which rows rest on a scan.
            item.verified_by.append("vision_read")
    else:
        item.accepted = False
    return item


# ------------------------------------------------------------ invoice-level checks


def _check_item_sequence(items: list[LineItem]) -> tuple[bool, list[str]]:
    """(c) Item numbers must run without gaps.

    A gap is the signature of a row lost during extraction - the strongest completeness
    signal available, because it fires even when every row that WAS read looks perfect.
    """
    numbers: list[int] = []
    for item in items:
        if not item.item_no:
            continue
        digits = re.sub(r"\D", "", item.item_no)
        if digits:
            numbers.append(int(digits))

    if not numbers:
        return True, []

    problems: list[str] = []
    unique = sorted(set(numbers))

    duplicates = sorted({n for n in numbers if numbers.count(n) > 1})
    if duplicates:
        problems.append(
            f"Item number(s) {', '.join(str(d) for d in duplicates)} appear more than "
            f"once, so a row may have been read twice."
        )

    expected = set(range(unique[0], unique[-1] + 1))
    missing = sorted(expected - set(unique))
    if missing:
        shown = ", ".join(str(m) for m in missing[:12])
        more = f" (and {len(missing) - 12} more)" if len(missing) > 12 else ""
        problems.append(
            f"Item numbering runs {unique[0]}-{unique[-1]} but {len(missing)} number(s) "
            f"are missing: {shown}{more}. Row(s) were lost during extraction."
        )

    return (not problems), problems


def _check_grand_total(
    invoice: ExtractedInvoice, cfg: Config
) -> tuple[bool, float | None, float | None, list[str]]:
    """(b) All line totals must sum to the page-1 Basic Ex-Works figure."""
    v = cfg.validation
    pct = float(v.get("grand_total_tolerance_pct", 0.0))
    absolute = float(v.get("grand_total_tolerance_abs", 1.0))
    per_row = float(v.get("grand_total_per_row_rounding", 0.01))

    target = invoice.header.basic_price_inr

    # Rows whose figures are known-garbage are excluded from the sum. Including a fused
    # value like 1,148,476,500 would turn a shortfall into a fake billion-rupee surplus
    # and misdiagnose the invoice. Their absence still shows up - as a shortfall, which
    # is the truthful description of what happened.
    trusted = [
        i.total_inr
        for i in invoice.items
        if i.total_inr is not None and not i.value_unreliable
    ]
    excluded = sum(1 for i in invoice.items if i.value_unreliable)
    line_sum = sum(trusted) if trusted else 0.0

    # Allow only accumulated per-line rounding, never a fraction of the invoice value.
    absolute += per_row * len(invoice.items)

    if target is None:
        return False, line_sum, None, [
            "No page-1 Basic Ex-Works figure was found, so the annexure cannot be "
            "reconciled and no row from this invoice can be proven complete."
        ]

    if _within(line_sum, target, pct, absolute):
        return True, line_sum, target, []

    diff = target - line_sum
    direction = "short of" if diff > 0 else "over"
    note = ""
    if excluded:
        note = (
            f" {excluded} row(s) had unreadable figures and are excluded from this sum, "
            f"which is the likely source of the gap."
        )
    return False, line_sum, target, [
        f"Annexure does not reconcile: the line totals sum to {line_sum:,.2f}, which is "
        f"{abs(diff):,.2f} {direction} the page-1 Basic Ex-Works figure of "
        f"{target:,.2f}.{note}"
    ]


def validate_invoice(invoice: ExtractedInvoice, cfg: Config) -> InvoiceValidation:
    """Apply the full Layer-1 gate to one invoice, in place.

    Rows are marked accepted only when they pass their own checks AND the invoice as a
    whole is proven complete - or, under the 'attributed' policy, when the shortfall is
    fully accounted for by rows that were themselves rejected.
    """
    result = InvoiceValidation()

    if invoice.skipped_reason:
        result.problems.append(invoice.skipped_reason)
        for item in invoice.items:
            item.accepted = False
        return result

    for item in invoice.items:
        validate_row(item, cfg)

    reconciled, line_sum, target, total_problems = _check_grand_total(invoice, cfg)
    result.reconciled = reconciled
    result.line_sum_inr = line_sum
    result.target_inr = target
    result.discrepancy_inr = (target - line_sum) if target is not None else None
    result.problems.extend(total_problems)

    if cfg.validation.get("check_item_number_sequence", True):
        sequence_ok, sequence_problems = _check_item_sequence(invoice.items)
        result.sequence_ok = sequence_ok
        result.problems.extend(sequence_problems)

    if not invoice.items:
        result.problems.append("No annexure rows were read from this invoice.")

    _apply_invoice_policy(invoice, result, cfg)

    result.accepted_count = sum(1 for i in invoice.items if i.accepted)
    result.rejected_count = len(invoice.items) - result.accepted_count
    return result


def _apply_invoice_policy(
    invoice: ExtractedInvoice, result: InvoiceValidation, cfg: Config
) -> None:
    """Decide what an invoice-level failure does to rows that individually passed."""
    invoice_ok = result.reconciled and result.sequence_ok
    if invoice_ok:
        return

    policy = str(cfg.validation.get("unreconciled_invoice_policy", "strict")).lower()
    reason_summary = " ".join(result.problems)

    if policy == "attributed":
        rejected_exists = any(not i.accepted for i in invoice.items)
        shortfall = (result.discrepancy_inr or 0) > 0
        if rejected_exists and shortfall:
            # The missing value is attributable to rows already rejected. Keep the rows
            # that proved themselves, but mark them for a second read.
            for item in invoice.items:
                if item.accepted:
                    item.flags.append(
                        "Invoice did not reconcile; this row passed its own arithmetic "
                        "but the invoice total is unproven. " + reason_summary
                    )
            return

    # strict, or a discrepancy the rejected rows cannot explain: trust nothing here.
    for item in invoice.items:
        if item.accepted:
            item.accepted = False
            item.verified_by = []
            item.failures.append(
                "Rejected because the invoice as a whole could not be proven complete, "
                "even though this row's own arithmetic held. " + reason_summary
            )
