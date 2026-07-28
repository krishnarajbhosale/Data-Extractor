"""Collapse accepted rows into the parts master - one record per unique part code.

Only rows that passed the Layer-1 gate arrive here. This module never re-judges a number;
it decides which reading is current, preserves the rest as history, and raises a flag when
the same code carries names that disagree.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .config import Config
from .models import LineItem

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")


@dataclass
class CatalogueConflict:
    """The same part code carrying materially different names."""

    part_code: str
    name_a: str
    ref_a: str
    name_b: str
    ref_b: str

    @property
    def reason(self) -> str:
        return (
            f"Catalogue conflict: part {self.part_code} is named {self.name_a!r} on "
            f"{self.ref_a} but {self.name_b!r} on {self.ref_b}. One of the invoices is "
            f"mislabelled at source; a human must choose the canonical name."
        )


@dataclass
class MasterResult:
    parts: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[CatalogueConflict] = field(default_factory=list)


def _name_tokens(name: str, stopwords: set[str]) -> set[str]:
    tokens = {t.lower() for t in _TOKEN_RE.findall(name or "")}
    return {t for t in tokens if t not in stopwords and len(t) > 1}


def _squash(name: str) -> str:
    """Letters and digits only, lower-cased.

    The PDF text layer drops spaces unpredictably, so the same printed name arrives as
    'COMPENSATOR D2,4' from one invoice and 'COMPENSATORD2,4' from another. Those are the
    same name and must not be reported as a catalogue conflict.
    """
    return "".join(ch for ch in (name or "").lower() if ch.isalnum())


def _similarity(a: str, b: str, stopwords: set[str]) -> float:
    """Jaccard overlap of significant name tokens. 1.0 = identical, 0.0 = nothing shared."""
    if _squash(a) == _squash(b):
        return 1.0
    ta, tb = _name_tokens(a, stopwords), _name_tokens(b, stopwords)
    if not ta or not tb:
        return 1.0  # nothing to disagree about
    return len(ta & tb) / len(ta | tb)


def _sort_key(entry: dict[str, Any]) -> tuple[str, str]:
    return (entry.get("date") or "", entry.get("ref") or "")


def _merge_history(
    existing: list[dict[str, Any]], incoming: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Union of readings, keyed by (date, ref) so re-runs never duplicate."""
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in list(existing) + list(incoming):
        key = (entry.get("date") or "", entry.get("ref") or "")
        by_key[key] = entry
    return sorted(by_key.values(), key=_sort_key)


def build_master(
    items: Iterable[LineItem],
    cfg: Config,
    existing_parts: list[dict[str, Any]] | None = None,
) -> MasterResult:
    """Build (or incrementally extend) the parts master from accepted rows.

    `current_rate_inr` is the rate from the most recent invoice DATE the part appears on -
    not the highest rate, and not whichever file happened to be processed last.
    """
    settings = cfg.settings.get("master", {})
    threshold = float(settings.get("name_similarity_threshold", 0.34))
    stopwords = {w.lower() for w in settings.get("name_stopwords", [])}

    result = MasterResult()

    records: dict[str, dict[str, Any]] = {}
    for part in existing_parts or []:
        code = part.get("part_code")
        if code:
            records[code] = json.loads(json.dumps(part))  # deep copy

    # Track the name each code was seen under, to detect catalogue conflicts.
    seen_names: dict[str, tuple[str, str]] = {}

    for item in items:
        if not item.accepted or not item.part_code:
            continue
        if item.rate_inr is None or not item.invoice_date:
            continue

        code = item.part_code
        reading = {
            "date": item.invoice_date,
            "rate": round(item.rate_inr, 2),
            "ref": item.invoice_ref,
        }

        record = records.get(code)
        if record is None:
            record = {
                "part_code": code,
                "part_name_en": item.part_name_en,
                "part_name_ru": item.part_name_ru,
                "machine_type": item.machine_type,
                "current_rate_inr": None,
                "current_rate_date": None,
                "image": None,
                "verified_by": [],
                "rate_history": [],
            }
            records[code] = record

        record["rate_history"] = _merge_history(record["rate_history"], [reading])

        # Catalogue consistency, checked against the first name seen for this code.
        if item.part_name_en:
            previous = seen_names.get(code)
            if previous is None:
                seen_names[code] = (item.part_name_en, item.invoice_ref or "")
            else:
                prev_name, prev_ref = previous
                if _similarity(prev_name, item.part_name_en, stopwords) < threshold:
                    result.conflicts.append(
                        CatalogueConflict(
                            part_code=code,
                            name_a=prev_name,
                            ref_a=prev_ref,
                            name_b=item.part_name_en,
                            ref_b=item.invoice_ref or "",
                        )
                    )

        # The most recent reading supplies the current values.
        latest = record["rate_history"][-1]
        record["current_rate_inr"] = latest["rate"]
        record["current_rate_date"] = latest["date"]

        if item.invoice_date >= (record.get("_latest_seen") or ""):
            record["_latest_seen"] = item.invoice_date
            if item.part_name_en:
                record["part_name_en"] = item.part_name_en
            if item.part_name_ru:
                record["part_name_ru"] = item.part_name_ru
            if item.machine_type:
                record["machine_type"] = item.machine_type

        for method in item.verified_by:
            if method not in record["verified_by"]:
                record["verified_by"].append(method)

    for record in records.values():
        record.pop("_latest_seen", None)
        record["verified_by"] = sorted(record["verified_by"])

    result.parts = sorted(records.values(), key=lambda r: r["part_code"])
    return result


def load_existing_parts(path: str | Path) -> list[dict[str, Any]]:
    """Read a previous parts.json so a re-run merges instead of overwriting."""
    p = Path(path)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"Existing {p} could not be read as JSON: {exc}") from exc
    if isinstance(data, dict):
        return data.get("parts", [])
    if isinstance(data, list):
        return data
    return []


def write_parts_json(
    path: str | Path,
    parts: list[dict[str, Any]],
    invoice_count: int,
    layer2_available: bool,
) -> None:
    payload = {
        "generated_at": datetime.now().replace(microsecond=0).isoformat(),
        "source_invoice_count": invoice_count,
        "part_count": len(parts),
        "layer2_available": layer2_available,
        "parts": parts,
    }
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
