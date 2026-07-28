"""Phases 3-5: the Layer-1 gate, the parts master, and the batch runner."""

from __future__ import annotations

import copy
import csv
import json
from pathlib import Path

import pytest

from extractor.batch import file_hash, run_folder
from extractor.config import Config
from extractor.master import build_master
from extractor.models import LineItem
from extractor.pipeline import extract_invoice
from extractor.validate import validate_invoice, validate_row

REPO_ROOT = Path(__file__).resolve().parent.parent
INVOICES = REPO_ROOT / "Proforma invoices"
GOLDEN = INVOICES / "033_Proforma Invoice LLC Chempack.pdf"


@pytest.fixture(scope="module")
def cfg():
    return Config.load()


@pytest.fixture
def golden(cfg):
    if not GOLDEN.exists():
        pytest.skip("golden PDF not present")
    return extract_invoice(str(GOLDEN), cfg)


def _row(**kw) -> LineItem:
    base = dict(
        source_file="test.pdf",
        invoice_ref="JI/CP/2526/033",
        invoice_date="2026-02-18",
        item_no="001",
        page=3,
    )
    base.update(kw)
    item = LineItem(**{k: v for k, v in base.items() if k in LineItem.__annotations__})
    for key, value in kw.items():
        if hasattr(item, key):
            setattr(item, key, value)
    return item


# --- the gate ---------------------------------------------------------------------

def test_golden_invoice_passes_the_gate_completely(golden, cfg):
    result = validate_invoice(golden, cfg)
    assert result.reconciled is True
    assert result.sequence_ok is True
    assert result.accepted_count == 17
    assert result.rejected_count == 0
    assert all(i.verified_by == ["arithmetic"] for i in golden.items)


def test_a_corrupted_row_lands_in_review_not_in_the_accepted_set(golden, cfg):
    """Phase 3's acceptance criterion: break one number, and only that row is lost."""
    invoice = copy.deepcopy(golden)
    victim = invoice.items[5]
    assert victim.item_no == "006"
    victim.total_inr = 99999.99          # was 12115.80; arithmetic no longer holds

    result = validate_invoice(invoice, cfg)

    assert victim.accepted is False
    assert any("Line arithmetic does not hold" in f for f in victim.failures)
    # And the invoice no longer reconciles, so nothing from it is silently trusted.
    assert result.reconciled is False
    assert result.accepted_count == 0


def test_row_without_quantity_is_not_accepted_on_appearance(cfg):
    """A rate that cannot be proven by arithmetic never enters the price book."""
    item = _row(part_code="VYC-00189B", part_name_en="ROLLER",
                quantity=None, rate_inr=403.86, total_inr=12115.80)
    validate_row(item, cfg)
    assert item.accepted is False
    assert any("cannot be proven" in f for f in item.failures)


def test_row_with_no_part_code_is_rejected_with_a_clear_reason(cfg):
    item = _row(part_code=None, part_name_en="Melt filter",
                quantity=20, rate_inr=9062.00, total_inr=181240.00)
    validate_row(item, cfg)
    assert item.accepted is False
    assert any("No part code" in f for f in item.failures)


def test_clean_row_is_accepted_and_marked_arithmetic(cfg):
    item = _row(part_code="VYC-00189B", part_name_en="CONCHOID ROLLER",
                quantity=30, rate_inr=403.86, total_inr=12115.80)
    validate_row(item, cfg)
    assert item.accepted is True
    assert item.verified_by == ["arithmetic"]
    assert item.failures == []


def test_item_number_gap_is_caught_even_when_every_read_row_is_perfect(golden, cfg):
    """A lost row leaves no trace except a hole in the numbering."""
    invoice = copy.deepcopy(golden)
    removed = invoice.items.pop(7)        # item 008
    assert removed.item_no == "008"

    result = validate_invoice(invoice, cfg)
    assert result.sequence_ok is False
    assert any("missing" in p and "8" in p for p in result.problems)


def test_strict_policy_rejects_rows_from_an_unreconciled_invoice(golden, cfg):
    invoice = copy.deepcopy(golden)
    invoice.header.basic_price_inr = 999999.99   # will not reconcile

    strict = Config.load()
    strict.settings["validation"]["unreconciled_invoice_policy"] = "strict"
    result = validate_invoice(invoice, strict)

    assert result.reconciled is False
    assert result.accepted_count == 0
    assert all(
        any("invoice as a whole" in f for f in i.failures) for i in invoice.items
    )


