"""Phase 2 regressions: real template variants, and the traps they hide.

Every case here is taken from an actual file in the archive. Each one silently corrupted
the output before it was fixed, so each is worth a permanent test.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from extractor.company_guard import check_company
from extractor.config import Config
from extractor.normalize import count_numeric_tokens, parse_number
from extractor.pipeline import extract_invoice
from extractor.tables import page_texts
from extractor.templates import build_column_map

REPO_ROOT = Path(__file__).resolve().parent.parent
INVOICES = REPO_ROOT / "Proforma invoices"


@pytest.fixture(scope="module")
def cfg():
    return Config.load()


def _invoice(name: str, cfg):
    path = INVOICES / name
    if not path.exists():
        pytest.skip(f"Sample not present: {name}")
    return extract_invoice(str(path), cfg)


# --- the packing trap ------------------------------------------------------------

@pytest.mark.parametrize(
    "filename,annexure_sum,packing,post_packing,page1_self_consistent",
    [
        ("005_Proforma Invoice LLC Chempack - 1.pdf", 3165800.00, 94974.00, 3260774.00, True),
        ("012_Proforma Invoice LLC Chempack.pdf",      238000.00,   7140.00,  245140.00, True),
        ("023_Proforma Invoice LLC Chempack.pdf",     1279098.00,  38372.00, 1317470.00, True),
        # Source-document error: 1702226 + 51066 = 1753292, but page 1 prints 1753232
        # (transposed digits, off by 60). The annexure rows still sum to 1702226
        # exactly, so the part prices are unaffected - only JAIKO's own page-1 total is
        # wrong. Targeting the annexure figure rather than the printed total is what
        # keeps this invoice usable.
        ("009_Proforma Invoice LLC Chempack.pdf",     1702226.00,  51066.00, 1753232.00, False),
    ],
)
def test_packing_inclusive_figure_is_not_the_target(
    filename, annexure_sum, packing, post_packing, page1_self_consistent, cfg
):
    """'FINAL BASIC EX-WORKS ANKLESHWAR PRICE' is post-packing and must not be the target.

    Its text contains the whole of 'basic ex-works ankleshwar price', so a naive
    substring match locks onto it and every line sum then looks exactly 3% short.
    """
    invoice = _invoice(filename, cfg)
    assert invoice.header.basic_price_inr == pytest.approx(annexure_sum, abs=0.01)
    assert invoice.header.basic_price_inr != pytest.approx(post_packing, abs=0.01)

    if page1_self_consistent:
        assert annexure_sum + packing == pytest.approx(post_packing, abs=1.0)
    else:
        assert annexure_sum + packing != pytest.approx(post_packing, abs=1.0)

    # Either way, the annexure must reconcile against the chosen target.
    total = sum(i.total_inr for i in invoice.items if not i.failures and i.total_inr)
    assert total == pytest.approx(annexure_sum, abs=1.0)


# --- the interleaved-glyph trap --------------------------------------------------

def test_interleaved_rows_are_rejected_not_silently_read(cfg):
    """Two rows printed over each other interleave glyph by glyph.

    'SL-62' + 'SL-4' arrives as 'SSLL--642'. The danger is that the fused quantity
    ('3400' from 30 and 40) and rate ('48327.500') each parse as a clean single number,
    so without a structural check they would enter the price book looking valid.
    """
    invoice = _invoice("011_Proforma Invoice LLC Chempack.pdf", cfg)
    bad = [i for i in invoice.items if i.failures]
    assert bad, "expected interleaved rows to be caught in this file"
    assert any(
        "printed over each other" in f or "interleaved" in f
        for i in bad
        for f in i.failures
    )

    # Nothing absurd may survive into the accepted set.
    for item in invoice.items:
        if not item.failures and item.total_inr is not None:
            assert item.total_inr < invoice.header.basic_price_inr * 1.01


def test_stacked_cell_values_are_never_fused_into_one_number():
    """A cell holding two stacked values must be rejected, never concatenated.

    '33600\\n10976' fused to 3360010976 - a plausible-looking number belonging to no
    row at all - was the single worst silent error found in the archive.
    """
    assert parse_number("33600\n10976") is None
    assert count_numeric_tokens("33600\n10976") == 2
    # Legitimate single values must still parse.
    assert parse_number("₹1,81,240.00") == pytest.approx(181240.00)
    assert parse_number("652843.80") == pytest.approx(652843.80)


# --- ambiguous column labels ------------------------------------------------------

def test_amount_inr_means_rate_or_total_depending_on_context(cfg):
    """The same label means different things in different years.

    2023 layout:  'Amount INR' = rate,  'Total Amount INR' = total
    2024 layout:  'Rate INR'   = rate,  'Amount INR'       = total
    """
    header_2023 = [
        "Item", "Part number", "Quantity", "Name of the part",
        "Machine typ", "Part Image", "Amount INR", "Total Amount INR",
    ]
    cmap = build_column_map(header_2023, cfg)
    assert cmap.index("rate") == 6
    assert cmap.index("total") == 7

    header_2024 = [
        "Item", "Artikel part number", "Artikelname name of the part",
        "Maschinentyp machine typ", "Delivery Week", "Menge quantity",
        "Rate INR", "Amount INR", "Part Image",
    ]
    cmap = build_column_map(header_2024, cfg)
    assert cmap.index("rate") == 6
    assert cmap.index("total") == 7


def test_german_headers_resolve(cfg):
    """A whole layout family labels its columns in German."""
    cmap = build_column_map(
        ["", "Artikel nummer", "Artikelname", "Maschinentyp",
         "Delivery", "Menge", "Rate", "Total", "Part Image"],
        cfg,
    )
    assert cmap.index("part_code") == 1
    assert cmap.index("name") == 2
    assert cmap.index("machine_type") == 3
    assert cmap.index("quantity") == 5
    assert cmap.index("rate") == 6
    assert cmap.index("total") == 7


def test_column_order_is_never_assumed(cfg):
    """Quantity sits at a different index in different years; the map must follow labels."""
    cmap = build_column_map(
        ["Item", "Artikel nummer part number", "Menge quantity",
         "Artikelname name of the part", "IMAGE", "Maschinentyp machine typ",
         "RATE INR", "TOTAL AMOUNT"],
        cfg,
    )
    assert cmap.index("quantity") == 2      # not 5, as in the 2026 layout
    assert cmap.index("rate") == 6
    assert cmap.index("total") == 7


# --- the page-1 summary table trap -----------------------------------------------

def test_page1_summary_never_becomes_a_line_item(cfg):
    """'AS PER ANNEXURE' + '01 Lot' + the full invoice value satisfies rate x qty = total.

    Unguarded it enters the price book as one phantom part worth the whole invoice.
    """
    for name in [
        "033_Proforma Invoice LLC Chempack.pdf",
        "003. Proforma Invoice - Chempack.pdf",
        "042_Proforma Invoice LLC Chempack.pdf",
    ]:
        invoice = _invoice(name, cfg)
        for item in invoice.items:
            assert "ANNEXURE" not in (item.name_raw or "").upper()
            assert item.page > 1


# --- company guard -----------------------------------------------------------------

def test_non_jaiko_invoice_is_skipped_entirely(cfg):
    """J P Extrusiontech must contribute nothing to the master."""
    path = INVOICES / "JPEPL_04_Proforma Invoice_CHEMPACK.pdf"
    if not path.exists():
        pytest.skip("non-JAIKO sample not present")

    invoice = extract_invoice(str(path), cfg)
    assert invoice.skipped_reason is not None
    assert "EXTRUSIONTECH" in invoice.skipped_reason.upper()
    assert invoice.items == []


def test_jp_ref_prefix_alone_does_not_condemn_an_invoice(cfg):
    """'JP/CP/...' is a valid JAIKO reference format too - the guard must use the
    beneficiary name, not the prefix."""
    result = check_company(
        "Ref: JP/CP/H/2425/09\nBENEFICIARY : JAIKO INDUSTRIES\n", cfg
    )
    assert result.is_jaiko is True
    assert result.should_skip is False


def test_genuine_jaiko_invoice_passes_the_guard(cfg):
    page1 = page_texts(str(INVOICES / "033_Proforma Invoice LLC Chempack.pdf"))[0]
    result = check_company(page1, cfg)
    assert result.is_jaiko is True
    assert result.should_skip is False


# --- structural variants ------------------------------------------------------------

def test_invoice_without_part_code_column_still_reads_rows(cfg):
    """This file genuinely has no part-number column - the rows are real and must be
    read (they fail the completeness gate later, in Phase 3, not here)."""
    invoice = _invoice("11. Proforma Invoice.pdf", cfg)
    assert len(invoice.items) == 2
    assert all(i.part_code is None for i in invoice.items)
    assert all(i.rate_inr is not None for i in invoice.items)
    total = sum(i.total_inr for i in invoice.items)
    assert total == pytest.approx(317480.00, abs=0.01)


def test_russian_name_on_a_separate_row_is_not_lost(cfg):
    """In this layout the English and Russian names are on two different table rows."""
    invoice = _invoice("11. Proforma Invoice.pdf", cfg)
    for item in invoice.items:
        assert item.part_name_en, "English name missing"
        assert item.part_name_ru, "Russian continuation row was dropped"
        assert "Фильтр расплава" in item.part_name_ru


def test_image_only_annexure_is_reported_not_silently_empty(cfg):
    """8 of 40 files have a scanned page 2 with no text layer. Layer 1 cannot read them
    and must say so rather than returning an empty result that looks like success."""
    invoice = _invoice("JAIKO_01_Proforma Invoice_CHEMPACK.pdf", cfg)
    assert invoice.items == []
    assert any("no annexure rows" in p.lower() for p in invoice.header.problems)


# --- header variants ----------------------------------------------------------------

@pytest.mark.parametrize(
    "filename,ref,date",
    [
        ("033_Proforma Invoice LLC Chempack.pdf",      "JI/CP/2526/033",     "2026-02-18"),
        ("JAIKO_01_Proforma Invoice_CHEMPACK.pdf",     "JI/CP/H/2425/01",    "2024-06-15"),
        ("Proforma Invoice - Upated 19-04-23.pdf",     "JI/CP/2324/001/REV", "2023-04-18"),
        ("45. Proforma Invoice - Chempack - Rev.pdf",  "JI/CP/2425/45-REV",  "2025-02-25"),
        ("33 Proforma Invoice - Chempack.pdf",         "JI/CP/2425/33",      "2024-11-26"),
    ],
)
def test_ref_and_date_variants(filename, ref, date, cfg):
    """JI/JP, optional /H/, optional /Rev or -Rev; dates as 18/04/2023 or June 15, 2024."""
    invoice = _invoice(filename, cfg)
    assert invoice.header.invoice_ref == ref
    assert invoice.header.invoice_date == date
