"""LAYER 2 - an optional, local, independent second read of borderline rows.

A borderline row is re-read from the rendered page IMAGE by an Ollama vision model. That
is a genuinely different method from parsing the text layer, so the two reads fail in
different ways - which is the whole point of asking twice.

Three rules this module must never break:
  1. It is optional. If Ollama is not running, the tool degrades to Layer 1 and says so.
  2. It never judges a number. It produces a read; reconcile.py does the comparison and
     the arithmetic.
  3. It never puts a value of its own into parts.json. It can only corroborate or
     withhold corroboration.
"""

from __future__ import annotations

import base64
import io
import json
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any

import requests

from .config import Config
from .models import ExtractedInvoice, LineItem
from .reconcile import apply_comparison, compare_reads

# The model is asked for exactly this shape and nothing else.
_PROMPT = """You are reading one row of a printed parts table from an invoice.

Report ONLY what is printed on the row for item number {item_no}. Do not calculate
anything. Do not infer or correct anything. If a value is not clearly legible, use null.

Reply with a single JSON object and no other text:
{{"item_no": "<string>", "part_code": "<string or null>", "quantity": <number or null>,
"rate_inr": <number or null>, "total_inr": <number or null>}}"""

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)

# Reading a whole scanned annexure page. Used only where there is no text layer at all.
_PAGE_PROMPT = """This image is one page of a parts annexure from an invoice.

Transcribe EVERY data row of the table. Copy exactly what is printed. Do not calculate,
infer, correct or complete anything. If a value is not clearly legible, use null.

Rules:
- Ignore the header rows and any "Total" row at the bottom.
- Strip currency symbols and thousands separators from numbers: write 47500.00, not
  the printed form.
- The name cell holds an English name and a Russian name. Put them in separate fields.
- Copy the part number character by character. Letter O and digit 0 are different
  characters; reproduce whichever is printed.

Reply with a single JSON object and no other text:
{"rows": [{"item_no": "<string>", "part_code": "<string or null>",
"name_en": "<string>", "name_ru": "<string>", "machine_type": "<string or null>",
"delivery_week": "<string or null>", "quantity": <number or null>,
"rate_inr": <number or null>, "total_inr": <number or null>}]}"""


@dataclass
class Layer2Runner:
    """Callable used by the batch runner. Safe to call when Ollama is absent."""

    cfg: Config
    available: bool
    note: str

    def __call__(self, items: list[LineItem], cfg: Config) -> dict[str, int]:
        if not self.available:
            return {"checked": 0, "agreed": 0, "disagreed": 0}
        return second_read_rows(items, cfg)


def _ollama_cfg(cfg: Config) -> dict[str, Any]:
    return cfg.settings.get("ollama", {}) or {}


def probe_ollama(cfg: Config) -> tuple[bool, str]:
    """Is a local Ollama reachable, with the configured model present?"""
    conf = _ollama_cfg(cfg)
    mode = str(conf.get("mode", "auto")).lower()
    if mode == "off":
        return False, "Layer 2 is switched off in config/settings.yaml."

    host = conf.get("host", "http://127.0.0.1:11434").rstrip("/")
    model = conf.get("model", "")
    try:
        response = requests.get(f"{host}/api/tags", timeout=5)
        response.raise_for_status()
        tags = response.json().get("models", [])
    except (requests.RequestException, ValueError) as exc:
        if mode == "on":
            return False, f"Layer 2 was required but Ollama is unreachable at {host}: {exc}"
        return False, f"Ollama not reachable at {host}; ran Layer 1 only."

    names = {m.get("name", "") for m in tags}
    if model and not any(n == model or n.startswith(model + ":") for n in names):
        return False, (
            f"Ollama is running but the model {model!r} is not installed. "
            f"Run: ollama pull {model}"
        )
    return True, f"Ollama reachable at {host} with model {model!r}."


def make_layer2_runner(cfg: Config) -> Layer2Runner:
    available, note = probe_ollama(cfg)
    return Layer2Runner(cfg=cfg, available=available, note=note)


def is_borderline(item: LineItem, cfg: Config, rng: random.Random) -> bool:
    """Which rows deserve a second opinion.

    Per the accuracy contract: any row carrying a soft confidence flag, any row that
    failed the gate, plus a small random audit sample drawn even from clean rows so
    quality is measured continuously rather than assumed.
    """
    if item.failures:
        return True
    if item.flags:
        return True
    sample_pct = float(cfg.settings.get("audit", {}).get("sample_pct", 0.03))
    return rng.random() < sample_pct


