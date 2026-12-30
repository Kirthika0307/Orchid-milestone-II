"""Column header mapping (task P1.8).

Headers are matched by text, never by position (EC-P1B-06). Matching is on
`match_key` (lower case, letters and digits only), first exactly and then fuzzily.
A fuzzy match is accepted only above a threshold, and is logged (EC-P1B-07). Two
columns mapping to one field is an error, never resolved by picking one (EC-P1B-08).
Headers split over two rows are joined before matching (EC-P1B-09).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from rapidfuzz import fuzz

from ingestion.text import clean_text, match_key

logger = logging.getLogger(__name__)

CANONICAL_FIELDS = frozenset(
    {
        "serial_number",
        "product_name",
        "brand_name",
        "active_ingredient",
        "indication",
        "dosage_form",
        "strength",
        "dosage_form_and_strength",
        "route",
        "firm_name",
        "importer",
        "manufacturer",
        "approval_date",
        "permission_number",
    }
)
# Fields that identify a record. Used to score how well a header row was understood.
KEY_FIELDS = ("product_name", "firm_name", "approval_date", "permission_number")
FUZZY_MIN = 90.0
HEADER_MIN_SCORE = 0.5


@dataclass(frozen=True)
class HeaderMap:
    source_id: str
    variants: dict[str, str]  # match_key(header text) -> canonical field


def load_header_map(config_dir: Path, source_id: str) -> HeaderMap:
    path = config_dir / "header_maps" / f"{source_id}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    variants: dict[str, str] = {}
    for canonical, texts in data.items():
        if canonical not in CANONICAL_FIELDS:
            raise ValueError(f"{path.name}: unknown field {canonical!r}")
        for text in texts:
            key = match_key(text)
            if variants.get(key, canonical) != canonical:
                raise ValueError(f"{path.name}: {text!r} maps to {variants[key]} and {canonical}")
            variants[key] = canonical
    return HeaderMap(source_id, variants)


@dataclass
class ColumnMapping:
    columns: dict[int, str] = field(default_factory=dict)  # column index -> field
    header_texts: list[str] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)
    fuzzy: list[tuple[str, str, float]] = field(default_factory=list)
    duplicate_fields: dict[str, list[int]] = field(default_factory=dict)

    @property
    def fields(self) -> set[str]:
        return set(self.columns.values())

    @property
    def score(self) -> float:
        return sum(f in self.fields for f in KEY_FIELDS) / len(KEY_FIELDS)

    @property
    def usable(self) -> bool:
        return "product_name" in self.fields and self.score >= HEADER_MIN_SCORE


def map_header_cell(text: str, header_map: HeaderMap) -> tuple[str | None, float]:
    key = match_key(text)
    if not key:
        return None, 0.0
    if key in header_map.variants:
        return header_map.variants[key], 100.0
    scored = sorted(
        (
            (fuzz.token_sort_ratio(key, variant), name)
            for variant, name in header_map.variants.items()
        ),
        reverse=True,
    )
    if not scored or scored[0][0] < FUZZY_MIN:
        return None, scored[0][0] if scored else 0.0
    best_score, best_field = scored[0]
    # Two different fields scoring the same is ambiguous: leave the header unmapped.
    if any(score == best_score and name != best_field for score, name in scored[1:]):
        return None, best_score
    return best_field, best_score


def map_columns(cells: Sequence[str | None], header_map: HeaderMap) -> ColumnMapping:
    mapping = ColumnMapping(header_texts=[clean_text(c) for c in cells])
    seen: dict[str, list[int]] = {}
    for index, text in enumerate(mapping.header_texts):
        if not text:
            continue
        name, score = map_header_cell(text, header_map)
        if name is None:
            mapping.unmapped.append(text)
            continue
        if score < 100.0:
            mapping.fuzzy.append((text, name, score))
        seen.setdefault(name, []).append(index)
        mapping.columns[index] = name
    mapping.duplicate_fields = {name: cols for name, cols in seen.items() if len(cols) > 1}
    return mapping


def _join_rows(first: Sequence[str | None], second: Sequence[str | None]) -> list[str]:
    return [
        " ".join(part for part in (clean_text(a), clean_text(b)) if part)
        for a, b in zip(first, second, strict=False)
    ]


@dataclass(frozen=True)
class HeaderMatch:
    end: int  # index of the first data row
    mapping: ColumnMapping


def _rank(match: HeaderMatch) -> tuple[float, int]:
    return match.mapping.score, len(match.mapping.columns)


def detect_header(
    rows: Sequence[Sequence[str | None]], header_map: HeaderMap, max_scan: int = 4
) -> HeaderMatch | None:
    """Find the header row (or pair of rows) near the top of a table."""
    best: HeaderMatch | None = None
    for i in range(min(max_scan, len(rows))):
        candidates = [HeaderMatch(i + 1, map_columns(rows[i], header_map))]
        if i + 1 < len(rows):
            candidates.append(
                HeaderMatch(i + 2, map_columns(_join_rows(rows[i], rows[i + 1]), header_map))
            )
        if i + 2 < len(rows):
            # "Date of" / "" / "issue": one header cell spread over three rows.
            three = _join_rows(_join_rows(rows[i], rows[i + 1]), rows[i + 2])
            candidates.append(HeaderMatch(i + 3, map_columns(three, header_map)))
        for candidate in candidates:
            if not candidate.mapping.usable:
                continue
            # Rank by key fields, then mapped columns; on a tie the earlier, single-row
            # candidate wins, so a title row is never glued onto the header.
            if best is None or _rank(candidate) > _rank(best):
                best = candidate
    if best is not None:
        for text, name, score in best.mapping.fuzzy:
            logger.info("Header %r matched %s by fuzzy score %.0f", text, name, score)
        for text in best.mapping.unmapped:
            logger.info("Unmapped header %r in %s", text, header_map.source_id)
    return best


def is_header_row(
    cells: Sequence[str | None], mapping: ColumnMapping, header_map: HeaderMap
) -> bool:
    """True if a row repeats the table header (EC-P1B-01)."""
    repeat = map_columns(cells, header_map)
    return repeat.usable and repeat.columns == mapping.columns
