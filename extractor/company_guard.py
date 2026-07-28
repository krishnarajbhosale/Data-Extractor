"""Is this invoice actually JAIKO's?

The archive contains at least one invoice from a different company (J P Extrusiontech
Private Limited). Its parts and prices must never blend into the JAIKO price book.

The reference prefix is NOT a reliable signal on its own: 'JP/CP/...' is a legitimate
JAIKO reference format as well as the prefix J P Extrusiontech happens to use. The
decisive evidence is the beneficiary name printed on page 1.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import Config
from .normalize import normalize_label


@dataclass
class GuardResult:
    is_jaiko: bool
    certain: bool
    reason: str

    @property
    def should_skip(self) -> bool:
        """Skip anything not positively identified as JAIKO."""
        return not (self.is_jaiko and self.certain)


def check_company(page1_text: str, cfg: Config) -> GuardResult:
    """Decide whether this file belongs in the JAIKO master."""
    guard = cfg.company_guard_cfg
    norm_text = normalize_label(page1_text or "")

    foreign_hits = [
        name
        for name in guard.get("known_foreign_names", [])
        if normalize_label(name) in norm_text
    ]
    jaiko_hits = [
        name
        for name in guard.get("expected_name_tokens", [])
        if normalize_label(name) in norm_text
    ]

    expected_gstin = guard.get("expected_gstin")
    gstin_present = bool(expected_gstin) and normalize_label(expected_gstin) in norm_text

    if foreign_hits and not jaiko_hits:
        return GuardResult(
            is_jaiko=False,
            certain=True,
            reason=(
                f"Invoice belongs to {foreign_hits[0]}, not JAIKO Industries. "
                f"Logged and skipped so its parts stay out of the master."
            ),
        )

    if foreign_hits and jaiko_hits:
        return GuardResult(
            is_jaiko=False,
            certain=False,
            reason=(
                f"Page 1 names both JAIKO Industries and {foreign_hits[0]}. Too "
                f"ambiguous to attribute; needs a human decision."
            ),
        )

    if jaiko_hits:
        evidence = "beneficiary name"
        if gstin_present:
            evidence += " and GSTIN"
        return GuardResult(
            is_jaiko=True, certain=True, reason=f"Confirmed JAIKO Industries by {evidence}."
        )

    if gstin_present:
        return GuardResult(
            is_jaiko=True, certain=True, reason="Confirmed JAIKO Industries by GSTIN."
        )

    return GuardResult(
        is_jaiko=False,
        certain=False,
        reason=(
            "Could not confirm the seller is JAIKO Industries from page 1 - neither the "
            "beneficiary name nor the GSTIN was found in the text layer. Not merged into "
            "the master."
        ),
    )
