"""Evaluation harness entry point (docs/eval.md §6).

    python evals/run_evals.py <suite|all> [--predictions OUT.jsonl] [--offline] [--fail-on-gate]

A suite is reported as "pass" or "fail" only when it actually ran against gold data.
Otherwise it is "not run" with the reason (docs/eval.md §7, EC-P6-19).

Implemented:
- extraction and tagging, scored against the JSONL written by
  `python -m ingestion.pipeline --dry-run`;
- parsing, retrieval, answers and safety (Phase 3), which run the query gold set
  (gold/queries/) through the search service against DATABASE_URL. The gold set names
  records by permission number, so the database must hold the dataset it was written
  for: `python -m evals.load_fixture` loads the fixture dataset into an EMPTY database.
  Offline, retrieval runs with keyword search and no parser, on the questions that
  keyword search can answer (`keyword_answerable`).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent
GOLD_DIR = ROOT / "gold"
THRESHOLDS = ROOT / "thresholds.yaml"

if str(ROOT.parent) not in sys.path:  # allow `python evals/run_evals.py` from the repo root
    sys.path.insert(0, str(ROOT.parent))

from evals.metrics import extraction_metrics, tagging_metrics  # noqa: E402

SUITES = (
    "extraction",
    "tagging",
    "normalisation",
    "nsq",
    "parsing",
    "retrieval",
    "answers",
    "quality",
    "safety",
    "perf",
)
LLM_SUITES = {"parsing", "answers", "quality", "safety"}
PHASES = ("P0", "P1", "P2", "P3", "P4", "P5", "P6")

Metric = Callable[[Iterable[dict[str, Any]], Iterable[dict[str, Any]]], dict[str, float]]
IMPLEMENTED: dict[str, Metric] = {"extraction": extraction_metrics, "tagging": tagging_metrics}
QUERY_SUITES = {"parsing", "retrieval", "answers", "safety"}
REPORTS_DIR = ROOT / "reports"


def read_jsonl(paths: Iterable[Path]) -> list[dict[str, Any]]:
    items = []
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                items.append(json.loads(line))
    return items


def gate_failures(suite: str, metrics: dict[str, float], thresholds: dict[str, Any]) -> list[str]:
    phase = thresholds.get("phase", "P0")
    failures = []
    for name, spec in (thresholds.get(suite) or {}).items():
        if PHASES.index(spec.get("from_phase", "P0")) > PHASES.index(phase):
            continue
        value = metrics.get(name)
        if value is None:
            failures.append(f"{name}: not computed")
            continue
        ok = value <= spec["gate"] if spec.get("mode") == "max" else value >= spec["gate"]
        if not ok:
            failures.append(f"{name}: {value:.3f} vs gate {spec['gate']}")
    return failures


def run_suite(
    suite: str, *, offline: bool, predictions: Path | None, gold_dir: Path = GOLD_DIR
) -> tuple[str, dict[str, float], list[str]]:
    if offline and suite in LLM_SUITES:
        return "not run: needs the LLM API (offline mode)", {}, []
    if suite in QUERY_SUITES:
        status, metrics = run_query_suite(suite, offline=offline, gold_dir=gold_dir)
        if status != "ran":
            return status, {}, []
        thresholds = yaml.safe_load(THRESHOLDS.read_text(encoding="utf-8")) or {}
        failures = gate_failures(suite, metrics, thresholds)
        return ("fail" if failures else "pass"), metrics, failures
    if suite not in IMPLEMENTED:
        return "not run: suite not implemented yet", {}, []
    gold_files = sorted((gold_dir / suite).glob("*.jsonl"))
    if not gold_files:
        return "not run: no gold data yet", {}, []
    if predictions is None or not predictions.exists():
        return "not run: no predictions (run the pipeline with --dry-run)", {}, []
    metrics = IMPLEMENTED[suite](read_jsonl(gold_files), read_jsonl([predictions]))
    thresholds = yaml.safe_load(THRESHOLDS.read_text(encoding="utf-8")) or {}
    failures = gate_failures(suite, metrics, thresholds)
    return ("fail" if failures else "pass"), metrics, failures


def run_query_suite(suite: str, *, offline: bool, gold_dir: Path) -> tuple[str, dict[str, float]]:
    gold_files = sorted((gold_dir / "queries").glob("*.jsonl"))
    if not gold_files:
        return "not run: no gold data yet", {}
    gold = read_jsonl(gold_files)

    from sqlalchemy.orm import Session

    from app.core.config import get_settings
    from app.core.db import get_engine
    from app.llm.client import make_client
    from evals.query_eval import dataset_loaded, run_queries
    from evals.query_metrics import (
        answer_metrics,
        parsing_metrics,
        retrieval_metrics,
        safety_metrics,
        scored_items,
    )

    try:
        settings = get_settings()
    except Exception as exc:
        return f"not run: settings unavailable ({type(exc).__name__}: set DATABASE_URL)", {}
    key = settings.groq_api_key.get_secret_value() if settings.groq_api_key else None
    llm = None if offline else make_client(key)
    if suite in LLM_SUITES and llm is None:
        return "not run: needs the LLM API (set GROQ_API_KEY)", {}
    try:
        session = Session(bind=get_engine())
        loaded = dataset_loaded(session, gold)
    except Exception as exc:
        return f"not run: database unavailable ({type(exc).__name__})", {}
    with session:
        if not loaded:
            return "not run: the gold set's dataset is not in the database", {}
        scored = scored_items(gold, parser_ran=llm is not None)
        if suite == "retrieval":
            metrics = retrieval_metrics(
                scored, run_queries(session, scored, settings, llm, answers=False)
            )
            metrics |= retrieval_metrics(
                scored,
                run_queries(session, scored, settings, llm, mode="keyword", answers=False),
                suffix="_keyword",
            )
            return "ran", metrics
        predictions = run_queries(session, scored, settings, llm)
        if suite == "parsing":
            return "ran", parsing_metrics(scored, predictions)
        if suite == "safety":
            return "ran", safety_metrics(scored, predictions)
        metrics = answer_metrics(scored, predictions)
        if llm is not None:
            from evals.judge import faithfulness, judge_answer, spot_check

            verdicts = [
                v
                for p in predictions
                if p["answer"] and p["answer"]["generated_by"] == "llm"
                for v in judge_answer(session, llm, p["answer"], model=settings.groq_answer_model)
            ]
            metrics |= faithfulness(verdicts)
            REPORTS_DIR.mkdir(exist_ok=True)
            out = REPORTS_DIR / "faithfulness_spot_check.jsonl"
            out.write_text(
                "".join(json.dumps(v, ensure_ascii=False) + "\n" for v in spot_check(verdicts)),
                encoding="utf-8",
            )
            print(f"Wrote {out} for a person to review (docs/eval.md §5.3).")
        return "ran", metrics


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run evaluation suites.")
    parser.add_argument("suite", choices=(*SUITES, "all"))
    parser.add_argument(
        "--predictions", type=Path, help="JSONL written by the pipeline's --dry-run."
    )
    parser.add_argument("--offline", action="store_true", help="Skip suites that need the LLM.")
    parser.add_argument(
        "--fail-on-gate", action="store_true", help="Exit 1 if any suite fails its gates."
    )
    parser.add_argument(
        "--require-run",
        action="store_true",
        help="Exit 1 unless the selected suite ran and passed its gates.",
    )
    args = parser.parse_args(argv)

    suites = SUITES if args.suite == "all" else (args.suite,)
    width = max(len(s) for s in suites)
    failed = []
    for suite in suites:
        status, metrics, failures = run_suite(
            suite, offline=args.offline, predictions=args.predictions
        )
        print(f"{suite.ljust(width)}  {status}")
        for name, value in metrics.items():
            print(f"{'':{width}}    {name}: {value:.3f}")
        for failure in failures:
            print(f"{'':{width}}    FAIL {failure}")
        if (args.fail_on_gate and status == "fail") or (args.require_run and status != "pass"):
            failed.append(suite)

    if failed:
        print(f"Required evaluation suites did not pass: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
