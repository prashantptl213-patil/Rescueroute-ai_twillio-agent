"""Phase 8 live check: follow a booking through the dispatch lifecycle via the operator API.

    backend/.venv/Scripts/python docs/build-log/phase_08_dispatch/dispatch_check.py [--reference RR-XXXXXX] [--minutes 8]

Uses DASHBOARD_TOKEN from .env (never printed). Without --reference it follows
the most recent booking. Checks that the API refuses requests without the
token, then polls until the simulated provider completes the job.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))

import httpx  # noqa: E402

from app.config import Settings  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    parser.add_argument("--reference")
    parser.add_argument("--minutes", type=float, default=8.0)
    args = parser.parse_args()
    settings = Settings()
    if settings.dashboard_token is None:
        print("DASHBOARD_TOKEN is not set in .env")
        return 2
    auth = {"Authorization": f"Bearer {settings.dashboard_token.get_secret_value()}"}
    results: dict[str, bool] = {}
    with httpx.Client(base_url=args.backend, timeout=10) as http:
        results["API refuses requests without the operator token"] = http.get("/api/bookings").status_code == 401
        reference = args.reference
        if reference is None:
            items = http.get("/api/bookings", params={"limit": 1}, headers=auth).json()["items"]
            if not items:
                print("No bookings yet: run docs/build-log/phase_05_agent_tools/booking_sim.py first")
                return 2
            reference = items[0]["reference"]
        detail = http.get(f"/api/bookings/{reference}", headers=auth).json()
        print(f"Following {reference}: {detail['service']} by {detail['provider_name']}, quoted ETA "
              f"{detail['eta_minutes']} min, status {detail['status']}")  # fmt: skip
        seen = [detail["status"]]
        started = time.monotonic()
        while seen[-1] not in ("COMPLETED", "CANCELLED", "FAILED"):
            if time.monotonic() - started > args.minutes * 60:
                break
            time.sleep(3)  # shorter than uvicorn's 5 s keep-alive, so the pooled connection stays usable
            try:
                current = http.get(f"/api/bookings/{reference}", headers=auth).json()["status"]
            except httpx.TransportError:
                continue
            if current != seen[-1]:
                print(f"  +{time.monotonic() - started:6.0f} s  {seen[-1]} -> {current}")
                seen.append(current)
        detail = http.get(f"/api/bookings/{reference}", headers=auth).json()
        print("History:")
        for h in detail["history"]:
            print(f"  {h['at'][11:19]}  {h['from'] or '-':<12} -> {h['to']:<12} by {h['by']}")
        results["simulated provider completed the job"] = detail["status"] == "COMPLETED"
        results["every step recorded in the status history"] = [h["to"] for h in detail["history"]][-5:] == [
            "ASSIGNED",
            "EN_ROUTE",
            "ARRIVED",
            "IN_PROGRESS",
            "COMPLETED",
        ]
        if detail["status"] == "COMPLETED":  # never send a cancellation for a booking that is still active
            late = http.post(
                f"/api/bookings/{reference}/status", json={"status": "CANCELLED", "note": "check"}, headers=auth
            )
            results["a completed booking cannot be cancelled (409)"] = late.status_code == 409
    print()
    for name, ok in results.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
