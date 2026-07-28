"""Composes the per-file Layer-1 read: page-1 header, then the annexure tables."""

from __future__ import annotations

import os

from .company_guard import check_company
from .config import Config
from .header import extract_header
from .models import ExtractedInvoice
from .tables import extract_invoice_tables, page_texts


def extract_invoice(path: str, cfg: Config) -> ExtractedInvoice:
    """Read one PDF into an ExtractedInvoice. No acceptance decisions are made here."""
    texts = page_texts(path)
    page1 = texts[0] if texts else ""

    header = extract_header(page1, os.path.basename(path), cfg)
    header.source_path = str(path)
    invoice = ExtractedInvoice(header=header)

    guard = check_company(page1, cfg)
    if guard.should_skip:
        # Read nothing further. A non-JAIKO invoice must not contribute rows at all.
        invoice.skipped_reason = guard.reason
        return invoice

    extract_invoice_tables(path, invoice, cfg)

    if not invoice.items:
        invoice.header.problems.append(
            "No annexure rows could be read from this file. If page 2 is a scanned "
            "image the parts table has no text layer for Layer 1 to read."
        )

    return invoice
