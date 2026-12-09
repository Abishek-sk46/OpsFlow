"""
Standalone benchmark suite for OpsFlow AI Agent Orchestration.

Note on Rate Limiting:
    By default, DRF ScopedRateThrottle limits `POST /api/agent/query` (`agent_query`)
    to 20 requests/minute. Running both suites (20 + 50 requests) back-to-back against
    a local server will trigger HTTP 429 Too Many Requests unless you temporarily raise
    `REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["agent_query"]` (e.g., to `"1000/min"`)
    during local benchmarking.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import statistics
import sys
import time
import uuid

import httpx


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_values) - 1)
    if f == c:
        return sorted_values[f]
    return sorted_values[f] + (sorted_values[c] - sorted_values[f]) * (k - f)


def run_latency_suite(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    payload: dict,
    expected_status: int,
    label: str,
    count: int = 20,
) -> dict:
    latencies_ms: list[float] = []
    expected_count = 0
    rate_limited_count = 0
    error_count = 0

    for _ in range(count):
        req_headers = {
            **headers,
            "Idempotency-Key": f"bench-{uuid.uuid4()}",
        }
        start = time.perf_counter()
        resp = client.post(url, json=payload, headers=req_headers)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        latencies_ms.append(elapsed_ms)

        if resp.status_code == expected_status:
            expected_count += 1
        elif resp.status_code == 429:
            rate_limited_count += 1
        else:
            error_count += 1

    sorted_lat = sorted(latencies_ms)
    stats = {
        "label": label,
        "count": count,
        "expected_status": expected_status,
        "expected_pct": (expected_count / count) * 100.0 if count else 0.0,
        "rate_limited": rate_limited_count,
        "errors": error_count,
        "p50": percentile(sorted_lat, 50),
        "p95": percentile(sorted_lat, 95),
        "min": min(sorted_lat) if sorted_lat else 0.0,
        "max": max(sorted_lat) if sorted_lat else 0.0,
        "mean": statistics.mean(sorted_lat) if sorted_lat else 0.0,
    }

    print(f"\n=== {label} ({count} sequential requests) ===")
    print(f"  p50:  {stats['p50']:.2f} ms")
    print(f"  p95:  {stats['p95']:.2f} ms")
    print(f"  min:  {stats['min']:.2f} ms")
    print(f"  max:  {stats['max']:.2f} ms")
    print(f"  HTTP {expected_status}: {expected_count}/{count} ({stats['expected_pct']:.1f}%)")
    if rate_limited_count:
        print(
            f"  [WARN] HTTP 429 Too Many Requests: {rate_limited_count}/{count} "
            "(raise `agent_query` throttle rate for full local benchmarks)"
        )
    if error_count:
        print(f"  [WARN] Other unexpected responses: {error_count}/{count}")

    return stats


def run_concurrency_idempotency_suite(
    base_url: str,
    headers: dict[str, str],
    num_keys: int = 10,
    repeats_per_key: int = 5,
    max_workers: int = 25,
) -> dict:
    url = f"{base_url.rstrip('/')}/api/agent/query"
    keys = [f"bench-idem-{i}-{uuid.uuid4()}" for i in range(num_keys)]
    work_items = [key for _ in range(repeats_per_key) for key in keys]
    total = len(work_items)
    payload = {
        "message": "Create a GitHub issue for checkout latency spike",
        "agent": "github_agent",
    }

    limits = httpx.Limits(max_connections=max_workers * 2, max_keepalive_connections=max_workers)
    results = []

    def send_one(idem_key: str) -> dict:
        req_headers = {**headers, "Idempotency-Key": idem_key}
        resp = client.post(url, json=payload, headers=req_headers)
        request_id = None
        try:
            body = resp.json()
            request_id = (body.get("result") or {}).get("request_id") or (
                body.get("meta") or {}
            ).get("request_id")
        except Exception:
            pass
        return {
            "status_code": resp.status_code,
            "request_id": request_id,
            "replay": resp.headers.get("X-Idempotent-Replay", "").lower() == "true",
        }

    wall_start = time.perf_counter()
    with httpx.Client(timeout=30.0, limits=limits) as client:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(send_one, key) for key in work_items]
            for future in as_completed(futures):
                results.append(future.result())
    wall_seconds = time.perf_counter() - wall_start

    count_5xx = sum(1 for r in results if r["status_code"] >= 500)
    count_429 = sum(1 for r in results if r["status_code"] == 429)
    unique_request_ids = {r["request_id"] for r in results if r["request_id"]}
    replay_count = sum(1 for r in results if r["replay"])

    summary = {
        "total": total,
        "count_5xx": count_5xx,
        "count_429": count_429,
        "unique_request_ids": len(unique_request_ids),
        "replay_count": replay_count,
        "wall_seconds": wall_seconds,
    }

    print(
        f"\n=== Concurrency & Idempotency Benchmark "
        f"({total} concurrent requests / {num_keys} unique keys) ==="
    )
    print(f"  Total requests:           {total}")
    print(f"  5xx responses:            {count_5xx}")
    if count_429:
        print(
            f"  [WARN] 429 responses:     {count_429} "
            "(raise `agent_query` throttle rate for full concurrency benchmarks)"
        )
    print(f"  Unique request_ids:       {len(unique_request_ids)} (expected {num_keys})")
    print(f"  X-Idempotent-Replay=true: {replay_count} (expected {total - num_keys})")
    print(f"  Wall-clock duration:      {wall_seconds:.3f} s")

    return summary


def print_markdown_summary(latency_suites: list[dict], concurrency: dict) -> None:
    print("\n## Benchmark Summary\n")
    print("| Suite | Requests | p50 (ms) | p95 (ms) | min (ms) | max (ms) | Success % | 429s |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for s in latency_suites:
        print(
            f"| {s['label']} | {s['count']} | {s['p50']:.2f} | {s['p95']:.2f} | "
            f"{s['min']:.2f} | {s['max']:.2f} | {s['expected_pct']:.1f}% | {s['rate_limited']} |"
        )

    print("\n| Concurrency Metric | Value |")
    print("| --- | ---: |")
    print(f"| Total Requests | {concurrency['total']} |")
    print(f"| 5xx Errors | {concurrency['count_5xx']} |")
    print(f"| 429 Rate Limited | {concurrency['count_429']} |")
    print(f"| Unique `request_id`s | {concurrency['unique_request_ids']} |")
    print(f"| `X-Idempotent-Replay: true` | {concurrency['replay_count']} |")
    print(f"| Wall-clock Duration (s) | {concurrency['wall_seconds']:.3f} |")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run OpsFlow latency and concurrency/idempotency benchmarks."
    )
    parser.add_argument(
        "--base-url",
        default="http://localhost:8000",
        help="Base URL of the running OpsFlow server (default: http://localhost:8000)",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("OPSFLOW_BENCHMARK_TOKEN"),
        help="DRF Token for Authorization header (or set OPSFLOW_BENCHMARK_TOKEN)",
    )
    parser.add_argument(
        "--compare-sync",
        action="store_true",
        help="Also benchmark synchronous runbook queries (document_agent) for comparison",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.token:
        print(
            "Error: DRF auth token is required. Pass --token or set OPSFLOW_BENCHMARK_TOKEN.",
            file=sys.stderr,
        )
        return 1

    headers = {
        "Authorization": f"Token {args.token}",
        "Content-Type": "application/json",
    }
    query_url = f"{args.base_url.rstrip('/')}/api/agent/query"

    latency_suites: list[dict] = []
    with httpx.Client(timeout=60.0) as client:
        latency_suites.append(
            run_latency_suite(
                client=client,
                url=query_url,
                headers=headers,
                payload={
                    "message": "Create a GitHub issue for checkout latency spike",
                    "agent": "github_agent",
                },
                expected_status=202,
                label="Async 202 Accepted (github_agent)",
                count=20,
            )
        )

        if args.compare_sync:
            latency_suites.append(
                run_latency_suite(
                    client=client,
                    url=query_url,
                    headers=headers,
                    payload={
                        "message": "List my operational runbooks",
                        "agent": "document_agent",
                    },
                    expected_status=200,
                    label="Sync 200 OK (document_agent)",
                    count=20,
                )
            )

    concurrency_stats = run_concurrency_idempotency_suite(
        base_url=args.base_url,
        headers=headers,
    )

    print_markdown_summary(latency_suites, concurrency_stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
