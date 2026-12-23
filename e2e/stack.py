"""Start the isolated E2E stack on 127.0.0.1 and stop it again.

Browser -> ITSM frontend (vite preview of the production build) -> ITSM BFF -> CyberArk Agent
-> Fake CyberArk + Fake ITSupport. Every key is a random test value made for this run; no
production host is ever configured (the agent itself refuses non-allowlisted simulation hosts).

Environment:
    E2E_ROOT_PYTHON   Python with requirements-dev.txt installed (default: this interpreter)
    E2E_ITSM_PYTHON   Python with the ITSM backend's dependencies (default: this interpreter)
    ITSM_AGENT_REPO   checkout of itsm-agent (default: ../itsm-agent next to this repo)
    E2E_BFF_TIMEOUT   seconds the BFF waits for the agent (default 5)

Run by hand: ``python e2e/stack.py`` (Ctrl+C stops it).
"""
from __future__ import annotations

import os
import secrets
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
ITSM = Path(os.environ.get("ITSM_AGENT_REPO", ROOT.parent / "itsm-agent")).resolve()

PORTS = {"cyberark": 18100, "itsupport": 18200, "agent": 18000, "bff": 18080, "web": 14173}


def url(name: str) -> str:
    return f"http://127.0.0.1:{PORTS[name]}"


@dataclass
class Stack:
    workdir: Path
    env: dict[str, str]
    procs: list[subprocess.Popen] = field(default_factory=list)

    @property
    def password(self) -> str:
        return self.env["E2E_PASSWORD"]

    def sim(self, method: str, path: str, **kwargs) -> dict:
        target = url("itsupport") if path.startswith("itsupport:") else url("cyberark")
        resp = httpx.request(method, target + path.removeprefix("itsupport:"), timeout=10, **kwargs)
        resp.raise_for_status()
        return resp.json()

    def sim_state(self) -> dict:
        return self.sim("GET", "/sim/state")

    def confirms(self) -> dict[str, int]:
        return {k: v["confirm_count"] for k, v in self.sim_state()["requests"].items()}

    def audit(self) -> list[dict]:
        import json

        path = self.workdir / "audit.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def reset(self) -> None:
        """Fresh fake state and an empty audit log (the agent re-reads the file each call)."""
        self.sim("POST", "/sim/reset")
        self.sim("POST", "/sim/e2e/confirm-delay", json={"seconds": 0})
        self.sim("POST", "itsupport:/sim/reset")
        (self.workdir / "audit.jsonl").write_text("", encoding="utf-8")
        (self.workdir / "classifier.json").unlink(missing_ok=True)  # back to "disabled"
        reasons = self.workdir / "reasons.db"
        if reasons.exists():
            db = sqlite3.connect(reasons)
            db.execute("DELETE FROM security_reason_knowledge")
            db.execute("DELETE FROM security_reason_feedback")
            db.commit()
            db.close()
        feedback = self.workdir / "ai-feedback.db"
        if feedback.exists():
            db = sqlite3.connect(feedback)
            db.execute("DELETE FROM ai_review_feedback")
            db.commit()
            db.close()

    def script_classifier(self, *queue: str, default: str = "completed") -> None:
        """Next answers of the reason classifier (see ``e2e/agent_app.py``)."""
        import json

        path = self.workdir / "classifier.json"
        path.write_text(json.dumps({"queue": list(queue), "default": default}), encoding="utf-8")

    def classifier_calls(self) -> int:
        import json

        path = self.workdir / "classifier.json"
        return json.loads(path.read_text(encoding="utf-8")).get("calls", 0) if path.exists() else 0

    def reason_rows(self, table: str = "security_reason_feedback") -> list[dict]:
        db = sqlite3.connect(self.workdir / "reasons.db")
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute(f"SELECT * FROM {table}")]  # noqa: S608 - test table name
        finally:
            db.close()

    def stop(self) -> None:
        for proc in reversed(self.procs):
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
        for proc in self.procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


