"""Batch runner: walk a folder of PDFs, resumably, and produce the three outputs.

Resumability is by content hash, not filename, so a renamed or moved file is recognised
as already done and a re-run never duplicates history.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .master import build_master, load_existing_parts, write_parts_json
from .models import LineItem
from .pipeline import extract_invoice
from .report import (
    ReviewRow,
    RunStats,
    review_rows_for_invoice,
    write_review_csv,
    write_run_report,
)
from .validate import validate_invoice


def file_hash(path: str | Path, chunk_size: int = 1 << 20) -> str:
    """SHA-256 of the file contents."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def load_processed_log(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        # A corrupt log must not destroy a run; treat it as empty and rebuild.
        return {}


def save_processed_log(path: str | Path, log: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(log, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def find_pdfs(folder: str | Path) -> list[Path]:
    return sorted(Path(folder).rglob("*.pdf"), key=lambda p: p.name.lower())


def run_folder(
    folder: str | Path,
    cfg: Config,
    resume: bool = True,
    progress: Callable[[str], None] | None = None,
    layer2: Callable[[list[LineItem], Any], dict[str, int]] | None = None,
    scanned_reader: Callable[[str, Any], Any] | None = None,
) -> RunStats:
    """Process every PDF in `folder` and write parts.json, review.csv, run_report.txt."""
    out = cfg.settings.get("output", {})
    parts_path = out.get("parts_json", "output/parts.json")
    review_path = out.get("review_csv", "output/review.csv")
    report_path = out.get("run_report", "output/run_report.txt")
    log_path = out.get("processed_log", "output/.processed.json")

    stats = RunStats()

    # Recorded up front, not by the caller afterwards: parts.json and run_report.txt are
    # written before this function returns, so a flag set after the call would report
    # "Layer 2 unavailable" on a run where Layer 2 did the work.
    if layer2 is not None:
        stats.layer2_available = bool(getattr(layer2, "available", False))
        stats.layer2_note = str(getattr(layer2, "note", ""))
    else:
        stats.layer2_note = "not requested for this run"

    log = load_processed_log(log_path) if resume else {}

    pdfs = find_pdfs(folder)
    stats.files_seen = len(pdfs)

    accepted_items: list[LineItem] = []
    review_rows: list[ReviewRow] = []

    # Work already done on a previous run is replayed from the log so an interrupted run
    # can resume without re-reading every PDF. Review rows are replayed too - otherwise a
    # resumed run would rewrite review.csv with only the newly-read files in it, quietly
    # discarding everything a human still had to check.
    for entry in log.values():
        for raw in entry.get("accepted_rows", []):
            accepted_items.append(_row_from_log(raw))
        for raw in entry.get("review_rows", []):
            review_rows.append(ReviewRow(**raw))
            stats.rows_to_review += 1
        stats.rows_read += entry.get("rows_read", 0)
        stats.rows_accepted += entry.get("rows_accepted", 0)
        if entry.get("reconciled"):
            stats.invoices_reconciled += 1

    for pdf in pdfs:
        try:
            digest = file_hash(pdf)
        except OSError as exc:
            stats.files_failed += 1
            stats.errors.append(f"{pdf.name}: could not be read ({exc}).")
            continue

        if resume and digest in log:
            stats.files_skipped_already_done += 1
            if progress:
                progress(f"skip (done)  {pdf.name}")
            continue

        if progress:
            progress(f"read         {pdf.name}")

        try:
            invoice = extract_invoice(str(pdf), cfg)
        except Exception as exc:  # noqa: BLE001 - never abort the batch on one bad file
            stats.files_failed += 1
            stats.errors.append(f"{pdf.name}: {type(exc).__name__}: {exc}")
            review_rows.append(
                ReviewRow(
                    source_file=pdf.name,
                    reason=f"File could not be processed: {type(exc).__name__}: {exc}",
                )
            )
            continue

        stats.files_processed += 1

        # A file whose annexure is a scan has no text for Layer 1 to read. Ask the
        # vision model to transcribe it, then put those rows through the identical
        # Layer-1 gate below - they earn no special treatment for having come from
        # vision, and are admitted only by the same arithmetic.
        if (
            not invoice.items
            and not invoice.skipped_reason
            and scanned_reader is not None
        ):
            scan = scanned_reader(str(pdf), invoice)
            if scan.items:
                invoice.items.extend(scan.items)
                stats.scanned_pages_read += len(scan.pages_read)
                stats.scanned_seconds += scan.seconds
                stats.scanned_files += 1
                if progress:
                    progress(
                        f"  vision      {len(scan.items)} row(s) from "
                        f"{len(scan.pages_read)} scanned page(s) in {scan.seconds:.1f}s"
                    )
            if scan.note:
                invoice.header.problems.append(scan.note)

        result = validate_invoice(invoice, cfg)

        if invoice.skipped_reason:
            stats.files_skipped_not_jaiko += 1

        if result.reconciled and result.sequence_ok:
            stats.invoices_reconciled += 1

        if layer2 is not None and invoice.items:
            counts = layer2(invoice.items, cfg)
            stats.layer2_rows_checked += counts.get("checked", 0)
            stats.layer2_agreements += counts.get("agreed", 0)
            stats.layer2_disagreements += counts.get("disagreed", 0)

        stats.rows_read += len(invoice.items)
        file_accepted = [i for i in invoice.items if i.accepted]
        accepted_items.extend(file_accepted)
        stats.scanned_rows_accepted += sum(
            1 for i in file_accepted if i.read_method == "vision"
        )

        rows = review_rows_for_invoice(invoice, result.problems)
        review_rows.extend(rows)
        stats.rows_to_review += len(rows)
        stats.rows_accepted += len(file_accepted)

        log[digest] = {
            "file": pdf.name,
            "invoice_ref": invoice.header.invoice_ref,
            "processed_at": datetime.now().replace(microsecond=0).isoformat(),
            "rows_read": len(invoice.items),
            "rows_accepted": len(file_accepted),
            "reconciled": bool(result.reconciled and result.sequence_ok),
            "accepted_rows": [_row_to_log(i) for i in file_accepted],
            "review_rows": [r.as_dict() for r in rows],
        }
        save_processed_log(log_path, log)

    existing = load_existing_parts(parts_path) if resume else []
    master = build_master(accepted_items, cfg, existing_parts=existing)

    for conflict in master.conflicts:
        review_rows.append(
            ReviewRow(
                source_file="(parts master)",
                part_code=conflict.part_code,
                reason=conflict.reason,
            )
        )
    stats.catalogue_conflicts = len(master.conflicts)
    stats.rows_to_review += len(master.conflicts)

    write_parts_json(
        parts_path,
        master.parts,
        invoice_count=stats.files_processed + stats.files_skipped_already_done,
        layer2_available=stats.layer2_available,
    )
    stats.parts_written = len(master.parts)

    write_review_csv(review_path, review_rows)
    write_run_report(
        report_path,
        stats,
        extra={
            "unreconciled invoice policy": cfg.validation.get(
                "unreconciled_invoice_policy", "strict"
            )
        },
    )
    return stats


def _row_to_log(item: LineItem) -> dict[str, Any]:
    """The minimum needed to rebuild an accepted row for the master on resume."""
    return {
        "source_file": item.source_file,
        "invoice_ref": item.invoice_ref,
        "invoice_date": item.invoice_date,
        "item_no": item.item_no,
        "part_code": item.part_code,
        "part_name_en": item.part_name_en,
        "part_name_ru": item.part_name_ru,
        "machine_type": item.machine_type,
        "quantity": item.quantity,
        "rate_inr": item.rate_inr,
        "total_inr": item.total_inr,
        "verified_by": list(item.verified_by),
        # Preserved so a resumed run can still tell which rows came off a scan.
        "read_method": item.read_method,
    }


def _row_from_log(raw: dict[str, Any]) -> LineItem:
    item = LineItem(
        source_file=raw.get("source_file", ""),
        invoice_ref=raw.get("invoice_ref"),
        invoice_date=raw.get("invoice_date"),
        item_no=raw.get("item_no"),
        page=0,
    )
    item.part_code = raw.get("part_code")
    item.part_name_en = raw.get("part_name_en", "")
    item.part_name_ru = raw.get("part_name_ru", "")
    item.machine_type = raw.get("machine_type")
    item.quantity = raw.get("quantity")
    item.rate_inr = raw.get("rate_inr")
    item.total_inr = raw.get("total_inr")
    item.verified_by = list(raw.get("verified_by", []))
    item.read_method = raw.get("read_method", "text")
    item.accepted = True
    return item
