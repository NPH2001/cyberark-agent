"""Stateful fake CyberArk PVWA used by the simulation compose profile."""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI, Header, HTTPException


@dataclass
class FakeRequest:
    request_id: str
    requester: str
    safe: str
    account: str
    reason: str
    start: datetime
    end: datetime
    status: str = "Pending"
    confirm_count: int = 0
    reject_count: int = 0
    last_confirm_reason: str = ""
    last_reject_reason: str = ""

    def as_pvwa(self) -> dict[str, Any]:
        return {
            "requestId": self.request_id,
            "requestor": self.requester,
            "safeName": self.safe,
            "accountName": self.account,
            "requestorReason": self.reason,
            "accessFrom": int(self.start.timestamp()),
            "accessTo": int(self.end.timestamp()),
            "status": self.status,
        }


@dataclass
class FakeCyberArkState:
    requests: dict[str, FakeRequest] = field(default_factory=dict)
    token: str = ""
    login_count: int = 0
    get_count: int = 0
    list_count: int = 0
    faults: dict[str, str] = field(default_factory=dict)

    def reset(self) -> None:
        now = datetime.now(UTC).replace(microsecond=0)
        self.requests = {
            "req-approve-001": FakeRequest(
                "req-approve-001", "alice", "App_Safe", "svc_app",
                "Thực hiện golive theo change CHG-123456 để xử lý lỗi timeout trên nginx",
                now + timedelta(minutes=30), now + timedelta(minutes=90),
            ),
            "req-vague-001": FakeRequest(
                "req-vague-001", "bob", "App_Safe", "svc_app",
                "Cần quyền root để xử lý hệ thống",
                now + timedelta(minutes=30), now + timedelta(minutes=90),
            ),
            "req-excluded-001": FakeRequest(
                "req-excluded-001", "carol", "Root_Safe", "root",
                "restart service nginx do lỗi timeout port 443",
                now + timedelta(minutes=30), now + timedelta(minutes=90),
            ),
            "req-no-cr-001": FakeRequest(
                "req-no-cr-001", "dan", "App_Safe", "svc_app",
                "restart service nginx do lỗi timeout port 443",
                now + timedelta(minutes=30), now + timedelta(minutes=90),
            ),
            "req-confirmed-001": FakeRequest(
                "req-confirmed-001", "erin", "App_Safe", "svc_app",
                "restart service nginx do lỗi timeout port 443",
                now + timedelta(minutes=30), now + timedelta(minutes=90),
                status="Confirmed",
            ),
        }
        self.token = ""
        self.login_count = 0
        self.get_count = 0
        self.list_count = 0
        self.faults = {}

    def fault(self, operation: str) -> str | None:
        mode = self.faults.get(operation)
        if mode == "once":
            self.faults.pop(operation, None)
            return "http_401" if operation == "auth" else "http_500"
        return mode


state = FakeCyberArkState()
state.reset()
app = FastAPI(title="Fake CyberArk PVWA")


def _fault(operation: str) -> None:
    mode = state.fault(operation)
    if mode == "timeout":
        time.sleep(30)
    if mode in {"http_401", "expired_token"}:
        raise HTTPException(401, "simulated expired token")
    if mode == "http_404":
        raise HTTPException(404, "simulated not found")
    if mode == "http_429":
        raise HTTPException(429, "simulated rate limit")
    if mode == "http_500":
        raise HTTPException(500, "simulated upstream failure")
    if mode == "malformed_json":
        raise HTTPException(500, "simulated malformed response")


@app.post("/PasswordVault/API/auth/CyberArk/Logon")
def logon(payload: dict[str, Any]) -> str:
    _fault("logon")
    if not payload.get("username") or not payload.get("password"):
        raise HTTPException(401, "invalid credentials")
    state.login_count += 1
    state.token = secrets.token_urlsafe(24)
    return state.token


def _check_auth(authorization: str | None) -> None:
    _fault("auth")
    if not authorization or authorization != state.token:
        raise HTTPException(401, "invalid token")


@app.get("/PasswordVault/API/IncomingRequests")
def list_requests(onlywaiting: str = "true", authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _fault("list")
    _check_auth(authorization)
    state.list_count += 1
    values = list(state.requests.values())
    if onlywaiting.lower() == "true":
        values = [r for r in values if r.status.lower() == "pending"]
    return {"IncomingRequests": [r.as_pvwa() for r in values]}


@app.get("/PasswordVault/API/IncomingRequests/{request_id}")
def get_request(request_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _fault("get")
    _check_auth(authorization)
    state.get_count += 1
    request = state.requests.get(request_id)
    if request is None:
        raise HTTPException(404, "request not found")
    return request.as_pvwa()


@app.post("/PasswordVault/API/IncomingRequests/{request_id}/Confirm")
def confirm(request_id: str, payload: dict[str, Any], authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _fault("confirm")
    _check_auth(authorization)
    request = state.requests.get(request_id)
    if request is None:
        raise HTTPException(404, "request not found")
    if request.status.lower() != "pending":
        raise HTTPException(409, "request is no longer pending")
    request.status = "Confirmed"
    request.confirm_count += 1
    request.last_confirm_reason = str(payload.get("reason", ""))
    return {"requestId": request_id, "status": request.status}


@app.post("/PasswordVault/API/IncomingRequests/{request_id}/Reject")
def reject(request_id: str, payload: dict[str, Any], authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _fault("reject")
    _check_auth(authorization)
    request = state.requests.get(request_id)
    if request is None:
        raise HTTPException(404, "request not found")
    if request.status.lower() != "pending":
        raise HTTPException(409, "request is no longer pending")
    request.status = "Rejected"
    request.reject_count += 1
    request.last_reject_reason = str(payload.get("reason", ""))
    return {"requestId": request_id, "status": request.status}


@app.post("/sim/reset")
def reset() -> dict[str, str]:
    state.reset()
    return {"status": "reset"}


@app.post("/sim/scenarios/{scenario}")
def scenario(scenario: str) -> dict[str, Any]:
    state.reset()
    if scenario == "approve-with-cr":
        return {"request_id": "req-approve-001"}
    if scenario == "confirm-failure":
        state.faults["confirm"] = "http_500"
        return {"request_id": "req-approve-001"}
    if scenario == "token-expired-once":
        state.faults["auth"] = "once"
        return {"request_id": "req-approve-001"}
    if scenario == "batch":
        return {"request_ids": list(state.requests)}
    raise HTTPException(404, "unknown simulation scenario")


@app.post("/sim/faults")
def set_fault(payload: dict[str, str]) -> dict[str, Any]:
    operation = payload.get("operation", "")
    mode = payload.get("mode", "")
    if operation not in {"logon", "auth", "list", "get", "confirm", "reject"}:
        raise HTTPException(422, "unknown operation")
    state.faults[operation] = mode
    return {"operation": operation, "mode": mode}


@app.get("/sim/state")
def simulation_state() -> dict[str, Any]:
    return {
        "login_count": state.login_count,
        "get_count": state.get_count,
        "list_count": state.list_count,
        "requests": {
            key: {
                "status": value.status,
                "confirm_count": value.confirm_count,
                "last_confirm_reason": value.last_confirm_reason,
                "reject_count": value.reject_count,
                "last_reject_reason": value.last_reject_reason,
            }
            for key, value in state.requests.items()
        },
        "faults": state.faults,
    }
