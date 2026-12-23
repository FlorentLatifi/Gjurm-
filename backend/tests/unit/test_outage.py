"""What the API says while its database is down (ADR-039)."""

from __future__ import annotations

import re
import socketserver
import struct
import threading
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from gjurme.api.app import create_app
from gjurme.config import Settings
from gjurme.db.outage import RETRY_LATER, RETRY_SOON, outage_retry_after

QUOTA = "Your account or project has exceeded the quota. Upgrade your plan to increase limits."


def error(reason: str, statement: str | None = None, *, dropped: bool = False) -> OperationalError:
    return OperationalError(
        statement, None, psycopg.OperationalError(reason), connection_invalidated=dropped
    )


def test_a_used_up_month_is_asked_again_later_a_lost_connection_soon() -> None:
    assert outage_retry_after(error(f"connection failed: ERROR:  {QUOTA}")) == RETRY_LATER
    assert outage_retry_after(error("connection refused")) == RETRY_SOON
    assert outage_retry_after(error("server closed", "SELECT 1", dropped=True)) == RETRY_SOON


def test_a_query_that_ran_too_long_is_not_an_outage() -> None:
    assert outage_retry_after(error("canceling statement due to timeout", "SELECT 1")) is None


class _RefusingPostgres(socketserver.BaseRequestHandler):
    """Speaks just enough of PostgreSQL's protocol to refuse a login as Neon does."""

    def handle(self) -> None:
        while True:
            size = struct.unpack("!i", self.request.recv(4))[0]
            code = struct.unpack("!i", self.request.recv(size - 4)[:4])[0]
            if code not in (80877103, 80877104):  # not a request for TLS or GSS encryption
                break
            self.request.sendall(b"N")
        fields = f"SERROR\0VERROR\0CXX000\0M{QUOTA}\0\0".encode()
        self.request.sendall(b"E" + struct.pack("!i", len(fields) + 4) + fields)


@pytest.fixture
def stopped() -> Iterator[TestClient]:
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), _RefusingPostgres) as server:
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        engine = create_engine(f"postgresql+psycopg://reader:hunter2@127.0.0.1:{port}/news")
        app = create_app(Settings(_env_file=None), sessionmaker[Session](engine))
        yield TestClient(app, raise_server_exceptions=False)
        server.shutdown()


@pytest.mark.parametrize(
    "path", ["/api/v1/status", "/api/v1/stories", "/api/v1/stories/1", "/api/share/sitemap.xml"]
)
def test_a_stopped_database_is_a_503_that_says_when_to_ask_again(
    stopped: TestClient, path: str
) -> None:
    resp = stopped.get(path)
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == str(RETRY_LATER)
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.json()["error"]["code"] == "database_unavailable"
    # neither the address of the database nor the state of the account is the reader's business
    assert not any(word in resp.text for word in ("127.0.0.1", "reader", "hunter2", "quota"))


def test_workflows_that_retry_do_not_wait_out_an_outage() -> None:
    """curl --retry obeys Retry-After: without a limit the uptime monitor would sleep half an
    hour per try instead of telling the owner."""
    workflows = Path(__file__).parents[3] / ".github/workflows"
    calls = [
        line.strip()
        for file in workflows.glob("*.yml")
        for line in file.read_text().splitlines()
        if re.search(r"\bcurl .*--retry \d", line)
    ]
    assert calls and [c for c in calls if "--retry-max-time" not in c] == []