def render_row_image(path: str, page_no: int, cfg: Config) -> bytes | None:
    """Render the page holding the row, as PNG bytes.

    The whole page is sent rather than a cropped strip: the model needs the column
    headers to know which figure is the rate and which is the total.
    """
    try:
        import pdfplumber
    except ImportError:
        return None

    dpi = int(_ollama_cfg(cfg).get("render_dpi", 200))
    try:
        with pdfplumber.open(path) as pdf:
            if page_no < 1 or page_no > len(pdf.pages):
                return None
            image = pdf.pages[page_no - 1].to_image(resolution=dpi)
            buffer = io.BytesIO()
            image.original.save(buffer, format="PNG")
            return buffer.getvalue()
    except Exception:  # noqa: BLE001 - a render failure must not break the run
        return None


def ask_vision(image_png: bytes, item: LineItem, cfg: Config) -> dict[str, Any] | None:
    """Send one row's page image to Ollama and parse its JSON reply."""
    conf = _ollama_cfg(cfg)
    host = conf.get("host", "http://127.0.0.1:11434").rstrip("/")
    payload = {
        "model": conf.get("model", "llama3.2-vision"),
        "prompt": _PROMPT.format(item_no=item.item_no or "?"),
        "images": [base64.b64encode(image_png).decode("ascii")],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
    }
    try:
        response = requests.post(
            f"{host}/api/generate",
            json=payload,
            timeout=int(conf.get("timeout_seconds", 120)),
        )
        response.raise_for_status()
        text = response.json().get("response", "")
    except (requests.RequestException, ValueError):
        return None

    match = _JSON_RE.search(text or "")
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def second_read_rows(items: list[LineItem], cfg: Config) -> dict[str, int]:
    """Run the second read over the borderline subset of one invoice's rows."""
    seed = cfg.settings.get("audit", {}).get("seed")
    rng = random.Random(seed)

    counts = {"checked": 0, "agreed": 0, "disagreed": 0}

    for item in items:
        if not is_borderline(item, cfg, rng):
            continue
        # A row already rejected for a structural fault cannot be rescued by a second
        # read, and asking wastes a model call.
        if item.failures and not item.accepted:
            continue

        image = render_row_image(_source_path(item), item.page, cfg)
        if image is None:
            continue

        vision = ask_vision(image, item, cfg)
        if vision is None:
            continue

        counts["checked"] += 1
        comparison = compare_reads(item, _coerce(vision), cfg)
        apply_comparison(item, comparison, json.dumps(vision, ensure_ascii=False))

        if comparison.agreed:
            counts["agreed"] += 1
        else:
            counts["disagreed"] += 1

    return counts


# --------------------------------------------------------------- scanned annexures


@dataclass
class ScannedReadResult:
    items: list[LineItem]
    pages_read: list[int]
    raw_passes: list[dict[str, Any]]
    seconds: float
    note: str = ""
    # (page, dpi, seconds) for each model call, so the cost of the vision path is
    # visible per page rather than only as a total.
    pass_timings: list[tuple[int, int, float]] = field(default_factory=list)


def find_scanned_pages(path: str, cfg: Config, min_chars: int = 40) -> list[int]:
    """Pages that carry an image but effectively no text - i.e. a scanned annexure.

    Page 1 is excluded: it is the text-bearing cover page that supplies the reference,
    the date and the Basic Ex-Works figure the vision rows will be reconciled against.
    """
    try:
        import pdfplumber
    except ImportError:
        return []

    scanned: list[int] = []
    try:
        with pdfplumber.open(path) as pdf:
            for page_no, page in enumerate(pdf.pages, start=1):
                if page_no == 1:
                    continue
                text = (page.extract_text() or "").strip()
                if len(text) < min_chars and page.images:
                    scanned.append(page_no)
    except Exception:  # noqa: BLE001
        return []
    return scanned


def _render_page(path: str, page_no: int, dpi: int) -> bytes | None:
    try:
        import pdfplumber
    except ImportError:
        return None
    try:
        with pdfplumber.open(path) as pdf:
            if page_no < 1 or page_no > len(pdf.pages):
                return None
            image = pdf.pages[page_no - 1].to_image(resolution=dpi)
            buffer = io.BytesIO()
            image.original.save(buffer, format="PNG")
            return buffer.getvalue()
    except Exception:  # noqa: BLE001
        return None


