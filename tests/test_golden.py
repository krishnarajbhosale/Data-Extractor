"""Phase 1 regression: the golden invoice must reproduce exactly, forever.

Golden file: JI/CP/2526/033 (033_Proforma Invoice LLC Chempack.pdf), a clean 2026
four-page invoice with a two-page annexure of 17 parts.

Every value asserted here was checked by eye against the PDF. If this test fails, the
extractor changed its reading of a known-correct invoice - that is a defect, not a
fixture that needs updating.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from extractor.config import Config
from extractor.pipeline import extract_invoice

REPO_ROOT = Path(__file__).resolve().parent.parent
GOLDEN_PDF = REPO_ROOT / "Proforma invoices" / "033_Proforma Invoice LLC Chempack.pdf"
FIXTURE = Path(__file__).parent / "fixtures" / "033_expected.json"

# Read off the PDF by hand: (item_no, part_code, qty, rate, total).
EXPECTED_ROWS = [
    ("001", "YVB-0110",   10,  197.76,   1977.60),
    ("002", "VYC-00107E", 20,  429.30,   8586.00),
    ("003", "VYC-00108E", 20,  279.33,   5586.60),
    ("004", "VYC-00264A", 200, 187.87,  37574.00),
    ("005", "VYC-00183A", 30,  280.98,   8429.40),
    ("006", "VYC-00189B", 30,  403.86,  12115.80),
    ("007", "VYC-00245C", 400, 432.35, 172940.00),
    ("008", "VYC-00246C", 250, 442.48, 110620.00),
    ("009", "VYC-00247B", 150, 280.98,  42147.00),
    ("010", "VYC-00794A", 250, 428.48, 107120.00),
    ("011", "Z2U-02112A", 100, 250.00,  25000.00),
    ("012", "Z3U-02113A", 50,  175.10,   8755.00),
    ("013", "VYC-00479F", 50,  432.69,  21634.50),
    ("014", "VYC-00480B", 100, 275.89,  27589.00),
    ("015", "VYC-00478B", 100, 243.09,  24309.00),
    ("016", "VYC-00848",  100, 363.09,  36309.00),
    ("017", "VYC-00701D", 10,  215.09,   2150.90),
]

BASIC_EX_WORKS = 652843.80


@pytest.fixture(scope="module")
def invoice():
    if not GOLDEN_PDF.exists():
        pytest.skip(f"Golden PDF not present: {GOLDEN_PDF}")
    return extract_invoice(str(GOLDEN_PDF), Config.load())


def test_header_fields(invoice):
    h = invoice.header
    assert h.invoice_ref == "JI/CP/2526/033"
    assert h.invoice_date == "2026-02-18"          # 18/02/2026, day-first
    assert h.seller_name == "JAIKO INDUSTRIES"
    assert h.customer is not None and "CHEMPACK" in h.customer.upper()


def test_reconciliation_target_is_basic_not_final_total(invoice):
    """Must lock onto the pre-packing ex-works figure, never a freight-inclusive one.

    This invoice prints the same 652843.80 against both 'AS PER ANNEXURE' and
    'BASIC EX-WORKS ANKLESHWAR PRICE' and has no packing line, so either label is
    correct here; the annexure figure is preferred because it is the most direct
    statement of what the table should sum to.
    """
    assert invoice.header.basic_price_inr == pytest.approx(BASIC_EX_WORKS, abs=0.005)
    assert invoice.header.basic_price_label == "as per annexure"
    # The page-1 CPT total is 913943.80; picking that up would be a silent 40% error.
    assert invoice.header.basic_price_inr != pytest.approx(913943.80, abs=0.005)


def test_row_count_and_no_phantom_summary_row(invoice):
    """17 real parts - the page-1 'AS PER ANNEXURE' row must not become a line item."""
    assert len(invoice.items) == 17
    names = " ".join(i.name_raw.upper() for i in invoice.items)
    assert "AS PER ANNEXURE" not in names


def test_every_row_matches_the_pdf(invoice):
    actual = [
        (i.item_no, i.part_code, i.quantity, i.rate_inr, i.total_inr)
        for i in invoice.items
    ]
    assert len(actual) == len(EXPECTED_ROWS)
    for got, want in zip(actual, EXPECTED_ROWS):
        assert got[0] == want[0]
        assert got[1] == want[1], f"item {want[0]}: part code"
        assert got[2] == pytest.approx(want[2]), f"item {want[0]}: quantity"
        assert got[3] == pytest.approx(want[3], abs=0.005), f"item {want[0]}: rate"
        assert got[4] == pytest.approx(want[4], abs=0.005), f"item {want[0]}: total"


def test_line_arithmetic_holds_for_every_row(invoice):
    for item in invoice.items:
        assert item.quantity is not None and item.rate_inr is not None
        expected = item.quantity * item.rate_inr
        assert item.total_inr == pytest.approx(expected, abs=0.005), (
            f"item {item.item_no}: {item.rate_inr} x {item.quantity} != {item.total_inr}"
        )


def test_line_totals_sum_to_the_basic_ex_works_figure(invoice):
    total = sum(i.total_inr for i in invoice.items)
    assert total == pytest.approx(BASIC_EX_WORKS, abs=0.01)
    assert invoice.table_total_inr == pytest.approx(BASIC_EX_WORKS, abs=0.01)


def test_multi_page_annexure_is_merged(invoice):
    """Items 001-010 sit on page 3 and 011-017 on page 4; numbering continues."""
    pages = {i.item_no: i.page for i in invoice.items}
    assert pages["010"] == 3
    assert pages["011"] == 4
    assert [i.item_no for i in invoice.items] == [r[0] for r in EXPECTED_ROWS]


def test_cyrillic_homoglyphs_in_part_codes_are_normalised(invoice):
    """Three codes carry a Cyrillic letter that looks Latin. Unfolded, they would
    become phantom parts that never merge with their true twins."""
    by_item = {i.item_no: i for i in invoice.items}

    expected = {
        "007": ("VYC-00245С", "VYC-00245C"),  # U+0421 CYRILLIC CAPITAL ES
        "012": ("Z3U-02113А", "Z3U-02113A"),  # U+0410 CYRILLIC CAPITAL A
        "015": ("VYC-00478В", "VYC-00478B"),  # U+0412 CYRILLIC CAPITAL VE
    }
    for item_no, (raw, normalised) in expected.items():
        item = by_item[item_no]
        assert item.part_code_raw == raw
        assert item.part_code == normalised
        assert item.part_code.isascii()
        assert any("Cyrillic" in f for f in item.flags), (
            f"item {item_no}: homoglyph fold must be flagged for audit, not silent"
        )

    # Every other code was already pure Latin and must be left untouched.
    for item in invoice.items:
        if item.item_no not in expected:
            assert item.part_code == item.part_code_raw


def test_bilingual_names_split_by_script(invoice):
    by_item = {i.item_no: i for i in invoice.items}

    assert by_item["006"].part_name_en == 'CONCHOID ROLLER 8"'
    assert by_item["006"].part_name_ru == "Ролик ведущий"

    # Separator style varies ('COMPLETE /Ролик', 'COMPL/ ролик', '8"/ Ролик'); the split
    # is on script change, not on the slash.
    assert by_item["001"].part_name_en == "ROULETTE NAVETTE COMPLETE"
    assert by_item["001"].part_name_ru == "Ролик регулировочный"
    assert by_item["002"].part_name_en == "CHONCHOLD ROLLER DRIVE COMPL"
    assert by_item["002"].part_name_ru == "ролик опорный передний"

    for item in invoice.items:
        assert item.part_name_en, f"item {item.item_no}: lost the English name"
        assert item.part_name_ru, f"item {item.item_no}: lost the Russian name"
        assert item.part_name_en.isascii() or "°" in item.part_name_en


def test_commas_inside_names_are_not_treated_as_numbers(invoice):
    """Rule: only rate/qty/total cells are number-cleaned.

    Item 017's name is 'EXCENTER ROLL D50,W. BOLT' and item 007's is
    'SL 6 SHUTTLE WHEEL (6,5°)...' - the commas there are text, not thousands separators.
    """
    by_item = {i.item_no: i for i in invoice.items}
    assert by_item["017"].part_name_en == "EXCENTER ROLL D50,W. BOLT"
    assert "6,5°" in by_item["007"].part_name_en
    assert by_item["017"].rate_inr == pytest.approx(215.09, abs=0.005)


def test_machine_types_read_correctly(invoice):
    by_item = {i.item_no: i for i in invoice.items}
    assert by_item["001"].machine_type == "SL 4"
    assert by_item["004"].machine_type == "SL-62"
    assert by_item["013"].machine_type == "FX-8.0"


def test_rows_are_keyed_by_invoice_and_item_not_part_code(invoice):
    keys = [i.row_key for i in invoice.items]
    assert len(set(keys)) == len(keys)
    assert all(k[0] == "JI/CP/2526/033" for k in keys)


def test_no_extraction_problems_reported(invoice):
    assert invoice.header.problems == []


def test_matches_stored_fixture(invoice):
    """Byte-for-byte regression against the signed-off read."""
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
    actual = invoice.to_dict()
    for item in actual["items"]:
        item.pop("accepted", None)
        item.pop("failures", None)
        item.pop("verified_by", None)
    assert actual == expected
