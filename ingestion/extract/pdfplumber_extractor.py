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


def extract_pdf(path: Path, header_map: HeaderMap | None = None) -> ExtractionResult:
    with pdfplumber.open(path) as pdf:
        result = ExtractionResult(page_count=len(pdf.pages))
        edges: list[float] | None = None
        for number, page in enumerate(pdf.pages, start=1):
            if not page.chars:
                result.pages_without_text.append(number)
                continue
            found = page.find_tables(table_settings=LINES)
            strategy = "lines"
            tables = [_rows(t.extract()) for t in found]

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
                relaid = [_rows(raw) for raw in page.extract_tables(table_settings=settings)]
                if relaid:
                    tables, strategy = relaid, "explicit"
                    result.pages_relaid.append(number)

            if not tables:
                tables = [_rows(raw) for raw in page.extract_tables(table_settings=TEXT)]
                strategy = "text"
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
                    )
                )
        return result
