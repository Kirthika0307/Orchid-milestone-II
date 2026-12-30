"""Header mapping, table extraction and row stitching (tasks P1.6 – P1.9)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ingestion.extract.headers import HeaderMap, detect_header, load_header_map, map_header_cell
from ingestion.extract.pdfplumber_extractor import PageTable, extract_pdf
from ingestion.extract.stitching import stitch
from ingestion.extract.table_quality import passes, score_table
from tests.pdf_factory import CT18_HEADER, make_blank_pdf, make_table_pdf

CONFIG = Path("config")
HEADER = list(CT18_HEADER)


@pytest.fixture(scope="module")
def header_map() -> HeaderMap:
    return load_header_map(CONFIG, "ct18_rdna")


def row(serial: str, name: str, firm: str = "Firm Ltd", perm: str = "P/1") -> list[str | None]:
    return [serial, name, firm, "Metastatic breast cancer", "440 mg vial", "01.02.2023", perm]


def table(rows: list[list[str | None]], page: int = 1, header: bool = True) -> PageTable:
    return PageTable(page_number=page, table_index=0, rows=([HEADER] if header else []) + rows)


# --- headers ----------------------------------------------------------------------


def test_exact_and_fuzzy_header_matching(header_map: HeaderMap) -> None:
    assert map_header_cell("Name of the Drug", header_map) == ("product_name", 100.0)
    name, score = map_header_cell("Name of the Drugs", header_map)
    assert name == "product_name" and 90 <= score < 100
    assert map_header_cell("Remarks", header_map)[0] is None


def test_detect_header_after_title_rows(header_map: HeaderMap) -> None:
    rows: list[list[str | None]] = [
        ["List of approvals", None, None, None, None, None, None],
        HEADER,
    ]
    match = detect_header(rows, header_map)
    assert match is not None and match.end == 2
    assert match.mapping.score == 1.0


def test_detect_two_row_header(header_map: HeaderMap) -> None:
    top: list[str | None] = [
        "S.",
        "Name of",
        "Name of",
        "Indication",
        "Dosage",
        "Date of",
        "Permission",
    ]
    bottom: list[str | None] = [
        "No",
        "the Drug",
        "the Firm",
        "",
        "Form & Strength",
        "Approval",
        "No",
    ]
    match = detect_header([top, bottom, row("1", "X")], header_map)
    assert match is not None and match.end == 2
    assert {
        "product_name",
        "firm_name",
        "approval_date",
        "permission_number",
    } <= match.mapping.fields


def test_duplicate_field_is_reported(header_map: HeaderMap) -> None:
    header: list[str | None] = [
        "S. No",
        "Name of the Drug",
        "Drug name",
        "Date of Approval",
        "Permission No",
    ]
    match = detect_header([header], header_map)
    assert match is not None
    assert match.mapping.duplicate_fields == {"product_name": [1, 2]}


# --- stitching ----------------------------------------------------------------------


def test_wrapped_rows_are_joined(header_map: HeaderMap) -> None:
    result = stitch(
        [table([row("1", "Trastuzumab"), ["", "Injection", "", "and gastric cancer", "", "", ""]])],
        header_map,
    )
    assert len(result.rows) == 1
    values = result.rows[0].values
    assert values["product_name"] == "Trastuzumab Injection"
    assert values["indication"] == "Metastatic breast cancer and gastric cancer"
    assert result.rows[0].continuation_rows == 1


def test_table_continues_across_pages_with_and_without_header(header_map: HeaderMap) -> None:
    result = stitch(
        [
            table([row("1", "A")], page=1),
            table([row("2", "B")], page=2),  # repeated header (EC-P1B-01)
            table([row("3", "C")], page=3, header=False),  # no header, same width (EC-P1B-02)
        ],
        header_map,
    )
    assert [r.values["product_name"] for r in result.rows] == ["A", "B", "C"]
    assert [r.page_number for r in result.rows] == [1, 2, 3]


def test_record_split_across_pages_is_joined(header_map: HeaderMap) -> None:
    result = stitch(
        [
            table([row("1", "Pembrolizumab")], page=1),
            table([["", "", "", "or urothelial carcinoma", "", "", ""]], page=2, header=False),
        ],
        header_map,
    )
    assert len(result.rows) == 1
    assert result.rows[0].values["indication"].endswith("or urothelial carcinoma")


def test_record_cut_before_its_name_is_joined(header_map: HeaderMap) -> None:
    # Seen in the CT-18 list: serial and permission number at the bottom of one page,
    # name, firm and date at the top of the next.
    stub: list[str | None] = ["15", "", "", "", "(a) powder 75 mg", "", "Import 6200/05"]
    rest: list[str | None] = ["", "Omalizumab", "Novartis", "Asthma", "& 150 mg", "26-03-2021", ""]
    result = stitch(
        [table([row("14", "A"), stub], page=4), table([rest], page=5, header=False)], header_map
    )
    assert [r.values.get("serial_number") for r in result.rows] == ["14", "15"]
    joined = result.rows[1].values
    assert joined["product_name"] == "Omalizumab" and joined["approval_date"] == "26-03-2021"


def test_merged_cells_inherit_value(header_map: HeaderMap) -> None:
    second: list[str | None] = [
        "2",
        "Trastuzumab 150 mg",
        None,
        "Breast cancer",
        "150 mg vial",
        None,
        "P/2",
    ]
    result = stitch([table([row("1", "Trastuzumab 440 mg", firm="Biocon"), second])], header_map)
    assert len(result.rows) == 2
    assert result.rows[1].values["firm_name"] == "Biocon"
    assert set(result.rows[1].inherited) == {"firm_name", "approval_date"}


def test_section_titles_are_carried(header_map: HeaderMap) -> None:
    title: list[str | None] = ["Biosimilars", None, None, None, None, None, None]
    result = stitch([table([title, row("1", "X")])], header_map)
    assert result.rows[0].section == "Biosimilars"


def test_wrong_width_rows_and_orphan_tables_are_reported(header_map: HeaderMap) -> None:
    result = stitch(
        [
            PageTable(1, 0, [["a", "b"], ["c", "d"]]),
            table([row("1", "X"), ["2", "Y", "Z"]]),
        ],
        header_map,
    )
    kinds = [p.kind for p in result.problems]
    assert kinds == ["orphan_table", "row_width"]
    assert len(result.rows) == 1


def test_header_conflict_skips_table(header_map: HeaderMap) -> None:
    bad = PageTable(
        1, 0, [["S. No", "Name of the Drug", "Drug name", "Date of Approval"], ["1", "A", "B", "x"]]
    )
    result = stitch([bad], header_map)
    assert result.rows == [] and result.problems[0].kind == "header_conflict"


# --- extraction from real PDF bytes -----------------------------------------------


def test_extract_generated_pdf(tmp_path: Path, header_map: HeaderMap) -> None:
    path = make_table_pdf(
        tmp_path / "t.pdf",
        [
            [
                [
                    "1",
                    "Ipilimumab Injection",
                    "BMS India",
                    "Melanoma",
                    "50 mg/10 mL",
                    "12.03.2021",
                    "P/1",
                ]
            ],
            [
                [
                    "2",
                    "Nivolumab Injection",
                    "BMS India",
                    "Lung cancer",
                    "100 mg/10 mL",
                    "1-Feb-2022",
                    "P/2",
                ]
            ],
        ],
    )
    result = extract_pdf(path, header_map)
    assert result.page_count == 2 and result.pages_without_text == []
    assert all(t.strategy == "lines" and passes(t.quality) for t in result.tables)
    rows = stitch(result.tables, header_map).rows
    assert [r.values["permission_number"] for r in rows] == ["P/1", "P/2"]


def test_page_without_text_is_listed_for_ocr(tmp_path: Path) -> None:
    result = extract_pdf(make_blank_pdf(tmp_path / "scan.pdf"))
    assert result.pages_without_text == [1] and result.tables == []


def test_quality_score(header_map: HeaderMap) -> None:
    good = score_table([HEADER, row("1", "A")], header_map)
    sparse = score_table([["x", None, None], [None, None, None]], header_map)
    assert passes(good) and not passes(sparse)
    assert score_table([], header_map) == 0.0


def test_ocr_fallback_reports_missing_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ingestion.extract.ocr import ocr_pdf

    source = tmp_path / "scan.pdf"
    source.write_bytes(b"%PDF")
    monkeypatch.setattr("shutil.which", lambda _name: None)
    result = ocr_pdf(source, tmp_path / "ocr.pdf")
    assert not result.used_ocr
    assert result.path == source


def test_camelot_fallback_fails_cleanly_when_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ingestion.extract.camelot_extractor import CamelotUnavailable, extract_pdf

    monkeypatch.setitem(__import__("sys").modules, "camelot", None)
    with pytest.raises(CamelotUnavailable):
        extract_pdf(tmp_path / "missing.pdf")


# --- yearly new-drug lists ----------------------------------------------------------


def test_yearly_header_split_over_three_rows() -> None:
    # 2017 list: "Date of" above the header row, "issue" below it.
    yearly = load_header_map(CONFIG, "new_drugs_yearly")
    rows: list[list[str | None]] = [
        ["", "", "", "Date of"],
        ["S.No", "Name of drug", "Indication", ""],
        ["", "", "", "issue"],
        ["1", "Drug X", "Breast cancer", "06.01.17"],
    ]
    match = detect_header(rows, yearly)
    assert match is not None and match.end == 3
    assert {"product_name", "indication", "approval_date"} <= match.mapping.fields


def test_record_bands_merge_lines_around_a_centred_serial_number() -> None:
    from ingestion.extract.pdfplumber_extractor import merge_record_bands

    # Lines at y=0, 30 and 60 bound two records; each record's serial is in its middle.
    rows: list[list[str | None]] = [
        ["", "Osimertinib 40 mg", "", ""],
        ["19", "Film coated Tablets", "Lung cancer", "29.05.2017"],
        ["", "(Osimertinib Mesylate)", "after EGFR TKI", ""],
        ["", "Argatroban", "", ""],
        ["20", "Injection", "Thrombosis", "01.06.2017"],
    ]
    merged = merge_record_bands(rows, [1, 10, 20, 31, 40], [0, 30, 60])
    assert merged is not None
    new_rows, first = merged
    assert first == [0, 3]
    assert new_rows[0] == [
        "19",
        "Osimertinib 40 mg Film coated Tablets (Osimertinib Mesylate)",
        "Lung cancer after EGFR TKI",
        "29.05.2017",
    ]
    assert new_rows[1][1] == "Argatroban Injection"


def test_record_bands_never_merge_two_numbered_rows() -> None:
    from ingestion.extract.pdfplumber_extractor import merge_record_bands

    rows: list[list[str | None]] = [["1", "A"], ["2", "B"], ["", "B wraps"]]
    assert merge_record_bands(rows, [1, 10, 20], [0, 30]) is None
    # Only the band with two numbered rows is left alone; the others still merge.
    rows = [["3", "C"], ["", "C wraps"], ["4", "D"], ["5", "E"]]
    merged = merge_record_bands(rows, [1, 10, 31, 40], [0, 30, 60])
    assert merged is not None
    assert merged[0] == [["3", "C C wraps"], ["4", "D"], ["5", "E"]]