def _ask_page(image_png: bytes, cfg: Config) -> tuple[dict[str, Any] | None, str]:
    """One full-page transcription request.

    Returns (parsed, error). The error string is never swallowed - an unusable read for
    a diagnosable reason (context too small, model missing, timeout) has to reach the
    run report, or a whole scanned invoice silently produces nothing.
    """
    conf = _ollama_cfg(cfg)
    scanned = conf.get("scanned_pages", {}) or {}
    host = conf.get("host", "http://localhost:11434").rstrip("/")

    options: dict[str, Any] = {"temperature": 0}
    if scanned.get("num_ctx"):
        options["num_ctx"] = int(scanned["num_ctx"])
    if scanned.get("num_predict"):
        options["num_predict"] = int(scanned["num_predict"])

    prompt = (cfg.templates.get("vision", {}) or {}).get("page_prompt") or _PAGE_PROMPT
    payload = {
        "model": conf.get("model", "qwen2.5vl:7b"),
        "prompt": prompt,
        "images": [base64.b64encode(image_png).decode("ascii")],
        "stream": False,
        "format": "json",
        "options": options,
    }
    try:
        response = requests.post(
            f"{host}/api/generate",
            json=payload,
            timeout=int(conf.get("timeout_seconds", 300)),
        )
    except requests.RequestException as exc:
        return None, f"request to Ollama failed: {exc}"

    if response.status_code != 200:
        return None, f"Ollama returned HTTP {response.status_code}: {response.text[:300]}"

    try:
        text = response.json().get("response", "")
    except ValueError as exc:
        return None, f"Ollama reply was not JSON: {exc}"

    match = _JSON_RE.search(text or "")
    if not match:
        return None, f"no JSON object in the model reply: {(text or '')[:200]!r}"
    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        return None, f"model reply was not valid JSON: {exc}"
    if not isinstance(parsed, dict):
        return None, "model reply was JSON but not an object"
    return parsed, ""


def _comparable(rows: list[dict[str, Any]]) -> str:
    """Canonical form of a read, for comparing two passes exactly."""
    norm = []
    for row in rows:
        norm.append(
            {
                "item_no": str(row.get("item_no") or "").strip(),
                "part_code": str(row.get("part_code") or "").strip().upper(),
                "quantity": _num(row.get("quantity")),
                "rate_inr": _num(row.get("rate_inr")),
                "total_inr": _num(row.get("total_inr")),
            }
        )
    norm.sort(key=lambda r: r["item_no"])
    return json.dumps(norm, sort_keys=True)


