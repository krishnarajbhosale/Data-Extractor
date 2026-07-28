"""Writers for the two human-facing outputs: review.csv and run_report.txt."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import ExtractedInvoice, LineItem

REVIEW_COLUMNS = [
    "source_file",
    "invoice_ref",
    "item_no",
    "part_code",
    "reason",
    "layer1_read",
    "layer2_read",
]


@dataclass
class ReviewRow:
    source_file: str
    invoice_ref: str = ""
    item_no: str = ""
    part_code: str = ""
    reason: str = ""
    layer1_read: str = ""
    layer2_read: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "source_file": self.source_file,
            "invoice_ref": self.invoice_ref or "",
            "item_no": self.item_no or "",
            "part_code": self.part_code or "",
            "reason": self.reason,
            "layer1_read": self.layer1_read,
            "layer2_read": self.layer2_read,
        }


@dataclass
class RunStats:
    files_seen: int = 0
    files_processed: int = 0
    files_skipped_already_done: int = 0
    files_skipped_not_jaiko: int = 0
    files_failed: int = 0
    invoices_reconciled: int = 0
    rows_read: int = 0
    rows_accepted: int = 0
    rows_to_review: int = 0
    layer2_rows_checked: int = 0
    layer2_agreements: int = 0
    layer2_disagreements: int = 0
    layer2_available: bool = False
    layer2_note: str = ""
    scanned_files: int = 0
    scanned_pages_read: int = 0
    scanned_rows_accepted: int = 0
    scanned_seconds: float = 0.0
    parts_written: int = 0
    catalogue_conflicts: int = 0
    errors: list[str] = field(default_factory=list)


def _read_blob(item: LineItem) -> str:
    return json.dumps(item.read_dict(), ensure_ascii=False, sort_keys=True)


def review_rows_for_invoice(
    invoice: ExtractedInvoice, invoice_problems: list[str]
) -> list[ReviewRow]:
    """Every row a human must look at, plus any invoice-level entry."""
    rows: list[ReviewRow] = []
    header = invoice.header

    if invoice.skipped_reason:
        rows.append(
            ReviewRow(
                source_file=header.source_file,
                invoice_ref=header.invoice_ref or "",
                reason=invoice.skipped_reason,
            )
        )
        return rows

    # An invoice that produced no rows at all needs a file-level entry, or it would
    # vanish from the report entirely.
    if not invoice.items:
        reason = "; ".join(invoice_problems) or "No annexure rows were read."
        rows.append(
            ReviewRow(
                source_file=header.source_file,
                invoice_ref=header.invoice_ref or "",
                reason=reason,
            )
        )
        return rows

    for item in invoice.items:
        if item.accepted:
            continue
        rows.append(
            ReviewRow(
                source_file=item.source_file,
                invoice_ref=item.invoice_ref or "",
                item_no=item.item_no or "",
                part_code=item.part_code or item.part_code_raw or "",
                reason=" ".join(item.failures) or "Row was not accepted.",
                layer1_read=_read_blob(item),
                layer2_read=getattr(item, "layer2_read_blob", "") or "",
            )
        )
    return rows


def write_review_csv(path: str | Path, rows: list[ReviewRow]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so Excel opens the Cyrillic part names correctly on Windows.
    with p.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row.as_dict())


def write_run_report(path: str | Path, stats: RunStats, extra: dict[str, Any] | None = None) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)

    pct = (100.0 * stats.rows_accepted / stats.rows_read) if stats.rows_read else 0.0
    lines = [
        "JAIKO invoice extractor - run report",
        "=" * 44,
        "",
        "FILES",
        f"  seen                     {stats.files_seen}",
        f"  processed                {stats.files_processed}",
        f"  skipped (already done)   {stats.files_skipped_already_done}",
        f"  skipped (not JAIKO)      {stats.files_skipped_not_jaiko}",
        f"  failed to read           {stats.files_failed}",
        f"  fully reconciled         {stats.invoices_reconciled}",
        "",
        "ROWS",
        f"  read                     {stats.rows_read}",
        f"  accepted into parts.json {stats.rows_accepted}  ({pct:.1f}%)",
        f"  sent to review.csv       {stats.rows_to_review}",
        "",
        "LAYER 2 (vision second read)",
        f"  available                {'yes' if stats.layer2_available else 'no'}",
    ]
    if stats.layer2_note:
        lines.append(f"  note                     {stats.layer2_note}")
    lines += [
        f"  rows checked             {stats.layer2_rows_checked}",
        f"  agreed with Layer 1      {stats.layer2_agreements}",
        f"  disagreed (-> review)    {stats.layer2_disagreements}",
        "",
        "SCANNED ANNEXURES (no text layer - vision is the only read)",
        f"  files                    {stats.scanned_files}",
        f"  pages transcribed        {stats.scanned_pages_read}",
        f"  rows passing the gate    {stats.scanned_rows_accepted}",
        f"  time spent               {stats.scanned_seconds:.1f}s"
        + (
            f"  ({stats.scanned_seconds / stats.scanned_files:.1f}s per file)"
            if stats.scanned_files
            else ""
        ),
        "",
        "PARTS MASTER",
        f"  unique parts written     {stats.parts_written}",
        f"  catalogue conflicts      {stats.catalogue_conflicts}",
    ]

    if extra:
        lines += ["", "NOTES"]
        for key, value in extra.items():
            lines.append(f"  {key}: {value}")

    if stats.errors:
        lines += ["", "ERRORS"]
        lines += [f"  {e}" for e in stats.errors]

    lines += [
        "",
        "Nothing reaches parts.json without passing the Layer-1 arithmetic and",
        "completeness gate. Every row in review.csv carries the specific reason it",
        "could not be proven.",
        "",
    ]
    p.write_text("\n".join(lines), encoding="utf-8")
