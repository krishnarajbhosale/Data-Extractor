# JAIKO Invoice Extractor

Turns a folder of JAIKO Industries proforma-invoice PDFs into a verified parts price
book (`parts.json`), plus a list of everything a human needs to check (`review.csv`).

Runs entirely offline. No cloud, no external APIs, no telemetry.

---

## Running it

Put the PDFs in a folder and point the tool at it:

```
jaiko-extractor.exe "C:\path\to\Proforma invoices"
```

It writes three files into `output\`:

| File | What it is |
|---|---|
| `parts.json` | The price book. One record per unique part. **The deliverable.** |
| `review.csv` | Every row that could not be proven, each with the reason why. |
| `run_report.txt` | Counts: processed, accepted, flagged, skipped. |

Runs are **resumable**. Stop it at any time and run it again; it picks up where it left
off. Files are tracked by content, so renaming a PDF does not cause it to be processed
twice. Re-running never duplicates price history.

Useful switches:

```
--no-resume      reprocess everything from scratch
--policy strict|attributed    how to treat invoices that do not reconcile (see below)
--no-layer2      skip the optional vision second read
--file x.pdf --dump           read one PDF and print what Layer 1 saw
```

---

## How accuracy is enforced

**Layer 1 — the deterministic gate. Always on. This is the real verifier.**
Reads the PDF text with `pdfplumber` and then *proves* every value:

- `rate × quantity == total` for every row
- all line totals sum to the page-1 **Basic Ex-Works** figure
- item numbering has no gaps (a gap means a row was lost)
- completeness: part code present and plausible, required fields non-empty

Nothing reaches `parts.json` without passing all of it. There is no "best guess"
fallback into the trusted output.

**Layer 2 — an independent second read. Optional, local, targeted.**
For borderline rows only, a local Ollama vision model re-reads the row from the page
*image* — a genuinely different method from parsing the text layer. The two reads are
compared field by field, and the vision read is held to the same arithmetic proof.
Agree → the row gains corroboration. Disagree → the row goes to review showing both.

Layer 2 can never introduce a number of its own into the output. It can only confirm,
or withhold confirmation. If Ollama is not installed the tool runs Layer 1 only and
says so in the report.

### How accurate is it, honestly

On clean digital PDFs, Layer 1 accepts the large majority of rows correctly on the first
pass. Layers 1 and 2 together drive the chance of a wrong price *silently* entering
`parts.json` to near zero. Because the final file is small — one row per part, a few
hundred rows — it can be signed off completely by eye, and that one-time human sign-off
is what makes the shipped price book fully trusted.

This tool is **not** "100% automatically accurate", and nothing here claims it is. What
it guarantees is that a number you cannot trust ends up in `review.csv` rather than
quietly in your price book.

---

## Reading `review.csv`

Columns: `source_file, invoice_ref, item_no, part_code, reason, layer1_read, layer2_read`

Every row carries a plain-English `reason`. The common ones:

| Reason | What to do |
|---|---|
| *Line arithmetic does not hold* | Check the invoice: rate × qty genuinely does not equal the printed total. |
| *Two rows appear printed over each other* | Two rows overlap in the PDF's text layer. Read those rows off the PDF by eye. |
| *Two rows appear merged into one* | Same problem, different signature. Read by eye. |
| *No part code on this row* | The invoice has no part-number column. Decide whether the part belongs in the book. |
| *No quantity, so rate × quantity cannot be proven* | That layout has no quantity column, so the rate cannot be proved. Confirm manually. |
| *Rejected because the invoice as a whole could not be proven complete* | Some other row in that invoice failed, so nothing from it is auto-trusted. See `--policy` below. |
| *Catalogue conflict* | The same part code carries different names on two invoices. One is mislabelled at source — pick the right name. |
| *No annexure rows could be read* | Page 2 is a scanned image with no text, and Layer 2 was unavailable. Enter those parts by hand. |
| *Vision reads … did not agree with each other* | The scan was read at two resolutions and they differed. The figures may still be right; check the row against the PDF. |
| *Part code … could not be corroborated* | A code read from a scan that no text invoice contains. The message names the closest known code and how many characters differ — usually a yes/no check. |
| *Part code … differ only by characters this model is known to confuse* | Letter O vs digit 0 in a scanned code. Confirm which is printed before this becomes a new part. |

### The `--policy` switch

Some invoices contain a row that cannot be read at all. What should happen to the *other*
rows in that invoice?

- **`strict`** (default) — nothing from that invoice is accepted. Without the
  grand-total proof, a row that merely looks self-consistent is not proven.
- **`attributed`** — rows that pass their own `rate × qty = total` are accepted,
  but only when the shortfall is fully explained by rows that were themselves
  rejected (a shortfall, never a surplus). Those rows are marked for a second read.

`strict` is safer and keeps far less. `attributed` keeps far more and rests on the
assumption that the missing value is entirely accounted for by the rejected rows.

---

## Optional: enabling Layer 2

One-time setup, entirely offline afterwards:

1. Install [Ollama](https://ollama.com).
2. Pull a vision model: `ollama pull qwen2.5vl:7b`
3. Run the extractor as normal — it detects Ollama automatically.

To change the model or switch it off, edit `config/settings.yaml` (`ollama.model`,
`ollama.mode: auto | on | off`).

### What Layer 2 is used for

Two distinct jobs, and they are not equally strong:

**a) Second-reading borderline rows** (files that DO have text). Layer 1 read the row
from text; the model re-reads it from the image; the two are compared. Two independent
witnesses. This is the strong case.

**b) Reading scanned annexures** (files with no text layer — ~20% of this archive).
There is no text read to compare against, so vision is the *only* witness. Three things
stand in for the missing second opinion:

- the page is read **twice at different resolutions** (150 and 200 dpi), and the reads
  must agree — different resolutions genuinely fail differently, whereas repeating the
  same image at temperature 0 just repeats the same mistake;
- every row faces the **identical Layer-1 gate** — `rate × qty = total`, plus
  reconciliation against the page-1 Basic Ex-Works figure, which is real text the model
  never touched;
- the **part code is cross-checked** against codes already established from text-based
  invoices.

That last guard exists because the arithmetic gate proves the *money* on a row and
nothing about its *identity*. Measured here: at 100 dpi the model read `Z4O-03605`
(letter O) as `Z40-03605` (digit zero). That misread satisfies every arithmetic check
and every plausibility pattern, and would have entered the price book as a brand-new
part — quietly splitting one part's history in two.

Clean text-based files are **never** sent to vision.

### Speed

Vision speed depends entirely on whether Ollama has a GPU. Check with
`curl http://localhost:11434/api/ps` — if `size_vram` is 0, the model is on CPU.

