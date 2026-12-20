"""Build small ruled-table PDFs for tests, in the shape of CDSCO approval lists.

Only for tests: real gold data must come from the CDSCO PDFs themselves.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from fpdf import FPDF

CT18_HEADER = (
    "S. No",
    "Name of the Drug",
    "Name of the Firm",
    "Indication",
    "Dosage Form & Strength",
    "Date of Approval",
    "Permission No",
)
CT18_WIDTHS = (12, 45, 45, 70, 40, 28, 37)


def make_table_pdf(
    path: Path,
    pages: Sequence[Sequence[Sequence[str]]],
    *,
    header: Sequence[str] = CT18_HEADER,
    widths: Sequence[float] = CT18_WIDTHS,
    repeat_header: bool = True,
    title: str | None = None,
) -> Path:
    """One ruled table per page. Each page is a list of rows; each row a list of cells."""
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(False)
    pdf.set_font("Helvetica", size=7)
    for number, rows in enumerate(pages):
        pdf.add_page()
        if title and number == 0:
            pdf.cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
        with pdf.table(
            col_widths=tuple(widths), first_row_as_headings=False, line_height=4
        ) as table:
            if repeat_header or number == 0:
                table.row(list(header))
            for row in rows:
                table.row(list(row))
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
    return path


def make_blank_pdf(path: Path) -> Path:
    """A page with no text layer, like a scanned page."""
    pdf = FPDF()
    pdf.add_page()
    pdf.rect(20, 20, 100, 50)
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
    return path