def _num(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    text = str(value).replace(",", "").replace("₹", "").strip()
    try:
        return round(float(text), 2)
    except ValueError:
        return None


def read_scanned_annexure(
    path: str, invoice: ExtractedInvoice, cfg: Config
) -> ScannedReadResult:
    """Read an image-only annexure with the vision model.

    There is no text read to compare against here, so this is a single witness. Two
    guards stand in for the missing second opinion:

      1. The read is taken more than once and the passes must agree exactly. A model
         that misreads a digit rarely misreads it identically twice at temperature 0.
      2. Every row then faces the SAME Layer-1 gate as a text row - rate x quantity =
         total, and the sum of all rows reconciled against the page-1 Basic Ex-Works
         figure, which is real text and was never touched by the model.

    Nothing here marks a row accepted. That remains validate_invoice's decision.
    """
    started = time.monotonic()
    conf = _ollama_cfg(cfg).get("scanned_pages", {}) or {}
    dpis = [int(d) for d in (conf.get("passes_dpi") or [150, 200])]

    pages = find_scanned_pages(path, cfg)
    if not pages:
        return ScannedReadResult([], [], [], time.monotonic() - started, "No scanned pages.")

    all_items: list[LineItem] = []
    raw_passes: list[dict[str, Any]] = []
    notes: list[str] = []

    timings: list[tuple[int, int, float]] = []

    for page_no in pages:
        reads: list[dict[str, Any]] = []
        errors: list[str] = []

        for dpi in dpis:
            image = _render_page(path, page_no, dpi)
            if image is None:
                errors.append(f"page {page_no} could not be rendered at {dpi} dpi")
                break
            call_started = time.monotonic()
            reply, error = _ask_page(image, cfg)
            timings.append((page_no, dpi, time.monotonic() - call_started))
            if reply is None:
                errors.append(f"at {dpi} dpi: {error}")
                break
            reply["_dpi"] = dpi
            reads.append(reply)

        raw_passes.extend(reads)

        if len(reads) < len(dpis):
            detail = f" Last error: {errors[-1]}" if errors else ""
            notes.append(
                f"Page {page_no}: the vision model did not return {len(dpis)} usable "
                f"reads, so nothing from this page can be corroborated.{detail}"
            )
            continue

        rows_sets = [r.get("rows") or [] for r in reads]
        signatures = {_comparable(rows) for rows in rows_sets}
        agreed = len(signatures) == 1
        if not agreed:
            notes.append(
                f"Page {page_no}: reads at {' and '.join(str(d) for d in dpis)} dpi "
                f"disagreed, so no figure on this page is corroborated."
            )

        known_codes = _known_part_codes(cfg)
        for index, row in enumerate(rows_sets[0]):
            item = _row_to_line_item(row, invoice, page_no)
            if not agreed:
                item.failures.append(
                    f"Vision reads of page {page_no} at different resolutions did not "
                    f"agree with each other, so this row was never corroborated."
                )
            _corroborate_names(item, rows_sets, index)
            _cross_check_part_code(item, known_codes)
            all_items.append(item)

    return ScannedReadResult(
        items=all_items,
        pages_read=pages,
        raw_passes=raw_passes,
        seconds=time.monotonic() - started,
        note=" ".join(notes),
        pass_timings=timings,
    )


def _corroborate_names(
    item: LineItem, rows_sets: list[list[dict[str, Any]]], index: int
) -> None:
    """Drop any name the two resolution passes did not read identically.

    Names are excluded from the agreement check that gates the FIGURES, because a
    garbled name must not block a price that both passes proved. But an uncorroborated
    name must not be published either: measured here, the Russian name came back as
    'ВВОДИМЫЙ НАЛЕГ' at 150 dpi and 'ВВОДНЫЙ ПАТРИК' at 200 dpi, and the truth is
    'ВВОДИМЫЙ ПАЛЕЦ' - neither read was right. Storing either would put invented text in
    the price book under the authority of a proven price.
    """
    for field_name, attr in (("name_en", "part_name_en"), ("name_ru", "part_name_ru")):
        seen = set()
        for rows in rows_sets:
            if index < len(rows):
                seen.add(str(rows[index].get(field_name) or "").strip())
        if len(seen) > 1:
            setattr(item, attr, "")
            item.flags.append(
                f"The {field_name} read differently at each resolution "
                f"({' / '.join(sorted(repr(s) for s in seen))}), so it was not kept. "
                f"The figures on this row were still corroborated."
            )

    item.name_raw = " ".join(
        x for x in (item.part_name_en, item.part_name_ru) if x
    )


def _known_part_codes(cfg: Config) -> set[str]:
    """Part codes already established from text-based invoices.

    These are the corroborating source for a vision-read code. Read from the existing
    parts.json if there is one; an empty set simply means nothing can be corroborated
    yet, and every vision code will be sent for confirmation.
    """
    path = cfg.settings.get("output", {}).get("parts_json", "output/parts.json")
    try:
        from .master import load_existing_parts

        return {
            str(p.get("part_code")).upper()
            for p in load_existing_parts(path)
            if p.get("part_code")
        }
    except Exception:  # noqa: BLE001 - absence of a master is not an error
        return set()


# Character pairs that look alike in print and that OCR/vision models interchange.
_CONFUSABLE_PAIRS = (("O", "0"), ("I", "1"), ("S", "5"), ("B", "8"), ("Z", "2"), ("G", "6"))


def _confusable_variants(code: str) -> set[str]:
    """Codes one confusable-character substitution away from this one.

    Substitutions are applied ONE POSITION AT A TIME. Replacing every occurrence at once
    turns 'Z40-03605' into 'Z4O-O36O5', which matches nothing - the real code differs in
    a single position only.
    """
    swap: dict[str, str] = {}
    for a, b in _CONFUSABLE_PAIRS:
        swap[a] = b
        swap[b] = a

    variants: set[str] = set()
    for index, char in enumerate(code):
        replacement = swap.get(char)
        if replacement:
            variants.add(code[:index] + replacement + code[index + 1:])
    variants.discard(code)
    return variants


def _cross_check_part_code(item: LineItem, known: set[str]) -> None:
    """Corroborate a vision-read part code against the text-derived master.

    The arithmetic gate proves the MONEY on a row - rate x quantity = total, and the
    page total. It proves nothing about the part code, which is the primary key of
    parts.json. A misread code attaches a correct price to the wrong part, or invents a
    phantom part that fragments a real one's history.

    Measured on this archive: at 100 dpi the model read Z4O-03605 as Z40-03605 - digit
    zero for letter O. That passes every arithmetic check and every plausibility
    pattern, and would have entered the master as a brand-new part.
    """
    if not item.part_code:
        return  # the completeness check already rejects a missing code
    code = item.part_code.upper()

    if code in known:
        item.flags.append(
            f"Part code {code} corroborated against the text-derived master."
        )
        return

    near = sorted(_confusable_variants(code) & known)
    if near:
        item.failures.append(
            f"Vision read the part code as {code}, which no text-based invoice contains, "
            f"but {near[0]} does - these differ only by characters this model is known "
            f"to confuse (letter O vs digit 0). A human must confirm which is printed."
        )
        return

    # Not a confusable swap, but frequently still a misread: the model produced
    # 'VYC-000247' where the master holds 'VYC-00247B'. Naming the closest known code
    # turns an open question into a yes/no one for whoever clears review.csv.
    closest = _closest_known(code, known)
    hint = ""
    if closest:
        hint = (
            f" The closest code already in the master is {closest[0]} "
            f"({closest[1]} character(s) different) - check whether that is what is "
            f"printed."
        )
    item.failures.append(
        f"Part code {code} was read from a scan and appears on no text-based invoice, "
        f"so it could not be corroborated.{hint} Confirm it before this part enters the "
        f"price book."
    )


def _edit_distance(a: str, b: str, cap: int = 3) -> int:
    """Levenshtein distance, giving up once it exceeds `cap`."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (ca != cb),
                )
            )
        if min(current) > cap:
            return cap + 1
        previous = current
    return previous[-1]


def _closest_known(code: str, known: set[str], cap: int = 3) -> tuple[str, int] | None:
    """Nearest established part code within `cap` edits, if any."""
    best: tuple[str, int] | None = None
    for candidate in known:
        distance = _edit_distance(code, candidate, cap)
        if distance <= cap and (best is None or distance < best[1]):
            best = (candidate, distance)
            if distance == 1:
                break
    return best


def _row_to_line_item(
    row: dict[str, Any], invoice: ExtractedInvoice, page_no: int
) -> LineItem:
    """Turn one transcribed row into a LineItem, unjudged."""
    header = invoice.header
    item = LineItem(
        source_file=header.source_file,
        source_path=header.source_path,
        invoice_ref=header.invoice_ref,
        invoice_date=header.invoice_date,
        item_no=str(row.get("item_no") or "").strip() or None,
        page=page_no,
        layout_id="vision/scanned-annexure",
    )
    item.read_method = "vision"

    raw_code = str(row.get("part_code") or "").strip()
    item.part_code_raw = raw_code or None
    item.part_code = raw_code.upper() or None

    item.part_name_en = str(row.get("name_en") or "").strip()
    item.part_name_ru = str(row.get("name_ru") or "").strip()
    item.name_raw = " ".join(x for x in (item.part_name_en, item.part_name_ru) if x)
    item.machine_type = str(row.get("machine_type") or "").strip() or None
    item.delivery_week = str(row.get("delivery_week") or "").strip() or None

    item.quantity = _num(row.get("quantity"))
    item.rate_inr = _num(row.get("rate_inr"))
    item.total_inr = _num(row.get("total_inr"))

    item.flags.append(
        "Read from a scanned page by the vision model; the PDF has no text layer here. "
        "Admitted only by the arithmetic gate."
    )
    return item


def _coerce(vision: dict[str, Any]) -> dict[str, Any]:
    """Normalise the model's reply to the field names reconcile.py compares."""
    out: dict[str, Any] = {
        "item_no": vision.get("item_no"),
        "part_code": vision.get("part_code"),
    }
    for key in ("quantity", "rate_inr", "total_inr"):
        value = vision.get(key)
        if isinstance(value, str):
            value = value.replace(",", "").replace("₹", "").strip()
            try:
                value = float(value)
            except ValueError:
                value = None
        out[key] = value
    return out


def _source_path(item: LineItem) -> str:
    """Batch mode keeps only the basename on the row; resolve it against the input dir."""
    return getattr(item, "source_path", None) or item.source_file
