"""Concurrent API benchmark for Phase 6 latency targets."""

from __future__ import annotations

import argparse
import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any


def request_json(
    url: str, *, body: dict[str, Any] | None = None, api_key: str | None = None
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    if api_key:
        headers["X-API-Key"] = api_key
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=60) as response:
        return json.loads(response.read())


def percentile95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * 0.95) - 1)] if ordered else float("inf")


def run_case(
    base_url: str, query: str, include_answer: bool, deadline: float, users: int
) -> tuple[list[float], int]:
    durations: list[float] = []
    errors = 0
    lock = threading.Lock()

    def worker() -> None:
        nonlocal errors
        while time.monotonic() < deadline:
            started = time.perf_counter()
            try:
                request_json(
                    f"{base_url}/api/search",
                    body={
                        "query": query,
                        "filters": {},
                        "page": 1,
                        "page_size": 20,
                        "include_answer": include_answer,
                    },
                )
                elapsed = (time.perf_counter() - started) * 1000
                with lock:
                    durations.append(elapsed)
            except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
                with lock:
                    errors += 1

    with ThreadPoolExecutor(max_workers=users) as pool:
        futures = [pool.submit(worker) for _ in range(users)]
        for future in futures:
            future.result()
    return durations, errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--users", type=int, default=20)
    parser.add_argument("--duration-seconds", type=int, default=60)
    parser.add_argument("--query", default="Which trastuzumab approvals are listed?")
    args = parser.parse_args()
    if args.users != 20:
        parser.error("Phase 6 acceptance testing requires exactly 20 concurrent users.")
    if args.duration_seconds < 1:
        parser.error("--duration-seconds must be positive.")
    base_url = args.url.rstrip("/")
    key = os.environ.get("ADMIN_API_KEY")
    before: float | None = None
    if key:
        try:
            before = float(
                request_json(f"{base_url}/admin/metrics", api_key=key)["estimated_llm_cost_usd"]
            )
        except (urllib.error.URLError, KeyError, TypeError, ValueError):
            print("Warning: could not read initial LLM cost metrics.")

    cases: dict[str, tuple[list[float], int]] = {}
    for name, include_answer in (("search", False), ("search_with_answer", True)):
        cases[name] = run_case(
            base_url,
            args.query,
            include_answer,
            time.monotonic() + args.duration_seconds,
            args.users,
        )
    report: dict[str, Any] = {"users": args.users, "cases": {}}
    failed = False
    answer_requests = 0
    for name, (durations, errors) in cases.items():
        p95 = percentile95(durations)
        target = 500 if name == "search" else 10_000
        report["cases"][name] = {
            "requests": len(durations),
            "errors": errors,
            "p95_ms": round(p95, 2),
            "target_ms": target,
        }
        if name == "search_with_answer":
            answer_requests = len(durations)
        if not durations or errors or p95 >= target:
            failed = True

    if key and before is not None:
        try:
            after = float(
                request_json(f"{base_url}/admin/metrics", api_key=key)["estimated_llm_cost_usd"]
            )
            report["estimated_llm_cost_usd_per_1000_answer_requests"] = (
                round(max(0, after - before) * 1000 / answer_requests, 4)
                if answer_requests
                else None
            )
        except (urllib.error.URLError, KeyError, TypeError, ValueError):
            report["llm_cost_estimate"] = "unavailable"
    else:
        report["llm_cost_estimate"] = "set ADMIN_API_KEY to read token metrics"
    print(json.dumps(report, indent=2))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
