"""Turn page tables into one list of logical rows (task P1.9).

Rules, each tied to an edge case in docs/edge-case.md:
- A table whose header repeats the previous one continues it; the repeated header
  row is dropped (EC-P1B-01). A table with no header but the same number of columns
  as the current table also continues it (EC-P1B-02). Any other table without a
  recognisable header is skipped (EC-P1B-10).
- A row starts a new record when its serial-number cell is filled, or when it has a
  product name together with a permission number, date or firm, unless the record
  above has no product name yet (it was cut by a page break). Any other row is
  text wrapped from the record above and is joined onto it (EC-P1B-03, EC-P1B-04).
- pdfplumber returns None (not "") for cells covered by a merged cell. A None cell
  in a new record takes the value of the record above and is listed as inherited
  (EC-P1B-05). A row whose only content is the first cell, with every other cell
  None, is a section title spanning the table (EC-P1B-11).
- A row with a different number of cells from its header is reported, never
  shifted into other columns (EC-P1B-20).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from ingestion.extract.headers import ColumnMapping, HeaderMap, detect_header, is_header_row
from ingestion.extract.pdfplumber_extractor import PageTable
from ingestion.text import clean_text

RECORD_SIGNAL_FIELDS = ("permission_number", "approval_date", "firm_name")


@dataclass
class LogicalRow:
    page_number: int
    row_index: int
    values: dict[str, str]
    raw_cells: dict[str, str]
    section: str | None = None
    inherited: list[str] = field(default_factory=list)
    continuation_rows: int = 0
    extraction_method: str = "pdfplumber"
    table_quality: float = 0.0


@dataclass(frozen=True)
class Problem:
    kind: str  # header_conflict | row_width | orphan_table
    page_number: int
    detail: str
    cells: tuple[str, ...] = ()


@dataclass
class StitchResult:
    rows: list[LogicalRow] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    tables_used: int = 0
    tables_skipped: int = 0
    mapping: ColumnMapping | None = None


def _is_new_record(values: dict[str, str], current: LogicalRow | None) -> bool:
    if values.get("serial_number"):
        return True
    # A record cut by a page break can leave its serial number and a few cells at the
    # bottom of one page and its name, firm and date at the top of the next. A row
    # with no serial number continues a record that has no product name yet.
    if current is not None and not current.values.get("product_name"):
        return False
    return bool(values.get("product_name")) and any(values.get(f) for f in RECORD_SIGNAL_FIELDS)


def _is_section_title(row: Sequence[str | None]) -> bool:
    return len(row) > 1 and bool(clean_text(row[0])) and all(c is None for c in row[1:])


def stitch(tables: Sequence[PageTable], header_map: HeaderMap) -> StitchResult:
    result = StitchResult()
    mapping: ColumnMapping | None = None
    width = 0
    section: str | None = None
    current: LogicalRow | None = None

    for table in tables:
        match = detect_header(table.rows, header_map)
        if match is not None:
            if match.mapping.duplicate_fields:
                detail = ", ".join(
                    f"{name} in columns {cols}"
                    for name, cols in match.mapping.duplicate_fields.items()
                )
                result.problems.append(Problem("header_conflict", table.page_number, detail))
                mapping, current = None, None
                result.tables_skipped += 1
                continue
            mapping, width, start = match.mapping, len(match.mapping.header_texts), match.end
            result.mapping = mapping
        elif mapping is not None and all(len(r) == width for r in table.rows):
            start = 0
        else:
            result.tables_skipped += 1
            if mapping is None:
                result.problems.append(
                    Problem("orphan_table", table.page_number, "table with no recognisable header")
                )
            continue
        result.tables_used += 1

        for index in range(start, len(table.rows)):
            row = table.rows[index]
            texts = [clean_text(c) for c in row]
            if not any(texts):
                continue
            if len(row) != width:
                result.problems.append(
                    Problem(
                        "row_width",
                        table.page_number,
                        f"row has {len(row)} cells, header has {width}",
                        tuple(texts),
                    )
                )
                continue
            if is_header_row(row, mapping, header_map):
                continue
            if _is_section_title(row):
                section = texts[0]
                continue

            values = {name: texts[col] for col, name in mapping.columns.items() if texts[col]}
            raw = {
                mapping.header_texts[col] or f"column_{col}": texts[col]
                for col in range(width)
                if texts[col]
            }
            if current is None or _is_new_record(values, current):
                inherited = []
                if current is not None:
                    for col, name in mapping.columns.items():
                        if row[col] is None and current.values.get(name):
                            values[name] = current.values[name]
                            inherited.append(name)
                current = LogicalRow(
                    page_number=table.page_number,
                    row_index=table.source_rows[index] if table.source_rows else index,
                    values=values,
                    raw_cells=raw,
                    section=section,
                    inherited=inherited,
                    extraction_method=table.method,
                    table_quality=table.quality,
                )
                result.rows.append(current)
            else:
                for name, text in values.items():
                    if name in current.inherited:
                        continue
                    current.values[name] = f"{current.values.get(name, '')} {text}".strip()
                for header, text in raw.items():
                    current.raw_cells[header] = (
                        f"{current.raw_cells.get(header, '')} {text}".strip()
                    )
                current.continuation_rows += 1
    return result
