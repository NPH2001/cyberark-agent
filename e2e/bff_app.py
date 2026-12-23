"""ITSM BFF for the browser E2E run: the real ``/api/security`` routes, no scheduler or SDP.

Run with the ITSM backend's Python (its ``src`` on ``sys.path``)::

    python e2e/bff_app.py --port 18080 --db /tmp/e2e/itsm.db --approver http://127.0.0.1:18000

Every key comes from the environment the stack sets (``E2E_*``), all of them test values.
"""
from __future__ import annotations

import argparse
import os

import uvicorn
from itsm_agent.api import create_app
from itsm_agent.config import ItsmAgentSettings
from itsm_agent.security.gateway import HttpApprover
from itsm_agent.store import SnapshotStore, utcnow

#: Test accounts: username -> (role, scopes). Password: E2E_PASSWORD.
USERS = {
    "e2e_viewer": ("viewer", ["security"]),
    "e2e_operator": ("operator", ["security"]),
    "e2e_operator2": ("operator", ["security"]),
    "e2e_admin": ("admin", ["security"]),
    "e2e_noscope": ("admin", ["itsm"]),
}


def build(db: str, approver_url: str, timeout: float):
    env = os.environ
    settings = ItsmAgentSettings(
        _env_file=None,
        auth_token=env["E2E_ITSM_TOKEN"],
        db_path=db,
        cyberark_approver_url=approver_url,
        cyberark_approver_key=env["E2E_ROOT_API_KEY"],
        cyberark_approver_timeout=timeout,
        cyberark_reason_knowledge_enabled=True,
        cyberark_reason_admin_key=env["E2E_REASON_KEY"],
    )
    store = SnapshotStore(db)
    for name, (role, scopes) in USERS.items():
        if store.get_user_by_username(name) is None:
            store.create_user(name, env["E2E_PASSWORD"], role, utcnow(), scopes=scopes)
    approver = HttpApprover(
        approver_url, env["E2E_ROOT_API_KEY"], timeout,
        reason_key=env["E2E_REASON_KEY"],
    )
    return create_app(settings, store, approver=approver)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--approver", required=True)
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args()
    uvicorn.run(
        build(args.db, args.approver, args.timeout),
        host="127.0.0.1", port=args.port, log_level="warning",
    )
