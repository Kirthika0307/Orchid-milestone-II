"""Camelot lattice/stream fallback (task P4.3)."""

from __future__ import annotations

from pathlib import Path

from ingestion.extract.pdfplumber_extractor import PageTable


class CamelotUnavailable(RuntimeError):
    pass


def extract_pdf(path: Path) -> list[PageTable]:
    """Try lattice, then stream, and return tables with low extraction confidence."""
    try:
        import camelot  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CamelotUnavailable("camelot-py is not installed") from exc

    tables: list[PageTable] = []
    found = camelot.read_pdf(str(path), pages="all", flavor="lattice")
    if len(found) == 0:
        found = camelot.read_pdf(str(path), pages="all", flavor="stream")
    for table in found:
        rows = [[str(cell).strip() or None for cell in row] for row in table.df.values.tolist()]
        if rows:
            tables.append(
                PageTable(
                    page_number=int(table.page),
                    table_index=int(table.order),
                    rows=rows,
                    method="camelot",
                    strategy=table.parsing_report.get("flavor", "lattice"),
                    quality=float(table.parsing_report.get("accuracy", 0.0)) / 100.0,
                )
            )
    return tables
