"""Fake PVWA for the browser E2E run: the simulator plus a few test-only controls.

Runs only on 127.0.0.1 for ``e2e/stack.py``. Nothing here is part of the product or the
simulation compose profile; the extra routes live under ``/sim/e2e``.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, Request

from simulator.fake_cyberark import FakeRequest, app, state

#: Seconds Confirm waits before it confirms (the side effect still happens after the wait).
_confirm_delay = {"seconds": 0.0}


@app.middleware("http")
async def delay_confirm(request: Request, call_next):
    if request.url.path.endswith("/Confirm") and _confirm_delay["seconds"] > 0:
        # Only this call waits; other calls to the fake are still served meanwhile.
        await asyncio.sleep(_confirm_delay["seconds"])
    return await call_next(request)


@app.post("/sim/e2e/confirm-delay")
def set_confirm_delay(payload: dict[str, float]) -> dict[str, float]:
    _confirm_delay["seconds"] = float(payload.get("seconds", 0))
    return dict(_confirm_delay)


@app.post("/sim/e2e/seed")
def seed(payload: dict[str, Any]) -> dict[str, int]:
    """Add (or with ``replace`` swap in) pending requests, e.g. 500 for a benchmark."""
    if payload.get("replace"):
        state.requests = {}
    now = datetime.now(UTC).replace(microsecond=0)
    for item in payload.get("requests", []):
        start = now + timedelta(minutes=int(item.get("start_in_minutes", 30)))
        end = start + timedelta(minutes=int(item.get("duration_minutes", 60)))
        state.requests[item["request_id"]] = FakeRequest(
            item["request_id"], item.get("requester", "tester"), item.get("safe", "App_Safe"),
            item.get("account", "svc_app"), item["reason"], start, end,
            status=item.get("status", "Pending"),
        )
    return {"pending": sum(r.status.lower() == "pending" for r in state.requests.values())}


@app.post("/sim/e2e/requests/{request_id}")
def change_request(request_id: str, payload: dict[str, str]) -> dict[str, str]:
    """Change a request behind the approver's back (another operator, a new reason...)."""
    found = state.requests.get(request_id)
    if found is None:
        raise HTTPException(404, "request not found")
    for name in ("reason", "status"):
        if name in payload:
            setattr(found, name, payload[name])
    return {"request_id": request_id, "status": found.status, "reason": found.reason}