Measured on a CPU-only machine (`qwen2.5vl:7b`, 6.2 GB in system RAM), one annexure page:

| Resolution | Time | Accuracy |
|---|---|---|
| 100 dpi | ~105 s | **rate misread** (175.00 for 475.00) — rejected by the gate |
| 150 dpi | ~220–440 s | numbers correct |
| 200 dpi | ~360–620 s | numbers correct |
| 300 dpi | exceeds 900 s | — |

Full measured run over the 7 scanned files in this archive (26 rows, two passes each):
**79 minutes, averaging ~680 s per file.** All 7 reconciled exactly.

Budget roughly **10 minutes per scanned page on CPU**, and seconds on a GPU — the
difference is entirely whether Ollama has one. Only scanned pages pay this cost;
text-based files never touch the model.

Two settings matter if you change the model:

- `ollama.scanned_pages.num_ctx` — Ollama defaults to a 4096-token context, which a
  single page image already overruns (`request (4285 tokens) exceeds the available
  context size`). It is set to 16384 here.
- `templates.yaml → vision.page_prompt` — naming the header rows explicitly is worth
  more than resolution. Without it the model transcribed the Russian *header* row into
  the data fields and took five times longer.

---

## Teaching it a new invoice layout

Column knowledge lives in `config/templates.yaml`, thresholds in
`config/settings.yaml`. A new layout is normally a **config edit, not a code change**:
add the new column heading to the right role under `column_roles`.

Columns are matched by label, never by position — in this archive the quantity column
appears at index 2, 4 and 6 depending on the year, and some layouts drop columns
entirely.

---

## Known characteristics of this archive

Found while building against the real files, and worth knowing:

- **Part codes contain Cyrillic look-alike letters.** `VYC-00245С` can carry a Cyrillic
  `С` that is pixel-identical to Latin `C`. Codes are normalised to Latin for identity
  (the raw form is kept for audit), otherwise one part would split into two half-histories.
- **Two "basic" figures on page 1.** `AS PER ANNEXURE` is the annexure sum;
  `FINAL BASIC EX-WORKS ANKLESHWAR PRICE` is 3% higher because packing is added. The
  annexure is reconciled against the *pre-packing* figure.
- **~20% of files have a scanned annexure** with no text layer. Layer 1 cannot read
  those; they are reported, not silently skipped.
- **Some invoices are internally inconsistent.** In `JI/CP/2425/009`, page 1's own
  arithmetic is off by ₹60. The annexure still reconciles, so the part prices are fine.
- **One invoice is from a different company** (J P Extrusiontech). It is detected by
  beneficiary name and excluded from the master.

---

## Building the executable

```
pip install -r requirements.txt
pyinstaller build/extractor.spec --clean
```

Produces `dist/jaiko-extractor.exe`. The config files are bundled inside it.

## Running the tests

```
pip install -r requirements.txt
pytest tests/ -q
```

The test suite pins the golden invoice `JI/CP/2526/033` row by row, plus every
real-world trap found in the archive. If a test fails, the extractor changed its reading
of a known-correct invoice — that is a defect, not a fixture to update.
