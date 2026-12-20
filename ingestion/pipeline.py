"""Pipeline entry point. Placeholder until Phase 1 (task P1.21).

Run with:  python -m ingestion.pipeline [--source SOURCE_ID] [--offline]
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ingest",
        description="Crawl, extract, normalise and tag CDSCO approval documents.",
    )
    parser.add_argument("--source", help="Only process this source_id from config/sources.yaml.")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Use the PDFs in tests/fixtures/pdfs only; do not contact CDSCO.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    build_parser().parse_args(argv)
    print("The ingestion pipeline is not implemented yet (Phase 1, task P1.21). Nothing was run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
