"""Annexure table extraction and multi-page merge.

Cell-based, never line-based. The PDF text layer glues adjacent columns together - a raw
text line reads 'VYC-00107EDRIVE COMPL/ ролик опорный' with the part code fused to the
name - so only pdfplumber's table cells give a trustworthy column split.
"""

from __future__ import annotations

import pdfplumber

from .bilingual import split_bilingual
from .config import Config
from .models import ExtractedInvoice, LineItem
from .normalize import (
    collapse_whitespace,
    count_numeric_tokens,
    cyrillic_chars_in,
    normalize_label,
    normalize_part_code,
    parse_number,
    parse_quantity,
    strip_all_whitespace,
)
from .templates import ColumnMap, build_column_map, find_header, missing_required_roles


def extract_tables_from_pdf(path: str) -> list[tuple[int, list[list[str | None]]]]:
    """Every table in the file as (1-based page number, table)."""
    out: list[tuple[int, list[list[str | None]]]] = []
    with pdfplumber.open(path) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            for table in page.extract_tables():
                out.append((page_no, table))
    return out


def page_texts(path: str) -> list[str]:
    with pdfplumber.open(path) as pdf:
        return [(page.extract_text() or "") for page in pdf.pages]


def _is_summary_table(cmap: ColumnMap, cfg: Config) -> bool:
    identity = cfg.templates.get("table_identity", {})
    for role in identity.get("summary_table_roles", []):
        if cmap.has(role):
            return True
    return False


def _has_annexure_signal(cmap: ColumnMap, cfg: Config) -> bool:
    identity = cfg.templates.get("table_identity", {})
    signals = identity.get("annexure_signal_roles", [])
    if not signals:
        return True
    return any(cmap.has(role) for role in signals)


def _row_text(row: list[str | None]) -> str:
    return collapse_whitespace(" ".join(str(c) for c in row if c))


def _is_non_item_row(row: list[str | None], cfg: Config) -> str | None:
    """Return the marker matched if this row is a total/annotation row, else None."""
    norm = normalize_label(_row_text(row))
    if not norm:
        return "empty"
    for marker in cfg.non_item_row_markers:
        if normalize_label(marker) in norm:
            return marker
    return None


def _looks_like_item_row(
    row: list[str | None], cmap: ColumnMap, cfg: Config | None = None
) -> bool:
    """Does this row describe a part?

    Deliberately does NOT require readable numbers - a row whose figures are unreadable is
    still a real row and must reach review.csv with a reason, because dropping it here
    would be exactly the silent loss this tool exists to prevent.

    But a non-empty part-code cell alone is not enough. Continuation rows carry fragments
    like '(compl)' in that column, and stacked Russian header rows carry '№ запчасти'.
    Treating either as a part invented 164 phantom rows across the archive.

    A readable number is NOT identity either. Some annexures end with a bare total row
    carrying no label at all - ['', '', '', '', '', '', '2,38,000.00', ''] - which would
    otherwise be read as a part and double the invoice.
    """
    item_no = strip_all_whitespace(cmap.cell(row, "item_no"))
    if item_no and any(ch.isdigit() for ch in item_no):
        return True

    code = strip_all_whitespace(cmap.cell(row, "part_code"))
    if code and _looks_like_part_code(code, cfg):
        return True

    return False


def _is_unlabelled_total_row(row: list[str | None], cmap: ColumnMap) -> bool:
    """A trailing total row that carries a figure but no label and no identity."""
    for role in ("item_no", "part_code", "name"):
        if collapse_whitespace(cmap.cell(row, role)):
            return False
    return any(
        parse_number(cmap.cell(row, role)) is not None for role in ("rate", "total")
    )


def _looks_like_part_code(code: str, cfg: Config | None) -> bool:
    """Loose plausibility test used only to tell a code apart from prose.

    Acceptance of the code itself is the validator's job; this only decides whether the
    cell is a code at all.
    """
    if not code or len(code) < 3:
        return False
    if not any(ch.isdigit() for ch in code):
        return False
    # A real code is Latin/ASCII. Cyrillic here means a Russian header or a name.
    ascii_letters = sum(1 for ch in code if ch.isascii() and ch.isalnum())
    return ascii_letters >= max(3, int(len(code) * 0.6))


def _is_header_row(row: list[str | None], cmap: ColumnMap, cfg: Config) -> bool:
    """A repeated or stacked header row sitting among the data.

    Several layouts stack three header rows - English, German and Russian - and the
    Russian one ('№ п/п | № запчасти | Название запчасти') sits below whichever pair was
    detected as the header.
    """
    for role in ("quantity", "rate", "total"):
        if parse_number(cmap.cell(row, role)) is not None:
            return False
    probe = build_column_map([c for c in row], cfg)
    return len(probe.mapping) >= 3


