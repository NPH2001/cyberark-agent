"""Walk every hop of the integration stack and print what each one answered.

  1. cyberark-agent /health                      (approver is up)
  2. cyberark-agent /capabilities  + API key     (the key ITSM uses is accepted)
  3. frontend -> ITSM BFF /api/auth/login        (nginx proxy + ITSM backend + seeded account)
  4. frontend -> BFF /api/security/capabilities  (BFF reached the agent with its key)
  5. frontend -> BFF /api/security/pending       (BFF -> agent -> fake PVWA, real data)

Standard library only; exits 1 at the first broken hop.
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.request

AGENT = os.environ["APPROVER_URL"].rstrip("/")
KEY = os.environ["APPROVER_API_KEY"]
WEB = os.environ["FRONTEND_URL"].rstrip("/")
USER = os.environ["ITSM_ADMIN_USER"]
PASSWORD = os.environ["ITSM_ADMIN_PASSWORD"]

opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
)


def call(method: str, url: str, headers: dict | None = None, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace")[:300]


def step(n: int, label: str, method: str, url: str, **kw):
    status, body = call(method, url, **kw)
    ok = 200 <= status < 300
    print(f"[{'OK ' if ok else 'ERR'}] {n}. {label}: HTTP {status}")
    if not ok:
        print(f"      {body}")
        sys.exit(1)
    return body


def wait_frontend(seconds: int = 120) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            urllib.request.urlopen(WEB + "/", timeout=3)
            return
        except Exception:
            time.sleep(2)
    print(f"[ERR] frontend {WEB} did not answer in {seconds}s")
    sys.exit(1)


wait_frontend()
print("Browser -> frontend -> itsm-agent (BFF) -> approver -> fake PVWA / fake ITSupport\n")

health = step(1, "approver /health", "GET", f"{AGENT}/health")
print(f"      {health}")
caps = step(2, "approver /capabilities (API key)", "GET", f"{AGENT}/capabilities",
            headers={"X-API-Key": KEY})
print(f"      {caps}")
csrf = {"X-ITSM-Agent": "1"}
me = step(3, f"BFF login as {USER} (via nginx)", "POST", f"{WEB}/api/auth/login",
          headers=csrf, body={"username": USER, "password": PASSWORD})
who = (me or {}).get("user", me) if isinstance(me, dict) else {}
print(f"      role={who.get('role')} scopes={who.get('scopes')}")
bff_caps = step(4, "BFF /api/security/capabilities", "GET",
                f"{WEB}/api/security/capabilities", headers=csrf)
print(f"      {bff_caps}")
pending = step(5, "BFF /api/security/pending (BFF -> agent -> fake PVWA)", "GET",
               f"{WEB}/api/security/pending", headers=csrf)
items = pending if isinstance(pending, list) else (
    pending.get("items") or pending.get("requests") or pending.get("pending") or []
    if isinstance(pending, dict) else []
)
print(f"      {len(items)} pending request(s)")
for item in items[:10]:
    if isinstance(item, dict):
        rid = item.get("request_id") or item.get("RequestID") or item.get("id")
        print(f"        - {rid}  safe={item.get('safe') or item.get('SafeName')}")
if not items:
    print(f"      raw: {json.dumps(pending, ensure_ascii=False)[:300]}")

print(f"\nAll hops connected. Open http://localhost:{os.environ.get('ITSM_PORT', '8080')} "
      f"and sign in as {USER}.")
