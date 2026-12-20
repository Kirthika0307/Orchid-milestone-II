"""Measure search latency on the loaded dataset (Phase 2 exit criterion: p95 < 300 ms).

Read-only: it runs searches through the search service, with no HTTP and no LLM, against
the database in DATABASE_URL. Load the full dataset first (make ingest).

    python scripts/bench_search.py --rounds 20
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.db import _session_factory  # noqa: E402
from app.search.filters import SearchFilters, SearchRequest  # noqa: E402
from app.search.service import search  # noqa: E402

REQUESTS = [
    SearchRequest(),
    SearchRequest(query="trastuzumab biosimilar"),
    SearchRequest(query="Herceptin"),
    SearchRequest(query="pembrolizumab melanoma"),
    SearchRequest(query="Which drugs are approved for multiple myeloma?"),
    SearchRequest(filters=SearchFilters(cancer_types=["breast"], approval_year_min=2021)),
    SearchRequest(filters=SearchFilters(product_categories=["biosimilar"], origin="domestic")),
    SearchRequest(filters=SearchFilters(manufacturers=["Biocon"], dosage_forms=["vial"])),
    SearchRequest(filters=SearchFilters(active_ingredients=["trastuzamab"], strength="440 mg")),
    SearchRequest(query="lymphoma", page=2, page_size=10),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--target-ms", type=float, default=300.0)
    args = parser.parse_args()

    settings = get_settings()
    timings: list[float] = []
    with _session_factory()() as session:
        search(session, REQUESTS[0], settings)  # warm the name catalog cache
        for _ in range(args.rounds):
            for request in REQUESTS:
                start = time.perf_counter()
                search(session, request, settings)
                timings.append((time.perf_counter() - start) * 1000)
                session.rollback()
    p50 = statistics.median(timings)
    p95 = statistics.quantiles(timings, n=20)[-1]
    print(f"{len(timings)} searches: p50 {p50:.0f} ms, p95 {p95:.0f} ms, max {max(timings):.0f} ms")
    if p95 >= args.target_ms:
        print(f"FAIL: p95 is not under {args.target_ms:.0f} ms")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
