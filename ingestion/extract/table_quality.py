"""Table quality score (task P1.7).

A score in [0, 1] from three parts:
- header: share of key fields the detected header maps (0 if no header is found);
- structure: share of non-empty rows that have at least two filled cells;
- fill: share of all cells that are filled.

In Phase 1 the score is recorded and logged. From Phase 4 a score below
QUALITY_THRESHOLD sends the page to the Camelot fallback. A score exactly at the
threshold passes (EC-P1B-18).
"""

from __future__ import annotations

from collections.abc import Sequence

from ingestion.extract.headers import HeaderMap, detect_header

QUALITY_THRESHOLD = 0.6
_WEIGHTS = (0.4, 0.3, 0.3)


def score_table(rows: Sequence[Sequence[str | None]], header_map: HeaderMap | None) -> float:
    cells = [c for row in rows for c in row]
    if not cells:
        return 0.0
    filled = [bool(c and c.strip()) for c in cells]
    fill = sum(filled) / len(filled)
    non_empty = [row for row in rows if any(c and c.strip() for c in row)]
    structure = (
        sum(sum(1 for c in row if c and c.strip()) >= 2 for row in non_empty) / len(non_empty)
        if non_empty
        else 0.0
    )
    header = 0.0
    if header_map is not None:
        match = detect_header(rows, header_map)
        header = match.mapping.score if match else 0.0
    w_header, w_structure, w_fill = _WEIGHTS
    return round(w_header * header + w_structure * structure + w_fill * fill, 4)


def passes(score: float) -> bool:
    return score >= QUALITY_THRESHOLD
