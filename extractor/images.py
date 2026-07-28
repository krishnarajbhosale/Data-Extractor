"""OPTIONAL: pull each part's picture out of the annexure's image column.

Entirely cosmetic. Nothing here affects whether a price is accepted, and a failure to
extract an image never fails a row.
"""

from __future__ import annotations

import re
from pathlib import Path

from .config import Config
from .models import ExtractedInvoice, LineItem

_SAFE = re.compile(r"[^a-z0-9._-]+")


def image_filename(part_code: str) -> str:
    return _SAFE.sub("-", (part_code or "unknown").lower()) + ".png"


def extract_images(
    invoice: ExtractedInvoice, cfg: Config, out_dir: str | Path | None = None
) -> dict[str, str]:
    """Crop each accepted row's image cell to a PNG. Returns {part_code: relative path}.

    Best effort by design: any row whose image cannot be cropped simply has no picture.
    """
    try:
        import pdfplumber
    except ImportError:
        return {}

    target = Path(out_dir or cfg.settings.get("output", {}).get("images_dir", "output/images"))
    target.mkdir(parents=True, exist_ok=True)

    source = invoice.header.source_path
    if not source:
        return {}

    wanted: dict[int, list[LineItem]] = {}
    for item in invoice.items:
        if item.accepted and item.part_code:
            wanted.setdefault(item.page, []).append(item)
    if not wanted:
        return {}

    written: dict[str, str] = {}
    dpi = int(cfg.settings.get("ollama", {}).get("render_dpi", 200))

    try:
        with pdfplumber.open(source) as pdf:
            for page_no, items in wanted.items():
                if page_no < 1 or page_no > len(pdf.pages):
                    continue
                page = pdf.pages[page_no - 1]
                pictures = sorted(page.images, key=lambda im: im["top"])
                for item, picture in zip(items, pictures):
                    name = image_filename(item.part_code)
                    path = target / name
                    try:
                        bbox = (
                            max(picture["x0"], page.bbox[0]),
                            max(picture["top"], page.bbox[1]),
                            min(picture["x1"], page.bbox[2]),
                            min(picture["bottom"], page.bbox[3]),
                        )
                        page.crop(bbox).to_image(resolution=dpi).save(str(path))
                        written[item.part_code] = f"images/{name}"
                    except Exception:  # noqa: BLE001 - a picture is never worth failing a row
                        continue
    except Exception:  # noqa: BLE001
        return written

    return written
