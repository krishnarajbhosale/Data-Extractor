"""Compare the Layer-1 read against the Layer-2 read, field by field.

The comparison is arithmetic, not judgement. Layer 2 is a second witness: where the two
independent reads agree AND the vision read also satisfies rate x quantity = total, the
row gains corroboration. Where they disagree, the row goes to review showing both.

Layer 2 can never introduce a value of its own into the output. Its only powers are to
confirm, or to withhold confirmation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .config import Config
from .models import LineItem

# Fields both layers must agree on for a row to count as corroborated.
COMPARED_FIELDS = ("part_code", "quantity", "rate_inr", "total_inr")


@dataclass
class Comparison:
    agreed: bool
    differences: list[str] = field(default_factory=list)
    vision_arithmetic_ok: bool = True

    @property
    def reason(self) -> str:
        if self.agreed:
            return ""
        return " ".join(self.differences)


def _values_match(field_name: str, a: Any, b: Any, cfg: Config) -> bool:
    if a is None or b is None:
        return a == b

    if field_name == "part_code":
        return str(a).strip().upper() == str(b).strip().upper()

    tolerance = float(cfg.validation.get("line_tolerance_abs", 0.05))
    try:
        return abs(float(a) - float(b)) <= tolerance
    except (TypeError, ValueError):
        return str(a) == str(b)


def compare_reads(item: LineItem, vision: dict[str, Any], cfg: Config) -> Comparison:
    """Compare Layer 1 against a Layer-2 read of the same row."""
    result = Comparison(agreed=True)
    layer1 = item.read_dict()

    for name in COMPARED_FIELDS:
        got1 = layer1.get(name)
        got2 = vision.get(name)
        if not _values_match(name, got1, got2, cfg):
            result.agreed = False
            result.differences.append(
                f"Layer 1 read {name} as {got1!r} but the vision second read saw "
                f"{got2!r}."
            )

    # The vision read is held to the same arithmetic proof as Layer 1.
    qty, rate, total = (
        vision.get("quantity"),
        vision.get("rate_inr"),
        vision.get("total_inr"),
    )
    if qty is not None and rate is not None and total is not None:
        try:
            expected = float(rate) * float(qty)
            tolerance = max(
                float(cfg.validation.get("line_tolerance_abs", 0.05)),
                abs(expected) * float(cfg.validation.get("line_tolerance_pct", 0.005)),
            )
            if abs(expected - float(total)) > tolerance:
                result.vision_arithmetic_ok = False
                result.agreed = False
                result.differences.append(
                    f"The vision second read is not self-consistent: {rate} x {qty} = "
                    f"{expected:,.2f}, but it read the total as {total}."
                )
        except (TypeError, ValueError):
            result.vision_arithmetic_ok = False
            result.agreed = False
            result.differences.append(
                "The vision second read did not return usable numbers."
            )

    return result


def apply_comparison(item: LineItem, comparison: Comparison, vision_blob: str) -> None:
    """Record the outcome on the row.

    Agreement adds corroboration. Disagreement withdraws acceptance - a row the two
    methods read differently is exactly the row a human must see.
    """
    item.layer2_read_blob = vision_blob  # type: ignore[attr-defined]

    if comparison.agreed:
        if "vision_second_read" not in item.verified_by:
            item.verified_by.append("vision_second_read")
        return

    item.accepted = False
    item.failures.append(
        "The independent vision second read disagreed with the text read. "
        + comparison.reason
    )