def _wait(target: str, proc: subprocess.Popen, log: Path, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{target} exited early:\n{log.read_text(errors='replace')[-3000:]}")
        try:
            httpx.get(target, timeout=1)
            return
        except httpx.HTTPError:
            time.sleep(0.25)
    raise RuntimeError(f"{target} did not start:\n{log.read_text(errors='replace')[-3000:]}")


def start(workdir: Path | None = None, *, build: bool = True) -> Stack:
    workdir = workdir or Path(tempfile.mkdtemp(prefix="cyberark-e2e-"))
    root_py = os.environ.get("E2E_ROOT_PYTHON", sys.executable)
    itsm_py = os.environ.get("E2E_ITSM_PYTHON", sys.executable)
    token = lambda: secrets.token_urlsafe(24)  # noqa: E731
    keys = {
        "E2E_ROOT_API_KEY": token(), "E2E_REASON_KEY": token(),
        "E2E_ITSM_TOKEN": token(), "E2E_PASSWORD": "e2e-" + token(),
    }
    base = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **keys}
    agent_env = {
        **base, "PYTHONPATH": str(ROOT), "ENVIRONMENT": "simulation",
        "CYBERARK_BASE_URL": url("cyberark"), "CYBERARK_USERNAME": "e2e-user",
        "CYBERARK_PASSWORD": token(), "ITSUPPORT_BASE_URL": url("itsupport"),
        "ITSUPPORT_TOKEN": token(), "ITSUPPORT_CHANGE_PATH": "changes/{id}",
        "ITSUPPORT_AUTH_HEADER": "Authorization", "ITSUPPORT_AUTH_SCHEME": "Bearer",
        "TIMEZONE": "UTC", "POLICY_MAX_DURATION_MINUTES": "960",
        "EXCLUDED_SAFES": "Root_Safe,Domain_Admin_Safe",
        "APPROVED_CR_STATUSES": "Approved,Implement,Scheduled",
        "AUDIT_LOG_PATH": str(workdir / "audit.jsonl"),
        "API_KEY": keys["E2E_ROOT_API_KEY"],
        "REASON_KNOWLEDGE_PATH": str(workdir / "reasons.db"),
        "REASON_KNOWLEDGE_AUDIT_PATH": str(workdir / "reasons.audit.jsonl"),
        "REASON_KNOWLEDGE_ADMIN_API_KEY": keys["E2E_REASON_KEY"],
        "AI_REVIEW_ENABLED": "false",
        "CYBERARK_REJECT_ENABLED": "true",
        "AI_REVIEW_FEEDBACK_PATH": str(workdir / "ai-feedback.db"),
        "AUTO_REVIEW_DB_PATH": str(workdir / "auto-review.db"),
        "AUTO_REVIEW_INTERVAL_SECONDS": "10",
        "E2E_CLASSIFIER_FILE": str(workdir / "classifier.json"),
    }
    if build:
        subprocess.run(["npm", "run", "build"], cwd=ITSM / "frontend", check=True,
                       stdout=subprocess.DEVNULL)
    commands = [
        ("cyberark", [root_py, "-m", "uvicorn", "e2e.fake_cyberark_e2e:app"], agent_env, ROOT,
         url("cyberark") + "/sim/state"),
        ("itsupport", [root_py, "-m", "uvicorn", "simulator.fake_itsupport:app"], agent_env, ROOT,
         url("itsupport")),
        ("agent", [root_py, "-m", "uvicorn", "e2e.agent_app:app"], agent_env, ROOT,
         url("agent") + "/health"),
        ("bff", [itsm_py, str(ROOT / "e2e" / "bff_app.py"), "--db", str(workdir / "itsm.db"),
                 "--approver", url("agent"),
                 "--timeout", os.environ.get("E2E_BFF_TIMEOUT", "5")],
         {**base, "PYTHONPATH": str(ITSM / "backend" / "src")}, ROOT, url("bff") + "/api/auth/me"),
        ("web", ["npx", "vite", "preview", "--strictPort", "--host", "127.0.0.1"],
         {**base, "ITSM_AGENT_API": url("bff")}, ITSM / "frontend", url("web")),
    ]
    stack = Stack(workdir, {**keys, "WORKDIR": str(workdir)})
    try:
        for name, cmd, env, cwd, ready in commands:
            port_args = ["--port", str(PORTS[name])]
            if name in {"cyberark", "itsupport", "agent"}:
                port_args += ["--host", "127.0.0.1", "--log-level", "warning"]
            log = workdir / f"{name}.log"
            proc = subprocess.Popen(cmd + port_args, cwd=cwd, env=env,
                                    stdout=log.open("w"), stderr=subprocess.STDOUT)
            stack.procs.append(proc)
            _wait(ready, proc, log)  # any HTTP answer (even 404) means it listens
        return stack
    except Exception:
        stack.stop()
        raise


if __name__ == "__main__":
    running = start()
    print(f"E2E stack up: {url('web')} (workdir {running.workdir}); Ctrl+C stops it")
    try:
        signal.pause()
    finally:
        running.stop()
