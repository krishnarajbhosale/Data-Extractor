"""Layout detection: work out which physical column holds which logical field.

Column ORDER genuinely varies across the sample set - quantity sits at index 2 in some
2024 files, index 4 in others and index 6 in the 2026 files, and several layouts drop
columns entirely. Nothing here may assume a position; every column is identified by its
label via config/templates.yaml.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import Config
from .normalize import normalize_label

# A row must resolve at least this many roles to be believed to be a header row.
_MIN_ROLES_FOR_HEADER = 3


@dataclass
class ColumnMap:
    """role name -> column index, plus the evidence behind it."""

    mapping: dict[str, int] = field(default_factory=dict)
    matched_labels: dict[str, str] = field(default_factory=dict)
    column_count: int = 0
    header_row_index: int | None = None
    unmapped_columns: list[int] = field(default_factory=list)

    def has(self, role: str) -> bool:
        return role in self.mapping

    def index(self, role: str) -> int | None:
        return self.mapping.get(role)

    def cell(self, row: list[str | None], role: str) -> str | None:
        idx = self.mapping.get(role)
        if idx is None or idx >= len(row):
            return None
        return row[idx]

    @property
    def layout_id(self) -> str:
        """Stable fingerprint of this layout, for reporting and grouping."""
        parts = [f"{role}@{idx}" for role, idx in sorted(self.mapping.items())]
        return f"cols{self.column_count}|" + ",".join(parts)


def _role_synonyms(cfg: Config, key: str = "synonyms") -> dict[str, list[str]]:
    """Normalised synonyms per role, longest first so the best match is found first.

    Cached on the Config: this is called once per candidate row when probing for stray
    header rows, and rebuilding it each time dominated the runtime on large annexures.
    """
    cache = getattr(cfg, "_synonym_cache", None)
    if cache is None:
        cache = {}
        cfg._synonym_cache = cache
    if key in cache:
        return cache[key]

    out: dict[str, list[str]] = {}
    for role, spec in cfg.column_roles.items():
        syns = [normalize_label(s) for s in (spec.get(key) or [])]
        syns = [s for s in syns if s]
        out[role] = sorted(set(syns), key=len, reverse=True)
    cache[key] = out
    return out


def _score_cell(cell_text: str, synonyms: list[str]) -> tuple[int, str | None]:
    """Longest synonym contained in the cell wins. Returns (score, matched synonym)."""
    norm = normalize_label(cell_text)
    if not norm:
        return 0, None
    for syn in synonyms:  # already longest-first
        if syn == norm:
            # Exact cell match is strictly better than a substring hit.
            return len(syn) + 100, syn
        if syn in norm:
            return len(syn), syn
    return 0, None


def build_column_map(header_cells: list[str | None], cfg: Config) -> ColumnMap:
    """Map roles to column indices for one header row (already merged if multi-line)."""
    synonyms = _role_synonyms(cfg)

    # (score, role, column index, matched synonym)
    candidates: list[tuple[int, str, int, str]] = []
    for col_idx, cell in enumerate(header_cells):
        if not cell:
            continue
        for role, syns in synonyms.items():
            score, matched = _score_cell(cell, syns)
            if score > 0 and matched:
                candidates.append((score, role, col_idx, matched))

    # Greedy highest-confidence-first assignment; each role and each column used once.
    candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
    mapping: dict[str, int] = {}
    matched_labels: dict[str, str] = {}
    used_columns: set[int] = set()

    for score, role, col_idx, matched in candidates:
        if role in mapping or col_idx in used_columns:
            continue
        mapping[role] = col_idx
        matched_labels[role] = matched
        used_columns.add(col_idx)

    # Second pass: ambiguous labels whose meaning depends on what else the table holds.
    # Only roles still unfilled, only columns nothing else claimed.
    fallbacks = _role_synonyms(cfg, "fallback_synonyms")
    fallback_candidates: list[tuple[int, str, int, str]] = []
    for col_idx, cell in enumerate(header_cells):
        if not cell or col_idx in used_columns:
            continue
        for role, syns in fallbacks.items():
            if not syns or role in mapping:
                continue
            score, matched = _score_cell(cell, syns)
            if score > 0 and matched:
                fallback_candidates.append((score, role, col_idx, matched))

    fallback_candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
    for score, role, col_idx, matched in fallback_candidates:
        if role in mapping or col_idx in used_columns:
            continue
        mapping[role] = col_idx
        matched_labels[role] = f"{matched} (fallback)"
        used_columns.add(col_idx)

    column_count = len(header_cells)
    return ColumnMap(
        mapping=mapping,
        matched_labels=matched_labels,
        column_count=column_count,
        unmapped_columns=[i for i in range(column_count) if i not in used_columns],
    )


def merge_header_rows(rows: list[list[str | None]]) -> list[str | None]:
    """Combine stacked header rows (English row + Russian row) into one label row.

    The 2026 layout prints 'Rate INR' and 'Курс INR' as two separate table rows above the
    data. Merging them lets either language resolve the column.
    """
    if not rows:
        return []
    width = max(len(r) for r in rows)
    merged: list[str | None] = []
    for col in range(width):
        pieces = []
        for row in rows:
            if col < len(row) and row[col]:
                pieces.append(str(row[col]))
        merged.append(" ".join(pieces) if pieces else None)
    return merged


def find_header(
    table: list[list[str | None]], cfg: Config, max_scan_rows: int = 4
) -> ColumnMap | None:
    """Locate the header row(s) in a table and return the resulting column map.

    Tries each of the first few rows alone, then that row merged with the next one, and
    keeps whichever resolves the most roles.
    """
    best: ColumnMap | None = None
    best_count = 0

    scan_limit = min(max_scan_rows, len(table))
    for i in range(scan_limit):
        attempts = [([table[i]], i)]
        if i + 1 < len(table):
            attempts.append(([table[i], table[i + 1]], i + 1))

        for rows, last_index in attempts:
            cmap = build_column_map(merge_header_rows(rows), cfg)
            count = len(cmap.mapping)
            if count > best_count:
                cmap.header_row_index = last_index
                best, best_count = cmap, count

    if best is None or best_count < _MIN_ROLES_FOR_HEADER:
        return None
    return best


def missing_required_roles(cmap: ColumnMap, cfg: Config) -> list[str]:
    """Required roles (per templates.yaml) that this layout failed to resolve."""
    missing = []
    for role, spec in cfg.column_roles.items():
        if spec.get("required") and role not in cmap.mapping:
            missing.append(role)
    return sorted(missing)
