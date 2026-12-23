"""Fixtures of the browser E2E run (``pytest e2e``): one isolated stack per session.

Needs ``playwright`` (pip) and a Chromium build; skipped when Playwright is missing.
``E2E_CHROMIUM`` points at a Chromium/headless-shell executable when the one Playwright
expects is not installed; ``PLAYWRIGHT_NODEJS_PATH`` at a Node.js when the bundled one
cannot run on this machine.
"""
from __future__ import annotations

import os
import re

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")

from e2e import stack as e2e_stack  # noqa: E402

CSRF = {"X-ITSM-Agent": "1"}


@pytest.fixture(scope="session")
def stack():
    running = e2e_stack.start(build=os.environ.get("E2E_SKIP_BUILD") != "1")
    yield running
    running.stop()


@pytest.fixture(autouse=True)
def fresh(stack):
    stack.reset()
    yield


@pytest.fixture(scope="session")
def browser():
    with playwright_api.sync_playwright() as p:
        executable = os.environ.get("E2E_CHROMIUM") or None
        launched = p.chromium.launch(executable_path=executable)
        yield launched
        launched.close()


class Session:
    """One signed-in person: a browser page plus the BFF calls they could make by hand."""

    def __init__(self, browser, stack, username: str, viewport=None):
        self.context = browser.new_context(
            base_url=e2e_stack.url("web"), viewport=viewport or {"width": 1366, "height": 900}
        )
        self.page = self.context.new_page()
        self.requests: list[tuple[str, str]] = []
        self.page.on("request", lambda r: self.requests.append((r.method, r.url)))
        resp = self.context.request.post(
            "/api/auth/login", data={"username": username, "password": stack.password},
            headers=CSRF,
        )
        assert resp.status == 200, resp.text()

    def open(self, tab: str):
        self.page.goto(f"/#{tab}")
        return self.page

    def api(self, method: str, path: str, **kwargs):
        return self.context.request.fetch(path, method=method, headers=CSRF, **kwargs)

    def calls(self, pattern: str) -> list[tuple[str, str]]:
        return [(m, u) for m, u in self.requests if re.search(pattern, u)]

    def close(self):
        self.context.close()


@pytest.fixture
def login(browser, stack):
    opened: list[Session] = []

    def make(username: str, **kwargs) -> Session:
        session = Session(browser, stack, username, **kwargs)
        opened.append(session)
        return session

    yield make
    for session in opened:
        session.close()
