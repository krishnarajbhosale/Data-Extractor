"""Text and number normalisation.

Every function here is deliberately strict: when a value is not unambiguously readable it
returns None so the caller can route the row to review. Nothing in this module guesses.
"""

from __future__ import annotations

import re
import unicodedata

# Currency symbols and separators that legitimately decorate an amount.
_CURRENCY_CHARS = "₹$€£"  # rupee, dollar, euro, pound
_SPACE_CHARS = "       "  # nbsp and friends

# A cleaned number must look exactly like this. Anything else is a review case.
_NUMERIC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")

_CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def collapse_whitespace(text: str | None) -> str:
    """Newlines to spaces, runs of whitespace to one space, trimmed.

    Used for prose cells (names, labels) where a line break means a word boundary.
    """
    if not text:
        return ""
    for ch in _SPACE_CHARS:
        text = text.replace(ch, " ")
    return re.sub(r"\s+", " ", text).strip()


def strip_all_whitespace(text: str | None) -> str:
    """Remove whitespace entirely.

    Used for part codes, where pdfplumber wraps a cell mid-token: the cell 'VYC-\\n00183A'
    means the code VYC-00183A, not 'VYC- 00183A'.
    """
    if not text:
        return ""
    for ch in _SPACE_CHARS:
        text = text.replace(ch, " ")
    return re.sub(r"\s+", "", text)


def parse_number(raw: str | None) -> float | None:
    """Parse a monetary/quantity cell to float, or None if it is not cleanly a number.

    Handles Indian digit grouping ('3,17,480.00') and currency symbols. Returns None -
    never a guess - for anything with residual non-numeric content, so machine-type
    labels like 'FX-8,0' can never be mistaken for a value. Only ever call this on cells
    already mapped to the rate, quantity or total role.

    Internal whitespace is NEVER removed. Where pdfplumber merges two visual rows into
    one table row, a cell arrives as '33600\\n10976' - two separate line totals stacked.
    Deleting the space would silently fuse them into 3360010976, a plausible-looking
    number belonging to no row at all. Such a cell is rejected so the row goes to review.
    """
    if raw is None:
        return None

    text = collapse_whitespace(raw)
    if not text:
        return None

    for ch in _CURRENCY_CHARS:
        text = text.replace(ch, "")
    # Thousands separators are commas in these invoices, never spaces.
    text = text.replace(",", "")

    # A leading/trailing dash or colon used as a placeholder, e.g. '652843.80 : -'
    text = text.strip().strip(":").strip("-").strip()
    if not text:
        return None

    # Any surviving internal whitespace means more than one token in the cell.
    if not _NUMERIC_RE.match(text):
        return None

    try:
        return float(text)
    except ValueError:
        return None


def count_numeric_tokens(raw: str | None) -> int:
    """How many separate numeric tokens a cell holds.

    More than one is the signature of a merged row - two stacked values that must never
    be fused. Used to attach a specific, human-readable reason to the review row.
    """
    text = collapse_whitespace(raw)
    if not text:
        return 0
    for ch in _CURRENCY_CHARS:
        text = text.replace(ch, "")
    tokens = [t.replace(",", "").strip(":-") for t in text.split(" ")]
    return sum(1 for t in tokens if t and _NUMERIC_RE.match(t))


def parse_quantity(raw: str | None) -> float | None:
    """Quantity cell to a number.

    Quantities are plain integers in the annexure tables. Page-1 quantities like '01 Lot'
    or '01 Set' carry a unit word; those are not line quantities and are not parsed here.
    """
    return parse_number(raw)


def has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC_RE.search(text or ""))


def has_latin(text: str) -> bool:
    return bool(_LATIN_RE.search(text or ""))


def normalize_part_code(raw: str | None, homoglyphs: dict[str, str]) -> str:
    """Fold Cyrillic look-alike letters to Latin and upper-case the code.

    Part codes in these invoices are typed in a Russian-locale editor, so a code that
    reads 'VYC-00245C' on paper can contain U+0421 CYRILLIC CAPITAL ES. Without this fold
    the same physical part becomes two rows in the master that never merge.

    The raw form is kept by the caller for the audit trail; this returns the identity
    form only.
    """
    code = strip_all_whitespace(raw)
    if not code:
        return ""
    folded = "".join(homoglyphs.get(ch, ch) for ch in code)
    return folded.upper()


def cyrillic_chars_in(text: str) -> list[tuple[str, str]]:
    """Cyrillic characters present, as (char, unicode name). For audit messages."""
    out: list[tuple[str, str]] = []
    for ch in text or "":
        if _CYRILLIC_RE.match(ch):
            out.append((ch, unicodedata.name(ch, "UNKNOWN")))
    return out


def normalize_label(text: str | None) -> str:
    """Normalise a header cell for synonym matching.

    Lower-cases, reduces every run of punctuation (including '/') to a single space, and
    collapses whitespace. Python's \\w is Unicode-aware, so Cyrillic header labels survive
    and match too.

    Both the header cell and the configured synonym must be passed through this same
    function, otherwise 'Rate/INR' would never match the synonym 'rate/inr'.
    """
    if not text:
        return ""
    text = collapse_whitespace(text).lower()
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()
