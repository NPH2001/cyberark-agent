"""Create (or fix) the ITSM admin account used by docker-compose.integration.yml.

Runs inside the itsm-agent image. The account gets scopes itsm + security so the CyberArk
tabs show; ``itsm-agent user create`` cannot set scopes. Local test account only.
"""
from __future__ import annotations

import os

from itsm_agent.store import SnapshotStore, utcnow

SCOPES = ["itsm", "security"]

db = os.environ["ITSM_AGENT_DB_PATH"]
username = os.environ.get("ITSM_ADMIN_USER", "admin")
password = os.environ["ITSM_ADMIN_PASSWORD"]

store = SnapshotStore(db)
try:
    user = store.get_user_by_username(username)
    if user is None:
        store.create_user(username, password, "admin", utcnow(), "Integration admin", scopes=SCOPES)
        print(f"created {username} (admin, scopes {','.join(SCOPES)})")
    else:
        store.update_user(user.id, role="admin", scopes=SCOPES)
        print(f"{username} exists: role admin, scopes {','.join(SCOPES)}")
finally:
    store.close()
