"""Stateful fake ITSupport API used by the simulation compose profile."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import FastAPI, HTTPException, Header

app = FastAPI(title="Fake ITSupport")

_now = datetime.now(timezone.utc).replace(microsecond=0)
_changes: dict[str, dict[str, Any]] = {
    "123456": {
        "id": "123456",
        "status": {"name": "Implementing"},
        "approval_status": {"name": "Approved"},
        "scheduled_start_time": {"value": str(int((_now + timedelta(minutes=15)).timestamp() * 1000))},
        "scheduled_end_time": {"value": str(int((_now + timedelta(hours=3)).timestamp() * 1000))},
    },
    "draft-001": {
        "id": "draft-001",
        "status": {"name": "Planning"},
        "approval_status": {"name": "Pending"},
        "scheduled_start_time": {"value": str(int((_now + timedelta(minutes=15)).timestamp() * 1000))},
        "scheduled_end_time": {"value": str(int((_now + timedelta(hours=3)).timestamp() * 1000))},
    },
    "narrow-001": {
        "id": "narrow-001",
        "status": {"name": "Implementing"},
        "approval_status": {"name": "Approved"},
        "scheduled_start_time": {"value": str(int((_now + timedelta(minutes=15)).timestamp() * 1000))},
        "scheduled_end_time": {"value": str(int((_now + timedelta(minutes=45)).timestamp() * 1000))},
    },
}
_fault_mode = "none"


def _fault() -> None:
    if _fault_mode == "timeout":
        time.sleep(30)
    if _fault_mode == "http_401":
        raise HTTPException(401, "simulated invalid token")
    if _fault_mode == "http_429":
        raise HTTPException(429, "simulated rate limit")
    if _fault_mode == "http_500":
        raise HTTPException(500, "simulated upstream failure")
    if _fault_mode == "malformed_json":
        raise HTTPException(500, "simulated malformed response")


@app.get("/changes/{change_id}")
def get_change(change_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _fault()
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    change = _changes.get(change_id)
    if change is None:
        raise HTTPException(404, "change request not found")
    return change


@app.post("/sim/reset")
def reset() -> dict[str, str]:
    global _fault_mode
    _fault_mode = "none"
    return {"status": "reset"}


@app.post("/sim/faults")
def set_fault(payload: dict[str, str]) -> dict[str, str]:
    global _fault_mode
    mode = payload.get("mode", "none")
    if mode not in {"none", "timeout", "http_401", "http_429", "http_500", "malformed_json"}:
        raise HTTPException(422, "unknown fault mode")
    _fault_mode = mode
    return {"mode": _fault_mode}


@app.put("/sim/changes/{change_id}")
def upsert_change(change_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    _changes[change_id] = {"id": change_id, **payload}
    return _changes[change_id]
