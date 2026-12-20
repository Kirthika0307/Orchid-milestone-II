"""Evaluation harness entry point (docs/eval.md §6).

Phase 0 version: it finds the gold sets for each suite and reports every suite that
has no gold data, or no implementation yet, as "not run". It never reports a suite
as passed unless it actually ran (docs/eval.md §7, EC-P6-19). Metric code is added
suite by suite from Phase 1.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

GOLD_DIR = Path(__file__).resolve().parent / "gold"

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

# Suites that need the LLM API; skipped with --offline.
LLM_SUITES = {"parsing", "answers", "quality", "safety"}

# Suites with metric code. Empty until Phase 1.
IMPLEMENTED: dict[str, object] = {}


def _gold_files(suite: str) -> list[Path]:
    return sorted((GOLD_DIR / suite).glob("*.jsonl"))


def run_suite(suite: str, offline: bool) -> str:
    """Return the suite status: 'pass', 'fail' or 'not run: <reason>'."""
    if offline and suite in LLM_SUITES:
        return "not run: needs the LLM API (offline mode)"
    if suite not in IMPLEMENTED:
        return "not run: suite not implemented yet"
    if not _gold_files(suite):
        return "not run: no gold data yet"
    raise NotImplementedError(suite)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run evaluation suites.")
    parser.add_argument("suite", choices=(*SUITES, "all"))
    parser.add_argument("--offline", action="store_true", help="Skip suites that need the LLM.")
    parser.add_argument(
        "--fail-on-gate", action="store_true", help="Exit non-zero if any suite fails its gates."
    )
    args = parser.parse_args(argv)

    suites = SUITES if args.suite == "all" else (args.suite,)
    results = {suite: run_suite(suite, args.offline) for suite in suites}

    width = max(len(s) for s in results)
    for suite, result in results.items():
        print(f"{suite.ljust(width)}  {result}")

    failed = [s for s, r in results.items() if r == "fail"]
    if failed and args.fail_on_gate:
        print(f"Gate failures: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
