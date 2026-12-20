"""Evaluation harness entry point (docs/eval.md §6).

    python evals/run_evals.py <suite|all> [--predictions OUT.jsonl] [--offline] [--fail-on-gate]

A suite is reported as "pass" or "fail" only when it actually ran against gold data.
Otherwise it is "not run" with the reason (docs/eval.md §7, EC-P6-19).

Implemented: extraction and tagging, scored against the JSONL written by
`python -m ingestion.pipeline --dry-run`.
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
        if status == "fail":
            failed.append(suite)

    if failed and args.fail_on_gate:
        print(f"Gate failures: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