def _merged_row_reason(row: list[str | None], cmap: ColumnMap) -> str | None:
    """Detect a row where pdfplumber fused two visual rows into one.

    The signature is a value cell holding more than one number, e.g. a total cell reading
    '33600\\n10976'. Nothing in such a row can be trusted: the item number, part code and
    every figure may each belong to either of the two source rows.
    """
    for role in ("quantity", "rate", "total"):
        cell = cmap.cell(row, role)
        if count_numeric_tokens(cell) > 1:
            got = collapse_whitespace(cell)
            return (
                f"Two rows appear merged into one in the PDF: the {role} cell holds more "
                f"than one value ({got!r}). No figure in this row can be trusted."
            )
    return None


# Two overlapping rows in the PDF text layer get their glyphs interleaved character by
# character, e.g. 'SL-62' + 'SL-4' arrives as 'SSLL--642' and '14,460' + '20,256' as
# '1240,,426506'. The doubled punctuation is the tell. This matters more than it looks:
# the interleaved quantity '3400' (30 + 40) and rate '48327.500' (482.00 + 5735.00) each
# parse as a perfectly clean single number, so only a structural check catches them.
_INTERLEAVE_SIGNATURES = ("--", ",,", "..", "::")


def _interleaved_row_reason(row: list[str | None], cmap: ColumnMap) -> str | None:
    """Detect a row whose glyphs are interleaved with those of another row."""
    for col_idx, cell in enumerate(row):
        if not cell:
            continue
        flat = collapse_whitespace(cell)
        for sig in _INTERLEAVE_SIGNATURES:
            if sig in flat:
                return (
                    f"Two rows appear printed over each other in the PDF: cell "
                    f"{col_idx} reads {flat[:40]!r}, where '{sig}' is the signature of "
                    f"two rows' characters interleaved. No value in this row is reliable."
                )

    # A value cell with more decimal places than currency allows is the same fault
    # showing up without doubled punctuation.
    for role in ("rate", "total"):
        cell = collapse_whitespace(cmap.cell(row, role))
        if not cell:
            continue
        cleaned = cell.replace(",", "").replace("₹", "").strip()
        if cleaned.count(".") > 1:
            return (
                f"The {role} cell {cell!r} contains more than one decimal point, which "
                f"means two rows' characters are interleaved."
            )
    return None


def _is_continuation_row(row: list[str | None], cmap: ColumnMap) -> bool:
    """A row carrying only the second language of the previous row's name.

    Some layouts print the English name on the item row and the Russian name on a
    following row whose other cells are all empty.
    """
    if _looks_like_item_row(row, cmap, None):
        return False
    for role in ("quantity", "rate", "total"):
        if parse_number(cmap.cell(row, role)) is not None:
            return False
    return bool(collapse_whitespace(cmap.cell(row, "name")))


def build_line_item(
    row: list[str | None],
    cmap: ColumnMap,
    cfg: Config,
    invoice: ExtractedInvoice,
    page_no: int,
) -> LineItem:
    """Turn one mapped table row into a LineItem, recording soft flags as it goes.

    This function reads. It does not judge - acceptance is decided later by the Layer-1
    gate in validate.py.
    """
    homoglyphs = cfg.part_code_cfg.get("cyrillic_homoglyphs", {}) or {}

    item_no = strip_all_whitespace(cmap.cell(row, "item_no")) or None
    raw_code = cmap.cell(row, "part_code")
    code_stripped = strip_all_whitespace(raw_code)

    item = LineItem(
        source_file=invoice.header.source_file,
        source_path=invoice.header.source_path,
        invoice_ref=invoice.header.invoice_ref,
        invoice_date=invoice.header.invoice_date,
        item_no=item_no,
        page=page_no,
        layout_id=cmap.layout_id,
    )

    item.part_code_raw = code_stripped or None
    item.part_code = normalize_part_code(code_stripped, homoglyphs) or None

    if code_stripped:
        cyr = cyrillic_chars_in(code_stripped)
        if cyr:
            names = ", ".join(f"{ch} ({name})" for ch, name in cyr)
            item.flags.append(
                f"Part code contained Cyrillic look-alike letters, normalised to Latin: {names}."
            )

    name_raw = collapse_whitespace(cmap.cell(row, "name"))
    item.name_raw = name_raw
    item.part_name_en, item.part_name_ru = split_bilingual(name_raw)

    item.machine_type = collapse_whitespace(cmap.cell(row, "machine_type")) or None
    item.delivery_week = collapse_whitespace(cmap.cell(row, "delivery_week")) or None

    item.quantity = parse_quantity(cmap.cell(row, "quantity"))
    item.rate_inr = parse_number(cmap.cell(row, "rate"))
    item.total_inr = parse_number(cmap.cell(row, "total"))

    if not cmap.has("quantity"):
        item.flags.append("This layout has no quantity column, so rate x qty cannot be checked.")
    elif item.quantity is None:
        raw_qty = collapse_whitespace(cmap.cell(row, "quantity"))
        item.flags.append(f"Quantity cell was not a clean number (read {raw_qty!r}).")

    if not cmap.has("part_code"):
        item.flags.append("This layout has no part-code column.")

    return item


