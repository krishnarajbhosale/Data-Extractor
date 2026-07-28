"""LIVE integration test: a real round-trip against the local Ollama vision model.

No mocks. This renders a genuinely scanned annexure, sends it to the model actually
running on this machine, and asserts the transcription matches values verified by eye
against the PDF - and that it passes the identical Layer-1 gate a text row must pass.

Skipped automatically when Ollama is not running, so the suite stays green on a machine
without it. Run it explicitly with:

    pytest tests/test_vision_live.py -q -s
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from extractor.config import Config
from extractor.pipeline import extract_invoice
from extractor.validate import validate_invoice
from extractor.vision import find_scanned_pages, probe_ollama, read_scanned_annexure

REPO_ROOT = Path(__file__).resolve().parent.parent
INVOICES = REPO_ROOT / "Proforma invoices"

# A genuinely scanned invoice: page 1 has text, page 2 is an image with no text layer.
# Ground truth read off the rendered page by eye, and independently corroborated - the
# same part code Z4O-03605 appears in text-based invoices at the same rate, 475.00.
SCANNED_PDF = INVOICES / "JAIKO_02_Proforma Invoice_CHEMPACK.pdf"
EXPECTED = {
    "item_no": "1",
    "part_code": "Z4O-03605",
    "quantity": 100.0,
    "rate_inr": 475.00,
    "total_inr": 47500.00,
}
EXPECTED_BASIC_EX_WORKS = 47500.00


def _ollama_or_skip(cfg: Config):
    available, note = probe_ollama(cfg)
    if not available:
        pytest.skip(f"Ollama not available: {note}")
    return note


@pytest.fixture(scope="module")
def cfg():
    return Config.load()


def test_ollama_is_reachable_with_the_configured_model(cfg):
    note = _ollama_or_skip(cfg)
    assert "qwen2.5vl:7b" in note


def test_the_target_file_really_has_no_text_layer(cfg):
    """Guards the premise: if this file ever gains a text layer, the test is moot."""
    if not SCANNED_PDF.exists():
        pytest.skip("scanned sample not present")
    pages = find_scanned_pages(str(SCANNED_PDF), cfg)
    assert pages == [2], f"expected page 2 to be the scanned annexure, got {pages}"

    invoice = extract_invoice(str(SCANNED_PDF), cfg)
    assert invoice.items == [], "Layer 1 must find nothing here - the page is an image"
    # But page 1 IS text, and supplies the figure the vision rows get reconciled against.
    assert invoice.header.basic_price_inr == pytest.approx(EXPECTED_BASIC_EX_WORKS)


def _require_text_master(cfg):
    """The part-code cross-check needs the text-derived master to corroborate against."""
    from extractor.master import load_existing_parts

    path = cfg.settings.get("output", {}).get("parts_json", "output/parts.json")
    codes = {str(p.get("part_code", "")).upper() for p in load_existing_parts(path)}
    if EXPECTED["part_code"] not in codes:
        pytest.skip(
            f"{path} does not yet contain {EXPECTED['part_code']}; run the text pass "
            f"first (run.py <folder>) so vision codes have something to corroborate against"
        )


@pytest.mark.slow
def test_live_vision_read_of_a_scanned_annexure_passes_the_gate(cfg, capsys):
    """The whole point: vision transcribes a scan, then the arithmetic gate admits it."""
    _ollama_or_skip(cfg)
    if not SCANNED_PDF.exists():
        pytest.skip("scanned sample not present")
    _require_text_master(cfg)

    invoice = extract_invoice(str(SCANNED_PDF), cfg)
    assert invoice.items == []

    started = time.monotonic()
    scan = read_scanned_annexure(str(SCANNED_PDF), invoice, cfg)
    elapsed = time.monotonic() - started

    with capsys.disabled():
        print(f"\n--- LIVE VISION READ  ({elapsed:.1f}s total) ---")
        print(f"pages read: {scan.pages_read}   passes: {len(scan.raw_passes)}")
        for i, raw in enumerate(scan.raw_passes, 1):
            print(f"  raw pass {i} (dpi {raw.get('_dpi')}): {raw.get('rows')}")
        if scan.note:
            print(f"  note: {scan.note}")

    assert scan.items, "the vision model returned no rows at all"

    # Feed the vision rows through the SAME gate a text row faces.
    invoice.items.extend(scan.items)
    result = validate_invoice(invoice, cfg)

    accepted = [i for i in invoice.items if i.accepted]

    with capsys.disabled():
        print("--- AFTER THE LAYER-1 GATE ---")
        print(
            f"reconciled={result.reconciled}  sequence_ok={result.sequence_ok}  "
            f"accepted={result.accepted_count}  rejected={result.rejected_count}"
        )
        for item in invoice.items:
            print(
                f"  item {item.item_no}  code={item.part_code}  qty={item.quantity}  "
                f"rate={item.rate_inr}  total={item.total_inr}  "
                f"accepted={item.accepted}  via={item.verified_by}"
            )
            for failure in item.failures:
                print(f"      REJECTED: {failure}")
        for problem in result.problems:
            print(f"  invoice problem: {problem}")

    # --- what must hold every single time -------------------------------------
    assert len(scan.items) == 1, f"expected 1 row on this annexure, got {len(scan.items)}"
    row = scan.items[0]
    assert row.read_method == "vision"
    assert row.item_no == EXPECTED["item_no"]

    # The figures have been stable across every observed run of this model.
    assert row.quantity == pytest.approx(EXPECTED["quantity"])
    assert row.rate_inr == pytest.approx(EXPECTED["rate_inr"], abs=0.005)
    assert row.total_inr == pytest.approx(EXPECTED["total_inr"], abs=0.005)

    # The vision rows must reconcile to the page-1 figure, which is real text.
    assert result.reconciled is True, "vision rows must reconcile to the page-1 figure"
    assert result.line_sum_inr == pytest.approx(EXPECTED_BASIC_EX_WORKS, abs=0.01)

    # --- the disposition, which depends on whether the reads corroborated ------
    #
    # This model is not stable on the O/0 character in Z4O-03605: observed runs have
    # produced the correct letter O at both resolutions, and the digit 0 at one of them.
    # Both outcomes are CORRECT SYSTEM BEHAVIOUR, and the invariant is which one follows:
    # a row is accepted if and only if the resolutions corroborated each other. Asserting
    # unconditional acceptance would be asserting that the model never wavers, which is
    # exactly the thing this design refuses to assume.
    corroborated = not any(
        "did not agree" in f or "differ only by characters" in f or "not corroborated" in f
        for f in row.failures
    )

    if corroborated:
        assert row.accepted is True
        assert result.accepted_count == 1
        assert row.verified_by == ["arithmetic", "vision_read"]
        assert row.part_code == EXPECTED["part_code"]
    else:
        assert row.accepted is False, (
            "a row the two resolutions read differently must never be accepted"
        )
        assert result.accepted_count == 0
        assert row.failures, "an uncorroborated row must carry a reason"
        # Whatever went wrong, the money was still proven - only the identity was not.
        assert row.rate_inr == pytest.approx(EXPECTED["rate_inr"], abs=0.005)


@pytest.mark.slow
def test_a_wrong_vision_read_is_rejected_by_the_gate(cfg):
    """The safety property: if the model misreads a number, arithmetic catches it.

    Simulated by corrupting the transcription after the model returns it - the gate
    must refuse it exactly as it refuses a bad text row.
    """
    _ollama_or_skip(cfg)
    if not SCANNED_PDF.exists():
        pytest.skip("scanned sample not present")
    _require_text_master(cfg)

    invoice = extract_invoice(str(SCANNED_PDF), cfg)
    scan = read_scanned_annexure(str(SCANNED_PDF), invoice, cfg)
    assert scan.items

    # A plausible-looking misread of the rate: 475.00 -> 415.00
    scan.items[0].rate_inr = 415.00

    invoice.items.extend(scan.items)
    result = validate_invoice(invoice, cfg)

    assert result.accepted_count == 0
    assert scan.items[0].accepted is False
    assert any(
        "arithmetic does not hold" in f or "invoice as a whole" in f
        for f in scan.items[0].failures
    )


def test_clean_text_files_are_never_sent_to_vision(cfg):
    """Cost and correctness: a file with a readable text layer must not be rasterised."""
    for name in [
        "033_Proforma Invoice LLC Chempack.pdf",
        "003. Proforma Invoice - Chempack.pdf",
        "041_Proforma Invoice LLC Chempack.pdf",
    ]:
        path = INVOICES / name
        if not path.exists():
            continue
        assert find_scanned_pages(str(path), cfg) == [], f"{name} must not go to vision"


def test_a_confusable_part_code_is_caught_not_silently_admitted(cfg):
    """The identity guard: arithmetic proves the money, never the part code.

    At 100 dpi this model read Z4O-03605 (letter O) as Z40-03605 (digit zero). That
    misread satisfies every arithmetic check and every plausibility pattern, and would
    enter the master as a brand-new part, fragmenting the real one's history.
    """
    from extractor.vision import _cross_check_part_code
    from extractor.models import LineItem

    known = {"Z4O-03605", "VYC-00189B"}

    wrong = LineItem(source_file="x.pdf", invoice_ref="R", invoice_date="2025-06-25",
                     item_no="1", page=2)
    wrong.part_code = "Z40-03605"           # digit zero - the actual misread
    _cross_check_part_code(wrong, known)
    assert wrong.failures, "a confusable misread must not pass silently"
    assert "Z4O-03605" in wrong.failures[0]

    right = LineItem(source_file="x.pdf", invoice_ref="R", invoice_date="2025-06-25",
                     item_no="1", page=2)
    right.part_code = "Z4O-03605"
    _cross_check_part_code(right, known)
    assert right.failures == []
    assert any("corroborated" in f for f in right.flags)

    unknown = LineItem(source_file="x.pdf", invoice_ref="R", invoice_date="2025-06-25",
                       item_no="1", page=2)
    unknown.part_code = "QQQ-99999"
    _cross_check_part_code(unknown, known)
    assert unknown.failures, "an uncorroborated new code must go to review"
