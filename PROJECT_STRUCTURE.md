# JAIKO Invoice Extractor — Project Structure (Project 1, standalone)

A single, self-contained, **offline** tool the client runs on their own machine.

**In:** a folder of JAIKO proforma-invoice PDFs.
**Out:** `parts.json` (a verified parts price book) + `review.csv` (anything a human must check).
**Form:** one double-click **executable** — no Python install, no internet.

This project has ONE job: turn historical invoices into a clean, trustworthy
`parts.json`. Whatever imports that JSON later is a separate project. The JSON schema is
the only contract between them.

---

## Accuracy design — two layers

**Layer 1 — the deterministic gate (always on, the real verifier).**
Reads the PDF text with `pdfplumber`, then proves every value with arithmetic and
completeness checks. This is exact and auditable — nothing here can hallucinate.

**Layer 2 — independent second-read (optional, targeted).**
For *borderline* rows only, an offline Ollama vision model re-reads the same row from the
page **image** — a completely different method. The two reads are compared field by
field. Agree → high confidence. Disagree → review. Layer 2 never judges numbers on its
own; it is a second witness, and arithmetic still runs on its read too.

**The guarantees that follow:**
- **Zero silent errors.** A part reaches `parts.json` only if it passes Layer 1. No
  "best guess" ever enters the trusted output.
- **Independent corroboration** on the rows most likely to be misread.
- **Human-verifiable end product.** `parts.json` is one row per unique part (a few
  hundred rows) — small enough to sign off 100% by eye. That final sign-off is what makes
  the shipped price book fully trusted.

Layer 2 needs Ollama installed locally (one-time, offline). If it isn't present, the tool
runs Layer 1 only and records that the second-read was unavailable — it never breaks.

---

## Folder tree

```
jaiko-extractor/
├── README.md                  # what it does, how to run, how to build the .exe
├── requirements.txt           # pdfplumber, python-dateutil, requests, pyyaml (dev only)
├── SCHEMA.md                  # the parts.json contract — the bridge to the other app
├── .gitignore
│
├── run.py                     # CLI entry: point at a folder -> parts.json + review.csv
│
├── config/
│   ├── templates.yaml         # KNOWN column-label synonyms, ref patterns, date formats
│   │                          #   (edit to teach a new layout — no code change)
│   └── settings.yaml          # tolerances, audit-sample %, Ollama on/off + model name
│
├── extractor/                 # ── the engine (pure Python) ──
│   ├── __init__.py
│   ├── header.py              # page-1 regex: ref, date, customer, GSTIN
│   ├── company_guard.py       # is this JAIKO? (ref prefix + GSTIN) -> flag non-JAIKO
│   ├── templates.py           # detect layout variant, map columns using config
│   ├── tables.py              # pdfplumber table extraction + multi-page annexure merge
│   ├── bilingual.py           # split English / Russian names by Cyrillic detection
│   ├── validate.py            # LAYER 1 GATE: arithmetic + completeness + grand-total
│   ├── vision.py             # LAYER 2: Ollama vision second-read of borderline rows
│   ├── reconcile.py          # compare Layer-1 vs Layer-2 reads field by field
│   ├── master.py             # dedupe by part_code, latest rate, rate_history, incremental
│   └── images.py             # OPTIONAL: pull the part image from the image column
│
├── output/                    # generated (gitignored)
│   ├── parts.json             # verified parts master  ← the deliverable
│   ├── review.csv             # flagged rows + reason   ← human clears these
│   └── run_report.txt         # counts: processed / accepted / second-read / flagged
│
├── tests/
│   ├── test_golden.py         # regression: one known invoice must reproduce exactly
│   └── fixtures/              # expected output for the golden invoice(s)
│
└── build/
    └── extractor.spec         # PyInstaller spec -> single self-contained executable
```

---

## Data flow (one run)

1. `run.py <folder>` walks every PDF. Resumable via a content-hash log — re-runs skip
   files already done and never duplicate.
2. `header.py` reads ref/date/customer; `company_guard.py` confirms JAIKO (others logged
   and skipped, never blended in).
3. `templates.py` picks the layout + column map; `tables.py` extracts and merges
   multi-page annexures; `bilingual.py` splits EN/RU names.
4. **Layer 1** (`validate.py`) runs the gate on every row. Pass → accepted. Fail →
   `review.csv` with a reason. Nothing failing proceeds.
5. **Layer 2** (`vision.py` + `reconcile.py`) re-reads only the borderline rows (low-
   confidence fields, plus a small random audit sample) from the page image and compares.
   Agree → accepted. Disagree → `review.csv` showing both reads.
6. `master.py` collapses accepted rows into one record per unique part — **latest** rate
   becomes `current_rate_inr`, older ones become `rate_history`. Re-runs merge
   incrementally (only new/changed parts move). A part whose name suddenly differs across
   invoices for the same code is flagged (catalogue-consistency check).
7. Writes `parts.json`, `review.csv`, `run_report.txt`.

---

## Output contract — `parts.json`

One object per unique part. This is the only thing the other project depends on.

```json
{
  "part_code": "VYC-00189B",
  "part_name_en": "Conchoid Roller 8\"",
  "part_name_ru": "Ведущий ролик челнока",
  "machine_type": "SL-62",
  "current_rate_inr": 403.76,
  "current_rate_date": "2025-02-25",
  "image": "images/vyc-00189b.png",
  "verified_by": ["arithmetic", "vision_second_read"],
  "rate_history": [
    { "date": "2023-04-18", "rate": 392.00, "ref": "JI/CP/2324/001/Rev" },
    { "date": "2025-02-25", "rate": 403.76, "ref": "JI/CP/2425/45-Rev" }
  ]
}
```

`review.csv` columns: `source_file, invoice_ref, item_no, part_code, reason, layer1_read, layer2_read`.

---

## What ships to the client

- The single executable (PyInstaller, from `build/extractor.spec`).
- A short README: drop PDFs in a folder, run the exe, get `parts.json` + `review.csv`.
- Optional: install Ollama once + pull the vision model, to enable Layer 2. Everything
  stays offline.