def extract_invoice_tables(
    path: str, invoice: ExtractedInvoice, cfg: Config
) -> ExtractedInvoice:
    """Walk every table in the file, keep the annexure rows, merge across pages.

    A continuation page carries no header of its own; the column map from the first
    annexure page is reused, but only when the column count still matches.
    """
    active_map: ColumnMap | None = None

    for page_no, table in extract_tables_from_pdf(path):
        if not table:
            continue

        cmap = find_header(table, cfg)
        start_row = 0

        if cmap is not None:
            if _is_summary_table(cmap, cfg):
                # Page-1 summary. Not parts data - skip without comment.
                continue
            if not _has_annexure_signal(cmap, cfg):
                continue
            missing = missing_required_roles(cmap, cfg)
            if missing:
                invoice.header.problems.append(
                    f"Page {page_no}: annexure table is missing required column(s) "
                    f"{', '.join(missing)}; its rows cannot be read."
                )
                continue
            active_map = cmap
            start_row = (cmap.header_row_index or 0) + 1
        else:
            # No header on this table. Only a genuine continuation of the annexure we are
            # already reading, with the same column count, may be parsed.
            if active_map is None:
                continue
            width = max(len(r) for r in table)
            if width != active_map.column_count:
                invoice.header.problems.append(
                    f"Page {page_no}: table has {width} columns but the annexure header "
                    f"had {active_map.column_count}; not treated as a continuation."
                )
                continue
            cmap = active_map
            start_row = 0

        last_item_index: int | None = None

        for row in table[start_row:]:
            marker = _is_non_item_row(row, cfg)
            if marker:
                if marker != "empty":
                    total = _total_from_marker_row(row, cmap)
                    if total is not None and invoice.table_total_inr is None:
                        invoice.table_total_inr = total
                continue

            if not _looks_like_item_row(row, cmap, cfg):
                if _is_header_row(row, cmap, cfg):
                    continue  # stacked or repeated header, not data
                if _is_unlabelled_total_row(row, cmap):
                    total = _total_from_marker_row(row, cmap)
                    if total is not None and invoice.table_total_inr is None:
                        invoice.table_total_inr = total
                    continue
                if last_item_index is not None and _is_continuation_row(row, cmap):
                    _absorb_continuation(invoice.items[last_item_index], row, cmap)
                    continue
                text = _row_text(row)
                if text:
                    invoice.header.problems.append(
                        f"Page {page_no}: skipped an unreadable table row: {text[:120]!r}"
                    )
                continue

            item = build_line_item(row, cmap, cfg, invoice, page_no)

            # Structural faults are recorded as hard failures here so the row still
            # reaches review.csv with a precise reason rather than a generic
            # "rate missing".
            merged = _merged_row_reason(row, cmap)
            if merged:
                item.failures.append(merged)
                item.value_unreliable = True

            interleaved = _interleaved_row_reason(row, cmap)
            if interleaved:
                item.failures.append(interleaved)
                item.value_unreliable = True

            invoice.items.append(item)
            last_item_index = len(invoice.items) - 1

    return invoice


def _absorb_continuation(item: LineItem, row: list[str | None], cmap: ColumnMap) -> None:
    """Fold a name-only continuation row into the item above it."""
    extra = collapse_whitespace(cmap.cell(row, "name"))
    if not extra:
        return
    item.name_raw = collapse_whitespace(f"{item.name_raw} {extra}")
    item.part_name_en, item.part_name_ru = split_bilingual(item.name_raw)


def _total_from_marker_row(row: list[str | None], cmap: ColumnMap) -> float | None:
    """Read the grand total off a 'Total Amount' row.

    Prefer the mapped total column; the label itself often sits in a different column
    from the figure. Fall back to the rightmost number on the row.
    """
    value = parse_number(cmap.cell(row, "total"))
    if value is not None:
        return value
    for cell in reversed(row):
        value = parse_number(cell)
        if value is not None:
            return value
    return None
