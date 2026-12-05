"""Measure request latency while a calculation runs on a local Archie server."""

import argparse
import json
import math
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def summarise(samples: list[float]) -> dict:
    """Return linearly interpolated percentiles for the collected seconds."""
    values = sorted(samples)

    def percentile(fraction: float) -> float:
        if not values:
            return 0.0
        position = (len(values) - 1) * fraction
        lower = math.floor(position)
        upper = math.ceil(position)
        return values[lower] + (values[upper] - values[lower]) * (position - lower)

    return {"n": len(values), "p50": percentile(0.5), "p95": percentile(0.95),
            "max": values[-1] if values else 0.0}


def get_json(url: str, timeout: float) -> dict:
    with urlopen(url, timeout=timeout) as response:
        return json.load(response)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--phase", default="full")
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("--seconds must be positive")

    base = f"http://127.0.0.1:{args.port}"
    query = urlencode({"project_id": args.project_id})
    body = json.dumps({"project_id": args.project_id, "phase": args.phase,
                       "reviewer": "Latency bench"}).encode("utf-8")
    request = Request(base + "/api/job-calculation", data=body,
                      headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(request, timeout=min(args.seconds, 10)) as response:
        started_job = json.load(response)

    endpoints = {"/api/projects": [], "/api/job-status": []}
    deadline = time.monotonic() + args.seconds
    next_sample = time.monotonic()
    status = started_job.get("status", "unknown")
    while status in {"queued", "running", "stopping"} and time.monotonic() < deadline:
        delay = next_sample - time.monotonic()
        if delay > 0:
            time.sleep(min(delay, max(0, deadline - time.monotonic())))
        if time.monotonic() >= deadline:
            break
        for endpoint in endpoints:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            url = base + endpoint + ("?" + query if endpoint == "/api/job-status" else "")
            start = time.perf_counter()
            get_json(url, remaining)
            endpoints[endpoint].append(time.perf_counter() - start)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        status = get_json(base + "/api/job-calculation?" + query, remaining).get("status", "unknown")
        next_sample += 0.5

    for endpoint, samples in endpoints.items():
        result = summarise(samples)
        print(f"{endpoint} n={result['n']} p50={result['p50']:.3f} "
              f"p95={result['p95']:.3f} max={result['max']:.3f}")
    print(f"job status={status}")
    return 0 if status == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
