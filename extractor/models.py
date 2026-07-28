"""Plain data carriers shared across the pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class InvoiceHeader:
    """Everything read from page 1."""

    source_file: str
    source_path: str | None = None           # full path, needed to re-render for Layer 2
    invoice_ref: str | None = None
    invoice_date: str | None = None          # ISO YYYY-MM-DD
    invoice_date_raw: str | None = None
    customer: str | None = None
    gstin: str | None = None
    seller_name: str | None = None
    # The figure the annexure line totals must reconcile against. Deliberately the
    # Basic Ex-Works / As-per-annexure value, NOT the final CFR/CPT total.
    basic_price_inr: float | None = None
    basic_price_label: str | None = None
    basic_price_candidates: list[tuple[str, float]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_file": self.source_file,
            "invoice_ref": self.invoice_ref,
            "invoice_date": self.invoice_date,
            "customer": self.customer,
            "gstin": self.gstin,
            "seller_name": self.seller_name,
            "basic_price_inr": self.basic_price_inr,
            "basic_price_label": self.basic_price_label,
        }


@dataclass
class LineItem:
    """One annexure row, as read by Layer 1.

    Rows are identified by (invoice_ref, item_no). Part code is never the identifier -
    the same code legitimately appears twice in one invoice.
    """

    source_file: str
    invoice_ref: str | None
    invoice_date: str | None
    item_no: str | None
    page: int
    source_path: str | None = None           # full path, needed to re-render for Layer 2
    part_code: str | None = None             # homoglyph-normalised, the identity form
    part_code_raw: str | None = None         # exactly as read, for audit
    part_name_en: str = ""
    part_name_ru: str = ""
    name_raw: str = ""
    machine_type: str | None = None
    delivery_week: str | None = None
    quantity: float | None = None
    rate_inr: float | None = None
    total_inr: float | None = None
    layout_id: str | None = None
    # "text" = read from the PDF text layer by Layer 1.
    # "vision" = the page is a scan with no text layer, so the only read came from the
    # local vision model. Such a row still has to pass the identical Layer-1 gate.
    read_method: str = "text"
    # Set when the row's figures are known-garbage rather than merely unproven - two
    # rows merged or printed over each other. Such values must be kept out of the
    # grand-total sum, or a fused 1,148,476,500 turns a shortfall into a fake surplus
    # and misdiagnoses the whole invoice.
    value_unreliable: bool = False
    # Soft signals gathered during extraction; feed the borderline decision in Layer 2.
    flags: list[str] = field(default_factory=list)
    # Hard failures from the Layer-1 gate. Non-empty means the row is rejected.
    failures: list[str] = field(default_factory=list)
    accepted: bool = False
    verified_by: list[str] = field(default_factory=list)

    @property
    def row_key(self) -> tuple[str | None, str | None]:
        return (self.invoice_ref, self.item_no)

    def read_dict(self) -> dict[str, Any]:
        """The comparable field set - what Layer 2 is asked to re-read."""
        return {
            "item_no": self.item_no,
            "part_code": self.part_code,
            "quantity": self.quantity,
            "rate_inr": self.rate_inr,
            "total_inr": self.total_inr,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_file": self.source_file,
            "invoice_ref": self.invoice_ref,
            "invoice_date": self.invoice_date,
            "item_no": self.item_no,
            "page": self.page,
            "part_code": self.part_code,
            "part_code_raw": self.part_code_raw,
            "part_name_en": self.part_name_en,
            "part_name_ru": self.part_name_ru,
            "machine_type": self.machine_type,
            "delivery_week": self.delivery_week,
            "quantity": self.quantity,
            "rate_inr": self.rate_inr,
            "total_inr": self.total_inr,
            "layout_id": self.layout_id,
            "read_method": self.read_method,
            "flags": list(self.flags),
            "failures": list(self.failures),
            "accepted": self.accepted,
            "verified_by": list(self.verified_by),
        }


@dataclass
class ExtractedInvoice:
    header: InvoiceHeader
    items: list[LineItem] = field(default_factory=list)
    table_total_inr: float | None = None     # the 'Total Amount' row inside the annexure
    skipped_reason: str | None = None        # set when the company guard rejects the file

    def to_dict(self) -> dict[str, Any]:
        return {
            "header": self.header.to_dict(),
            "table_total_inr": self.table_total_inr,
            "skipped_reason": self.skipped_reason,
            "items": [i.to_dict() for i in self.items],
        }
