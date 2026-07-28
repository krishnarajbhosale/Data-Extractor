#!/usr/bin/env python3
"""JAIKO invoice extractor - command line entry point.

Point it at a folder of proforma-invoice PDFs and it writes a verified parts price book
plus a review list of anything a human must check.

    run.py "Proforma invoices"          extract a whole folder
    run.py --file one.pdf --dump        read a single PDF and print what Layer 1 saw
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from extractor import __version__
from extractor.batch import run_folder
from extractor.config import Config
from extractor.pipeline import extract_invoice
from extractor.vision import make_layer2_runner, read_scanned_annexure


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jaiko-extractor",
        description=(
            "Extract a verified parts price book (parts.json) from a folder of JAIKO "
            "proforma-invoice PDFs. Runs fully offline."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Outputs:\n"
            "  output/parts.json      the verified price book (the deliverable)\n"
            "  output/review.csv      rows a human must check, each with a reason\n"
            "  output/run_report.txt  processed / accepted / flagged / skipped counts\n"
        ),
    )
    parser.add_argument(
        "folder",
        nargs="?",
        help="Folder containing the invoice PDFs.",
    )
    parser.add_argument(
        "--file",
        metavar="PDF",
        help="Read a single PDF instead of a folder.",
    )
    parser.add_argument(
        "--dump",
        action="store_true",
        help="Print the Layer-1 read as JSON instead of writing the output files.",
    )
    parser.add_argument(
        "--no-resume",
        action="store_true",
        help="Reprocess every file, ignoring the record of what was already done.",
    )
    parser.add_argument(
        "--policy",
        choices=["strict", "attributed"],
        help=(
            "How to treat an invoice whose rows do not sum to its page-1 total. "
            "strict (default) accepts nothing from it; attributed keeps rows that pass "
            "their own arithmetic when the shortfall is explained by rejected rows."
        ),
    )
    parser.add_argument(
        "--no-layer2",
        action="store_true",
        help="Skip the optional Ollama vision second read even if it is available.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"jaiko-extractor {__version__}",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.folder and not args.file:
        parser.print_help()
        return 0

    cfg = Config.load()
    if args.policy:
        cfg.settings.setdefault("validation", {})["unreconciled_invoice_policy"] = args.policy

    if args.file:
        invoice = extract_invoice(args.file, cfg)
        if args.dump:
            json.dump(invoice.to_dict(), sys.stdout, ensure_ascii=False, indent=2)
            sys.stdout.write("\n")
        else:
            print(
                f"{invoice.header.invoice_ref or '(no ref)'}  "
                f"{invoice.header.invoice_date or '(no date)'}  "
                f"{len(invoice.items)} line item(s)"
            )
        return 0

    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"Not a folder: {folder}", file=sys.stderr)
        return 2

    layer2 = None
    scanned_reader = None
    if not args.no_layer2:
        layer2 = make_layer2_runner(cfg)
        if layer2.available:
            print(f"Layer 2: {layer2.note}")
            scanned_cfg = cfg.settings.get("ollama", {}).get("scanned_pages", {}) or {}
            if scanned_cfg.get("enabled", True):
                scanned_reader = lambda path, invoice: read_scanned_annexure(
                    path, invoice, cfg
                )
        else:
            print(f"Layer 2 unavailable: {layer2.note}")

    stats = run_folder(
        folder,
        cfg,
        resume=not args.no_resume,
        progress=lambda msg: print(msg),
        layer2=layer2,
        scanned_reader=scanned_reader,
    )
    if layer2 is None:
        stats.layer2_note = "disabled with --no-layer2"

    out = cfg.settings.get("output", {})
    print()
    print(f"  files processed        {stats.files_processed}")
    print(f"  rows read              {stats.rows_read}")
    print(f"  accepted -> parts.json {stats.rows_accepted}")
    print(f"  sent to review.csv     {stats.rows_to_review}")
    print(f"  unique parts           {stats.parts_written}")
    print()
    print(f"  {out.get('parts_json')}")
    print(f"  {out.get('review_csv')}")
    print(f"  {out.get('run_report')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