def test_attributed_policy_keeps_self_proven_rows_only_on_a_shortfall(golden, cfg):
    invoice = copy.deepcopy(golden)
    invoice.items[0].total_inr = None            # one row becomes unreadable
    invoice.items[0].rate_inr = None

    attributed = Config.load()
    attributed.settings["validation"]["unreconciled_invoice_policy"] = "attributed"
    result = validate_invoice(invoice, attributed)

    assert result.reconciled is False
    assert result.accepted_count == 16           # the other rows survive
    assert all(
        any("did not reconcile" in fl for fl in i.flags)
        for i in invoice.items
        if i.accepted
    )


def test_attributed_policy_still_rejects_everything_on_a_surplus(golden, cfg):
    """A surplus means double-counting, which no rejected row can explain."""
    invoice = copy.deepcopy(golden)
    invoice.header.basic_price_inr = 1000.00     # rows sum to far MORE than the target

    attributed = Config.load()
    attributed.settings["validation"]["unreconciled_invoice_policy"] = "attributed"
    result = validate_invoice(invoice, attributed)

    assert result.accepted_count == 0


def test_non_jaiko_invoice_contributes_nothing(cfg):
    path = INVOICES / "JPEPL_04_Proforma Invoice_CHEMPACK.pdf"
    if not path.exists():
        pytest.skip("non-JAIKO sample not present")
    invoice = extract_invoice(str(path), cfg)
    result = validate_invoice(invoice, cfg)
    assert result.accepted_count == 0


# --- the parts master --------------------------------------------------------------

def _accepted(code, date, ref, rate, name="CONCHOID ROLLER", machine="SL-62"):
    item = _row(part_code=code, invoice_date=date, invoice_ref=ref,
                part_name_en=name, machine_type=machine,
                quantity=10, rate_inr=rate, total_inr=rate * 10)
    item.accepted = True
    item.verified_by = ["arithmetic"]
    return item


def test_part_across_several_invoices_becomes_one_record_with_full_history(cfg):
    items = [
        _accepted("VYC-00189B", "2023-04-18", "JI/CP/2324/001/Rev", 392.00),
        _accepted("VYC-00189B", "2026-02-18", "JI/CP/2526/033", 403.86),
        _accepted("VYC-00189B", "2025-02-25", "JI/CP/2425/45-Rev", 400.10),
    ]
    master = build_master(items, cfg)

    assert len(master.parts) == 1
    part = master.parts[0]
    assert part["part_code"] == "VYC-00189B"
    # Current = the most recent DATE, not the highest rate nor the last processed.
    assert part["current_rate_inr"] == pytest.approx(403.86)
    assert part["current_rate_date"] == "2026-02-18"
    assert [h["date"] for h in part["rate_history"]] == [
        "2023-04-18", "2025-02-25", "2026-02-18",
    ]


def test_rerunning_does_not_duplicate_history(cfg):
    items = [
        _accepted("VYC-00189B", "2023-04-18", "JI/CP/2324/001/Rev", 392.00),
        _accepted("VYC-00189B", "2026-02-18", "JI/CP/2526/033", 403.86),
    ]
    first = build_master(items, cfg)
    second = build_master(items, cfg, existing_parts=first.parts)

    assert len(second.parts) == 1
    assert len(second.parts[0]["rate_history"]) == 2
    assert second.parts[0] == first.parts[0]


def test_same_code_with_conflicting_names_is_flagged(cfg):
    """The real case: VYC-00478B is a CONCHOID ROLLER on one invoice and a
    SHUTTLE ROLLER on another. A machine cannot choose; it goes to a human."""
    items = [
        _accepted("VYC-00478B", "2026-02-18", "JI/CP/2526/033", 243.09,
                  name="ALPHA CONCHOID ROLLER DRIVE 4"),
        _accepted("VYC-00478B", "2026-03-25", "JI/CP/2526/041", 250.00,
                  name="ALPHA SHUTTLE ROLLER"),
    ]
    master = build_master(items, cfg)

    assert len(master.conflicts) == 1
    conflict = master.conflicts[0]
    assert conflict.part_code == "VYC-00478B"
    assert "mislabelled at source" in conflict.reason
    assert "JI/CP/2526/033" in conflict.reason and "JI/CP/2526/041" in conflict.reason


