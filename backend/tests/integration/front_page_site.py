"""The site as Vercel runs it, on a clock of its own: function instances that come and go, the
shared cache they reach over HTTP, the CDN's copies, the pipeline's runs and a database that
falls asleep (ADR-044). The app, its SQL and Vercel's cache client are the real ones."""

from __future__ import annotations

import json
import threading
import time as real_time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from gjurme.api import budget as rb
from gjurme.api import front_page, security
from gjurme.api.app import create_app
from gjurme.config import Settings
from gjurme.pipeline.front_page import refresh

SLEEP = 300  # Neon's
EVERY = 1800


class Clock:
    """Stands in for the ``time`` module."""

    def __init__(self) -> None:
        self.now = real_time.time()

    def time(self) -> float:
        return self.now

    monotonic = time

    def time_ns(self) -> int:
        self.now += 1e-6
        return int(self.now * 1e9)


class RuntimeCache(ThreadingHTTPServer):
    """What Vercel's cache client talks to: GET, POST and DELETE on a key, 404 for none."""

    daemon_threads = True

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.items: dict[str, tuple[float, bytes]] = {}
        self.calls: Counter[str] = Counter()
        self.answer_after = 0.0
        self.status = 200
        self.body: bytes | None = None
        super().__init__(("127.0.0.1", 0), _CacheHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/v1/suspense-cache/"


class _CacheHandler(BaseHTTPRequestHandler):
    server: RuntimeCache

    def _answer(self, status: int, body: bytes = b"{}") -> None:
        real_time.sleep(self.server.answer_after)
        if self.server.status != 200:
            status = self.server.status
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.server.calls["read"] += 1
        until, body = self.server.items.get(self.path, (0.0, b""))
        if self.server.body is not None:
            self._answer(200, self.server.body)
        elif until > self.server.clock.now:
            self._answer(200, body)
        else:
            self._answer(404)

    def do_POST(self) -> None:
        self.server.calls["write"] += 1
        body = self.rfile.read(int(self.headers["Content-Length"]))
        ttl = float(self.headers["x-vercel-revalidate"])
        self.server.items[self.path] = (self.server.clock.now + ttl, body)
        self._answer(200)

    def do_DELETE(self) -> None:
        self.server.calls["delete"] += 1
        self.server.items.pop(self.path, None)
        self._answer(200)

    def log_message(self, *_: object) -> None: ...


class OnVercel:
    """Vercel's Python runtime gives each request a client for the shared cache."""

    def __init__(self, app: Any, cache: RuntimeCache | None) -> None:
        self.app, self.cache = app, cache

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        from vercel.cache.cache_build import BuildCache
        from vercel.cache.context import set_context

        url = self.cache.url if self.cache else ""
        set_context(cache=BuildCache(endpoint=url, headers={}) if url else None)
        await self.app(scope, receive, send)


class Site:
    """``wakes`` counts the front page answers that woke the database."""

    def __init__(
        self, db: sessionmaker[Session], settings: Settings, clock: Clock, *, shared: bool = True
    ) -> None:
        self.clock = clock
        self.settings = settings
        self.pipeline = db  # its queries are not the readers'
        self.shared = RuntimeCache(clock) if shared else None
        self._engine = create_engine(db.kw["bind"].url)
        self.factory = sessionmaker(bind=self._engine, expire_on_commit=False)
        self.statements: list[str] = []
        self.awake_until = 0.0
        self.wakes = 0
        self.awake_seconds = 0.0  # after the run's own five minutes, because of readers
        event.listen(self._engine, "after_cursor_execute", self._queried)
        self.cdn: dict[str, tuple[float, str]] = {}
        self.new_instance()

    def _queried(self, _conn: object, _cursor: object, statement: str, *_: object) -> None:
        self.statements.append(statement)
        if self.clock.now > self.awake_until:
            self.wakes += 1
        until = self.clock.now + SLEEP
        self.awake_seconds += max(0.0, until - max(self.awake_until, self.clock.now))
        self.awake_until = max(self.awake_until, until)

    def new_instance(self) -> TestClient:
        self.app = create_app(self.settings, self.factory)
        state = self.app.state
        state.budget = rb.ReaderBudget(self.settings, self.factory, now=self.clock.time)
        copies = front_page.SharedCopies("v1")
        state.front_page = front_page.FrontPage(state.front_cache, state.budget, copies)
        self.client = TestClient(OnVercel(self.app, self.shared), base_url="https://site.test")
        return self.client

    # -- the pipeline ----------------------------------------------------------------------
    def run_pipeline(self, seconds: float = 240, *, then_refresh: bool = True) -> str | None:
        """A run that starts now; the clock moves on to its end."""
        with self.pipeline() as s, s.begin():
            run = s.execute(
                text("""
                INSERT INTO ops.pipeline_runs (trigger, stages, status, started_at)
                VALUES ('schedule', '{ingest}', 'running', to_timestamp(:at)) RETURNING id"""),
                {"at": self.clock.now},
            ).scalar_one()
        self.clock.now += seconds
        with self.pipeline() as s, s.begin():
            s.execute(
                text("""
                UPDATE ops.pipeline_runs SET status = 'succeeded', finished_at = to_timestamp(:at)
                WHERE id = :id"""),
                {"at": self.clock.now, "id": run},
            )
        self.awake_until = self.clock.now + SLEEP
        self.finished = self.clock.now
        self.clock.now += 3
        return self.refresh() if then_refresh else None

    def refresh(self) -> str | None:
        def wait(seconds: float) -> None:
            self.clock.now += seconds

        def ask(request: httpx.Request) -> httpx.Response:
            answer = self.client.get(str(request.url))
            return httpx.Response(answer.status_code, headers=answer.headers, content=answer.text)

        http = httpx.Client(transport=httpx.MockTransport(ask))
        finished = datetime.fromtimestamp(self.finished, UTC)
        return refresh("https://site.test", finished, say=lambda _: None, client=http, sleep=wait)

    # -- readers ---------------------------------------------------------------------------
    def open_front_page(self) -> dict[str, Any]:
        """Through the CDN: only what it holds no fresh copy of reaches the function."""
        answers = {}
        for path in sorted(rb.FRONT_PAGE):
            until, body = self.cdn.get(path, (0.0, ""))
            if until <= self.clock.now:
                response = self.client.get(path)
                assert response.status_code == 200, response.text
                body = response.text
                ttl = int(response.headers["cdn-cache-control"].split("max-age=")[1].split(",")[0])
                self.cdn[path] = (self.clock.now + ttl, body)
            answers[path] = json.loads(body)
        return answers

    def close(self) -> None:
        self._engine.dispose()
        if self.shared:
            self.shared.shutdown()
            self.shared.server_close()


@contextmanager
def on_the_clock(
    monkeypatch: pytest.MonkeyPatch, db: sessionmaker[Session], settings: Settings, **kw: Any
) -> Iterator[Site]:
    clock = Clock()
    for module in (security, front_page):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr("gjurme.pipeline.front_page.time", clock)
    site = Site(db, settings, clock, **kw)
    try:
        yield site
    finally:
        site.close()
