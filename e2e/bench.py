"""Browser benchmark of the CyberArk screens on production builds, before and after a change.

    python e2e/bench.py --baseline-dist /path/to/old/frontend --runs 20 --out result.json

Starts the isolated E2E stack (current BFF and agent), serves the current frontend and, when
given, a second frontend checkout (its ``dist`` built beforehand) against the same BFF, then
times each journey ``--runs`` times on the same data:

* ``pending-N``: open the approval tab with N pending requests until the visible rows are drawn;
* ``history-10000``: open the decision log over 10 000 audit lines until the first page is drawn.

Per run it records the total time, the API time seen by the browser (Resource Timing), the
render time after the API answered, the API requests and their body bytes. Separately it
times the BFF and the agent with direct HTTP calls, so the layers can be told apart.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from e2e import stack as e2e_stack  # noqa: E402

CSRF = {"X-ITSM-Agent": "1"}
REASON = "Thực hiện golive theo change CHG-123456 để xử lý lỗi timeout trên nginx"


def seed_pending(stack, count: int) -> None:
    stack.sim("POST", "/sim/e2e/seed", json={"replace": True, "requests": [
        {"request_id": f"bench-{i:04d}", "requester": f"user{i}", "reason": REASON}
        for i in range(count)
    ]})


def seed_audit(stack, count: int) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    check = {"name": "eligibility", "passed": True, "detail": "ok", "source": "policy",
             "code": None, "evidence": None}
    with (stack.workdir / "audit.jsonl").open("w", encoding="utf-8") as f:
        for i in range(count):
            f.write(json.dumps({
                "ts": (start + timedelta(seconds=i)).isoformat(), "actor": "bench via ai-approver",
                "request_id": f"bench-{i:05d}", "outcome": "ESCALATE", "status": "EVALUATED",
                "applied": False, "event": "decision", "checks": [check],
            }) + "\n")


def pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * len(ordered) + 0.5) - 1))]


def summary(values: list[float]) -> dict[str, float]:
    return {"median": round(statistics.median(values), 1), "p95": round(pct(values, 0.95), 1),
            "min": round(min(values), 1), "max": round(max(values), 1)}


READY = """([selector, count]) => {
  const rows = document.querySelectorAll(selector).length;
  return rows >= count ? performance.now() : false;
}"""

API_TIMING = """(pattern) => performance.getEntriesByType('resource')
  .filter(e => e.name.includes(pattern))
  .map(e => ({ start: e.startTime, end: e.responseEnd, bytes: e.encodedBodySize }))"""


def journey(browser, base: str, password: str, tab: str, selector: str, rows: int, api: str):
    context = browser.new_context(base_url=base, viewport={"width": 1366, "height": 900})
    try:
        login = context.request.post("/api/auth/login", headers=CSRF,
                                     data={"username": "e2e_admin", "password": password})
        assert login.status == 200, login.text()
        page = context.new_page()
        calls: list[str] = []
        page.on("request", lambda r: "/api/" in r.url and calls.append(r.url))
        page.goto(f"/#{tab}", wait_until="commit")
        ready = page.wait_for_function(READY, arg=[selector, rows], polling="raf", timeout=60_000)
        ready_at = ready.json_value()
        timings = page.evaluate(API_TIMING, api)
        assert timings, f"no {api} request seen"
        first = timings[0]
        result = {
            "total_ms": ready_at, "boot_ms": first["start"], "api_ms": first["end"] - first["start"],
            "render_ms": ready_at - first["end"], "api_requests": len(calls),
            "target_requests": sum(api in c for c in calls), "api_bytes": first["bytes"],
        }
        if tab == "access-approval" and rows == 50:
            # Local paging must not ask the BFF again.
            before = len(calls)
            next_page = page.get_by_role("button", name="Trang sau")
            if next_page.count():
                next_page.click()
                page.wait_for_timeout(300)
                result["requests_on_local_page_change"] = len(calls) - before
        return result
    finally:
        context.close()


def layer_times(stack, runs: int, path_agent: str, path_bff: str) -> dict[str, dict[str, float]]:
    agent = httpx.Client(base_url=e2e_stack.url("agent"),
                         headers={"X-API-Key": stack.env["E2E_ROOT_API_KEY"]}, timeout=60)
    bff = httpx.Client(base_url=e2e_stack.url("bff"), timeout=60)
    bff.post("/api/auth/login", headers=CSRF,
             json={"username": "e2e_admin", "password": stack.password}).raise_for_status()
    out = {}
    for name, client, path in (("agent", agent, path_agent), ("bff_total", bff, path_bff)):
        values = []
        for _ in range(runs):
            t0 = time.perf_counter()
            client.get(path).raise_for_status()
            values.append((time.perf_counter() - t0) * 1000)
        out[name] = summary(values)
    out["bff_overhead_median"] = round(out["bff_total"]["median"] - out["agent"]["median"], 1)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline-dist", help="frontend directory of the old build (has dist/)")
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright

    stack = e2e_stack.start(build=os.environ.get("E2E_SKIP_BUILD") != "1")
    procs = []
    variants = {"current": e2e_stack.url("web")}
    try:
        if args.baseline_dist:
            log = stack.workdir / "web-baseline.log"
            procs.append(subprocess.Popen(
                ["npx", "vite", "preview", "--strictPort", "--host", "127.0.0.1", "--port", "14174"],
                cwd=args.baseline_dist, env={**os.environ, "ITSM_AGENT_API": e2e_stack.url("bff")},
                stdout=log.open("w"), stderr=subprocess.STDOUT,
            ))
            e2e_stack._wait("http://127.0.0.1:14174", procs[-1], log)
            variants["baseline"] = "http://127.0.0.1:14174"

        results: dict = {"runs": args.runs, "scenarios": {}, "layers": {}}
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("E2E_CHROMIUM") or None)
            for count in (50, 500):
                seed_pending(stack, count)
                results["layers"][f"pending-{count}"] = layer_times(
                    stack, args.runs, "/requests/pending", "/api/security/pending")
                # Variants take turns run by run, so a slower minute of the machine hits both.
                scenario = results["scenarios"].setdefault(f"pending-{count}", {})
                for _ in range(args.runs):
                    for name, base in variants.items():
                        rows = count if name == "baseline" else min(count, 50)
                        scenario.setdefault(name, []).append(journey(
                            browser, base, stack.password, "access-approval",
                            "table.access-table tbody tr", rows, "/api/security/pending"))
            seed_audit(stack, 10_000)
            results["layers"]["history-10000"] = layer_times(
                stack, args.runs, "/decisions?limit=50&offset=0",
                "/api/security/decisions?page=1&page_size=50")
            scenario = results["scenarios"].setdefault("history-10000", {})
            for _ in range(args.runs):
                for name, base in variants.items():
                    scenario.setdefault(name, []).append(journey(
                        browser, base, stack.password, "access-decisions",
                        ".table-panel tbody tr", 50, "/api/security/decisions"))
            browser.close()

        report = {"runs": args.runs, "layers": results["layers"], "scenarios": {}}
        for scenario, by_variant in results["scenarios"].items():
            report["scenarios"][scenario] = {}
            for name, runs in by_variant.items():
                report["scenarios"][scenario][name] = {
                    key: summary([r[key] for r in runs])
                    for key in ("total_ms", "boot_ms", "api_ms", "render_ms")
                } | {
                    "api_requests": max(r["api_requests"] for r in runs),
                    "target_requests": max(r["target_requests"] for r in runs),
                    "api_bytes": runs[0]["api_bytes"],
                    **({"requests_on_local_page_change": max(
                        r.get("requests_on_local_page_change", 0) for r in runs)}
                       if any("requests_on_local_page_change" in r for r in runs) else {}),
                }
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
    finally:
        for proc in procs:
            proc.terminate()
        stack.stop()


if __name__ == "__main__":
    main()