def test_matching_names_do_not_raise_a_conflict(cfg):
    items = [
        _accepted("VYC-00189B", "2026-02-18", "JI/CP/2526/033", 403.86,
                  name="CONCHOID ROLLER 8"),
        _accepted("VYC-00189B", "2026-03-25", "JI/CP/2526/041", 410.00,
                  name="CONCHOID ROLLER 8 compl"),
    ]
    assert build_master(items, cfg).conflicts == []


def test_same_code_twice_in_one_invoice_is_not_lost(cfg):
    """Rows are keyed by (invoice_ref, item_no); a repeated code is legitimate."""
    a = _accepted("Z4C-03956A", "2026-02-18", "JI/CP/2526/033", 100.00)
    a.item_no = "004"
    b = _accepted("Z4C-03956A", "2026-02-18", "JI/CP/2526/033", 100.00)
    b.item_no = "011"
    assert a.row_key != b.row_key

    master = build_master([a, b], cfg)
    assert len(master.parts) == 1
    assert len(master.parts[0]["rate_history"]) == 1   # same date+ref = one reading


# --- the batch runner ---------------------------------------------------------------

def test_full_run_is_resumable_and_idempotent(tmp_path, cfg):
    if not INVOICES.exists():
        pytest.skip("invoice folder not present")

    run_cfg = Config.load()
    out = tmp_path / "out"
    run_cfg.settings["output"] = {
        "parts_json": str(out / "parts.json"),
        "review_csv": str(out / "review.csv"),
        "run_report": str(out / "run_report.txt"),
        "processed_log": str(out / ".processed.json"),
        "images_dir": str(out / "images"),
    }

    first = run_folder(INVOICES, run_cfg, resume=True)
    parts_first = json.loads((out / "parts.json").read_text(encoding="utf-8"))
    with (out / "review.csv").open(encoding="utf-8-sig") as fh:
        review_first = list(csv.DictReader(fh))

    assert first.files_processed > 0
    assert first.parts_written > 0
    assert len(review_first) == first.rows_to_review

    second = run_folder(INVOICES, run_cfg, resume=True)
    parts_second = json.loads((out / "parts.json").read_text(encoding="utf-8"))
    with (out / "review.csv").open(encoding="utf-8-sig") as fh:
        review_second = list(csv.DictReader(fh))

    # Everything was already done, and nothing changed or duplicated.
    assert second.files_processed == 0
    assert second.files_skipped_already_done == first.files_processed
    assert parts_second["parts"] == parts_first["parts"]
    assert review_second == review_first, "review.csv must survive a resumed run"


def test_review_csv_has_the_contracted_columns(tmp_path, cfg):
    if not GOLDEN.exists():
        pytest.skip("golden PDF not present")
    run_cfg = Config.load()
    out = tmp_path / "out"
    run_cfg.settings["output"] = {
        "parts_json": str(out / "parts.json"),
        "review_csv": str(out / "review.csv"),
        "run_report": str(out / "run_report.txt"),
        "processed_log": str(out / ".processed.json"),
        "images_dir": str(out / "images"),
    }
    single = tmp_path / "one"
    single.mkdir()
    (single / GOLDEN.name).write_bytes(GOLDEN.read_bytes())

    run_folder(single, run_cfg, resume=False)
    with (out / "review.csv").open(encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        header = next(reader)
    assert header == [
        "source_file", "invoice_ref", "item_no", "part_code",
        "reason", "layer1_read", "layer2_read",
    ]


def test_content_hash_recognises_a_renamed_file(tmp_path):
    if not GOLDEN.exists():
        pytest.skip("golden PDF not present")
    a = tmp_path / "original.pdf"
    b = tmp_path / "renamed copy.pdf"
    a.write_bytes(GOLDEN.read_bytes())
    b.write_bytes(GOLDEN.read_bytes())
    assert file_hash(a) == file_hash(b)


def test_every_review_row_carries_a_reason(tmp_path):
    if not INVOICES.exists():
        pytest.skip("invoice folder not present")
    run_cfg = Config.load()
    out = tmp_path / "out"
    run_cfg.settings["output"] = {
        "parts_json": str(out / "parts.json"),
        "review_csv": str(out / "review.csv"),
        "run_report": str(out / "run_report.txt"),
        "processed_log": str(out / ".processed.json"),
        "images_dir": str(out / "images"),
    }
    run_folder(INVOICES, run_cfg, resume=False)
    with (out / "review.csv").open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))

    assert rows
    for row in rows:
        assert row["reason"].strip(), f"review row without a reason: {row}"
        assert row["source_file"].strip()
