"""End-to-end dry run of the pipeline on generated PDFs (task P1.21), and eval scoring."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from evals.metrics import extraction_metrics, tagging_metrics
from evals.run_evals import run_suite
from ingestion.pipeline import PipelineError, main, run_dry
from tests.pdf_factory import make_table_pdf

CONFIG = Path("config")
TITLE = "CT-18 Approvals Jan, 2020 - June 2026"


def write_fixture(fixtures: Path) -> Path:
    return make_table_pdf(
        fixtures / "ct18_rdna" / f"{TITLE}.pdf",
        [
            [
                [
                    "1",
                    "Ipilimumab Injection",
                    "Bristol-Myers Squibb India Pvt. Ltd.",
                    "Unresectable or metastatic melanoma",
                    "50 mg/10 mL single-use vial",
                    "12.03.2021",
                    "BIO/CT-18/2021/0012",
                ],
                [
                    "2",
                    "Trastuzumab Injection",
                    "Biocon Biologics Ltd.",
                    "HER2-positive metastatic breast cancer",
                    "440 mg lyophilised powder",
                    "05.08.2022",
                    "BIO/CT-18/2022/0045",
                ],
            ],
            [
                [
                    "3",
                    "Insulin Glargine Injection",
                    "Biocon Biologics Ltd.",
                    "Diabetes mellitus",
                    "100 IU/mL prefilled syringe",
                    "1-Feb-2023",
                    "BIO/CT-18/2023/0101",
                ],
                ["", "", "", "in adults and children", "", "", ""],
                [
                    "4",
                    "Rituximab Injection",
                    "Some Firm Ltd",
                    "Rheumatoid arthritis",
                    "500 mg/50 mL",
                    "10.10.2023",
                    "",
                ],
                [
                    "5",
                    "Bevacizumab Injection",
                    "Some Firm Ltd",
                    "Metastatic colorectal cancer",
                    "100 mg/4 mL",
                    "01.08.2026",
                    "BIO/CT-18/2026/0200",
                ],
            ],
        ],
    )


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture()
def dry_run(tmp_path: Path) -> list[dict[str, Any]]:
    fixtures = tmp_path / "fixtures"
    write_fixture(fixtures)
    out = tmp_path / "out.jsonl"
    summary = run_dry(
        config_dir=CONFIG,
        fixtures_dir=fixtures,
        storage_dir=tmp_path / "raw",
        source_ids=["ct18_rdna"],
        offline=True,
        out_path=out,
        today=date(2026, 12, 20),
    )
    assert summary.failed_sources == {}
    return lines(out)


def records(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {i["product_name"]: i for i in items if i["type"] == "record"}


def test_dry_run_extracts_normalises_and_tags(dry_run: list[dict[str, Any]]) -> None:
    by_name = records(dry_run)
    assert set(by_name) == {
        "Ipilimumab Injection",
        "Trastuzumab Injection",
        "Insulin Glargine Injection",
        "Bevacizumab Injection",
    }
    ipi = by_name["Ipilimumab Injection"]
    assert ipi["approval_date"] == "2021-03-12" and ipi["origin"] == "imported"
    assert ipi["is_oncology"] and ipi["cancer_types"] == ["melanoma_skin"]
    assert ipi["strength"][0]["per_unit"] == "mL"
    assert (
        by_name["Insulin Glargine Injection"]["indication"]
        == "Diabetes mellitus in adults and children"
    )
    assert not by_name["Insulin Glargine Injection"]["is_oncology"]
    assert by_name["Trastuzumab Injection"]["page_number"] == 1
    assert by_name["Insulin Glargine Injection"]["page_number"] == 2


def test_review_items(dry_run: list[dict[str, Any]]) -> None:
    reviews = [i for i in dry_run if i["type"] == "review"]
    reasons = [r["reason"] for r in reviews]
    # Rituximab has no permission number: held back from records, sent to review.
    assert any("missing permission number" in r for r in reasons)
    # Bevacizumab's date is after the document's period: loaded, but flagged.
    assert any("outside the document's period" in r for r in reasons)
    assert dry_run[-1]["type"] == "summary" and dry_run[-1]["records"] == 4


def test_record_keys_are_stable(tmp_path: Path, dry_run: list[dict[str, Any]]) -> None:
    fixtures = tmp_path / "again"
    write_fixture(fixtures)
    out = tmp_path / "again.jsonl"
    run_dry(
        config_dir=CONFIG,
        fixtures_dir=fixtures,
        storage_dir=tmp_path / "raw",
        source_ids=["ct18_rdna"],
        offline=True,
        out_path=out,
        today=date(2026, 12, 20),
    )
    first = {i["record_key"] for i in dry_run if i["type"] == "record"}
    second = {i["record_key"] for i in lines(out) if i["type"] == "record"}
    assert first == second


def test_offline_without_fixtures_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="fixture PDFs"):
        run_dry(
            config_dir=CONFIG,
            fixtures_dir=tmp_path / "none",
            storage_dir=tmp_path,
            source_ids=[],
            offline=True,
            out_path=tmp_path / "o.jsonl",
            today=date(2026, 12, 20),
        )
    assert (
        main(
            [
                "--offline",
                "--fixtures-dir",
                str(tmp_path / "none"),
                "--dry-run",
                str(tmp_path / "o.jsonl"),
            ]
        )
        == 2
    )


def test_unknown_source_is_rejected(tmp_path: Path) -> None:
    assert main(["--source", "nope", "--dry-run", str(tmp_path / "o.jsonl"), "--offline"]) == 2


# --- eval scoring --------------------------------------------------------------------


def test_extraction_metrics_against_synthetic_gold(dry_run: list[dict[str, Any]]) -> None:
    ipi = records(dry_run)["Ipilimumab Injection"]
    sha = ipi["document_sha256"]
    gold = [
        {
            "document_sha256": sha,
            "page_number": 1,
            "expected": {
                "product_name": "Ipilimumab Injection",
                "firm_name_raw": "Bristol-Myers Squibb India Pvt. Ltd.",
                "approval_date": "2021-03-12",
                "permission_number": "BIO/CT-18/2021/0012",
            },
        },
        {
            "document_sha256": sha,
            "page_number": 1,
            "expected": {
                "product_name": "Trastuzumab Injection",
                "firm_name_raw": "Biocon Biologics Ltd.",
                "approval_date": "2022-08-06",
                "permission_number": "BIO/CT-18/2022/0045",
            },
        },  # one wrong field
        {
            "document_sha256": sha,
            "page_number": 1,
            "expected": {
                "product_name": "Missing Drug",
                "firm_name_raw": "Nobody",
                "approval_date": "2020-01-01",
                "permission_number": "NONE",
            },
        },
    ]
    metrics = extraction_metrics(gold, dry_run)
    assert metrics["row_recall"] == pytest.approx(2 / 3)
    assert metrics["row_precision"] == 1.0
    assert metrics["key_field_exact"] == pytest.approx(7 / 8)


def test_tagging_metrics_against_synthetic_gold(dry_run: list[dict[str, Any]]) -> None:
    by_name = records(dry_run)
    gold = [
        {
            "record_key": by_name["Ipilimumab Injection"]["record_key"],
            "expected": {
                "is_oncology": True,
                "oncology_role": "treatment",
                "cancer_types": ["melanoma_skin"],
            },
        },
        {
            "record_key": by_name["Insulin Glargine Injection"]["record_key"],
            "expected": {"is_oncology": False},
        },
        {
            "record_key": by_name["Bevacizumab Injection"]["record_key"],
            "expected": {"is_oncology": True, "cancer_types": ["colorectal", "liver"]},
        },
    ]
    metrics = tagging_metrics(gold, dry_run)
    assert metrics["oncology_precision"] == 1.0 and metrics["oncology_recall"] == 1.0
    assert metrics["cancer_type_micro_f1"] == pytest.approx(0.8)


def test_harness_never_passes_without_gold(tmp_path: Path) -> None:
    status, metrics, _ = run_suite("extraction", offline=True, predictions=None, gold_dir=tmp_path)
    assert status.startswith("not run") and metrics == {}


def test_harness_scores_and_applies_gates(tmp_path: Path, dry_run: list[dict[str, Any]]) -> None:
    predictions = tmp_path / "pred.jsonl"
    predictions.write_text("\n".join(json.dumps(i) for i in dry_run), encoding="utf-8")
    gold_dir = tmp_path / "gold"
    (gold_dir / "tagging").mkdir(parents=True)
    key = records(dry_run)["Insulin Glargine Injection"]["record_key"]
    (gold_dir / "tagging" / "g.jsonl").write_text(
        json.dumps({"record_key": key, "expected": {"is_oncology": True}}), encoding="utf-8"
    )
    status, _, failures = run_suite(
        "tagging", offline=True, predictions=predictions, gold_dir=gold_dir
    )
    assert status == "fail" and any("oncology_recall" in f for f in failures)


def test_camelot_fills_only_pages_pdfplumber_found_no_table(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # On the real CT-18 list, replacing low-scoring pdfplumber pages with Camelot's
    # versions split words on almost every page ("I pilimumab").
    from ingestion.extract import camelot_extractor
    from ingestion.extract.headers import load_header_map
    from ingestion.extract.pdfplumber_extractor import PageTable
    from ingestion.pipeline import DocumentInput, _camelot_fallback

    def table(page: int, method: str, quality: float = 0.1) -> PageTable:
        return PageTable(page, 0, [["a", "b"]], method=method, quality=quality)

    monkeypatch.setattr(
        camelot_extractor, "extract_pdf", lambda path: [table(1, "camelot"), table(2, "camelot")]
    )
    doc = DocumentInput("ct18_rdna", "u", "t", tmp_path / "x.pdf", "0" * 64, 1)
    header_map = load_header_map(Path(__file__).resolve().parents[2] / "config", "ct18_rdna")

    result = _camelot_fallback(doc, [table(1, "pdfplumber", 0.05)], header_map, page_count=2)
    assert [(t.page_number, t.method) for t in result] == [(1, "pdfplumber"), (2, "camelot")]

    unchanged = [table(1, "pdfplumber"), table(2, "pdfplumber")]
    assert _camelot_fallback(doc, unchanged, header_map, page_count=2) == unchanged


def test_documents_tsv_gives_local_pdfs_their_cdsco_address(tmp_path: Path) -> None:
    from ingestion.pipeline import fixture_documents

    folder = tmp_path / "new_drugs_yearly"
    folder.mkdir()
    (folder / "a.pdf").write_bytes(b"%PDF-1.4 a")
    (folder / "b.pdf").write_bytes(b"%PDF-1.4 b")
    (folder / "documents.tsv").write_text(
        "# file\turl\ttitle\n"
        "a.pdf\thttps://cdsco.gov.in/x/List%20A.pdf\tList of new drugs approved in 2025\n",
        encoding="utf-8",
    )
    docs = {d.path.name: d for d in fixture_documents(tmp_path, "new_drugs_yearly")}
    assert docs["a.pdf"].url == "https://cdsco.gov.in/x/List%20A.pdf"
    assert docs["a.pdf"].title == "List of new drugs approved in 2025"
    assert docs["b.pdf"].url.startswith("file:")  # not listed: keeps its local address
