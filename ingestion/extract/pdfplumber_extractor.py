"""Table extraction with pdfplumber (task P1.6).

Ruled tables are read with the "lines" strategy. A page that has text but no ruled
table is tried with the "text" strategy; whether either result is usable is decided
later by header detection and the quality score. Pages with no text layer are listed
for the OCR path (Phase 4).

Column layout carry-over (EC-P1B-02): boxes drawn inside a cell, such as CDSCO's
"Note: Due to name change MA is re-issued", add ruled lines that split one table
into extra columns or several small tables. Once a table with a recognised header
has been seen, its column edges are kept. A later page whose tables do not all have
that many columns is read again with those edges as explicit vertical lines.

Record bands (only for sources with record_bands set): some lists rule lines only
between records and print each line of wrapped text as its own table row, with the
serial number centred in the record, so a record's first lines come before its
numbered row. The rows between two record rules are merged into one row, unless more
than one of them has text in the first column (then the rules are not record
boundaries and nothing is merged).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pdfplumber

from ingestion.extract.headers import HeaderMap, detect_header
from ingestion.extract.table_quality import score_table

LINES = {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
TEXT = {"vertical_strategy": "text", "horizontal_strategy": "text"}

Rows = list[list[str | None]]


@dataclass
class PageTable:
    page_number: int  # 1-based
    table_index: int
    rows: Rows
    method: str = "pdfplumber"
    strategy: str = "lines"  # lines | explicit | text
    quality: float = 0.0
    # Index in the page's original table of the first row merged into each row.
    source_rows: list[int] | None = None


@dataclass
class ExtractionResult:
    page_count: int
    tables: list[PageTable] = field(default_factory=list)
    pages_without_text: list[int] = field(default_factory=list)
    pages_relaid: list[int] = field(default_factory=list)  # read with carried-over columns


def _column_edges(table: Any) -> list[float]:
    columns = table.columns
    return sorted({c.bbox[0] for c in columns} | {columns[-1].bbox[2]})


def _rows(raw: list[list[str | None]]) -> Rows:
    return [list(row) for row in raw if row]


def _full_width_lines(page: Any, table: Any) -> list[float]:
    """Tops of horizontal rules that cross at least 90% of the table, clusters merged.

    Where a table draws thick (doubled) rules, only those count: there, cell borders
    that happen to line up across every column also cross the table, inside a record.
    """
    x0, top, x1, bottom = table.bbox
    segments: dict[int, list[tuple[float, float]]] = {}
    for edge in page.edges:
        if edge["orientation"] == "h" and top - 2 <= edge["top"] <= bottom + 2:
            segments.setdefault(round(edge["top"]), []).append((edge["x0"], edge["x1"]))
    full: list[int] = []
    for y, parts in sorted(segments.items()):
        parts.sort()
        covered, (start, end) = 0.0, parts[0]
        for a, b in parts[1:]:
            if a <= end + 1:
                end = max(end, b)
            else:
                covered, start, end = covered + end - start, a, b
        covered += end - start
        if covered >= 0.9 * (x1 - x0):
            full.append(y)
    clusters: list[list[int]] = []
    for y in full:
        if clusters and y - clusters[-1][-1] <= 3:
            clusters[-1].append(y)
        else:
            clusters.append([y])
    thick = [c for c in clusters if len(c) > 1]
    return [float(c[0]) for c in (thick if len(thick) >= 2 else clusters)]


def _join_cells(cells: list[str | None]) -> str | None:
    if all(c is None for c in cells):
        return None
    return " ".join(c.strip() for c in cells if c and c.strip())


def merge_record_bands(
    rows: Rows, tops: list[float], lines: list[float]
) -> tuple[Rows, list[int]] | None:
    """Merge the rows between consecutive full-width lines; None if nothing changes."""
    if len(lines) < 2 or len(lines) > len(rows):
        return None
    bands: dict[int, list[int]] = {}
    for index, row_top in enumerate(tops):
        bands.setdefault(sum(1 for y in lines if y <= row_top + 1), []).append(index)
    groups: list[list[int]] = []
    for group in bands.values():
        if sum(1 for i in group if (rows[i][0] or "").strip()) > 1:
            # Two numbered rows in one band: these rules are not record boundaries
            # here, so the band's rows stay as they are.
            groups.extend([i] for i in group)
        else:
            groups.append(group)
    if len(groups) == len(rows):
        return None
    merged = [
        [_join_cells([rows[i][col] for i in group]) for col in range(len(rows[group[0]]))]
        for group in groups
    ]
    return merged, [group[0] for group in groups]


def _read(
    page: Any, found: list[Any], record_bands: bool
) -> tuple[list[Rows], list[list[int] | None]]:
    """Rows of each table found on a page, merged by record rule when asked."""
    tables = [_rows(t.extract()) for t in found]
    source_rows: list[list[int] | None] = [None] * len(tables)
    for i, table in enumerate(found if record_bands else []):
        raw = table.extract()
        if len(raw) != len(table.rows) or any(not r for r in raw):
            continue
        banded = merge_record_bands(
            tables[i], [r.bbox[1] for r in table.rows], _full_width_lines(page, table)
        )
        if banded is not None:
            tables[i], source_rows[i] = banded
    return tables, source_rows


def extract_pdf(
    path: Path, header_map: HeaderMap | None = None, *, record_bands: bool = False
) -> ExtractionResult:
    with pdfplumber.open(path) as pdf:
        result = ExtractionResult(page_count=len(pdf.pages))
        edges: list[float] | None = None
        for number, page in enumerate(pdf.pages, start=1):
            if not page.chars:
                result.pages_without_text.append(number)
                continue
            found = page.find_tables(table_settings=LINES)
            strategy = "lines"
            tables, source_rows = _read(page, found, record_bands)

            if edges is None and header_map is not None:
                for table, rows in zip(found, tables, strict=True):
                    match = detect_header(rows, header_map)
                    if match and len(table.columns) == len(match.mapping.header_texts):
                        edges = _column_edges(table)
                        break
            elif edges is not None and any(len(t.columns) != len(edges) - 1 for t in found):
                settings = {
                    "vertical_strategy": "explicit",
                    "explicit_vertical_lines": edges,
                    "horizontal_strategy": "lines",
                }
                relaid, relaid_rows = _read(page, page.find_tables(settings), record_bands)
                if any(relaid):
                    tables, source_rows, strategy = relaid, relaid_rows, "explicit"
                    result.pages_relaid.append(number)

            if not tables:
                tables = [_rows(raw) for raw in page.extract_tables(table_settings=TEXT)]
                strategy = "text"
                source_rows = [None] * len(tables)
            for index, rows in enumerate(tables):
                if not rows:
                    continue
                result.tables.append(
                    PageTable(
                        page_number=number,
                        table_index=index,
                        rows=rows,
                        strategy=strategy,
                        quality=score_table(rows, header_map),
                        source_rows=source_rows[index],
                    )
                )
        return result
