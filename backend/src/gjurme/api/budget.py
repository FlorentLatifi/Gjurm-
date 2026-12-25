"""What readers may take from a free database, all of them together (ADR-043).

Neon's free plan stops the database, and with it the site, for the rest of the month once 5 GB
have left it or it was awake for 100 CU-hours (ADR-037, ADR-038). Every answer the CDN does not
hold uses some of both, and anyone can ask for thousands of different valid addresses. Limits per
visitor do not add up to a limit, so there is one budget for all: megabytes and minutes awake,
which refill evenly through the day and can be saved up for a few days.

* **The account is one row** (``ops.settings``, ``reader_budget``), because many function
  instances serve the site and forget everything when they stop. One statement refills it, books
  what this instance used and returns the state with the pipeline's last runs. An instance asks
  again after ``SYNC_SECONDS`` or ``LEASE_BYTES``, so a page costs at most one extra round trip.
* **Megabytes** are counted from the rows each request receives.
* **Minutes awake**: the database sleeps 5 minutes after the last query, so a query books only
  the time by which it puts that off: nothing during a pipeline run, 5 minutes when it wakes the
  database. When the minutes are used up, an instance answers from what it remembers and does not
  ask, since asking wakes the database too. Around each pipeline run it is awake anyway, and
  every page can be opened again.
* **The front page** keeps a reserve that other pages cannot use up.
* **One visitor's share** applies once half of the savings are gone: whoever took the most waits
  first. Kept in memory only, per instance, like the rate limits.
* **Search engines** wait once half of the savings are gone, so that a crawl never takes a page
  from a reader. While a run keeps the database awake they cost next to nothing, and get theirs.
* **A new instance** knows nothing, and asking the account wakes the database. It takes the state
  from the front page's shared copy (api/front_page.py) or from the CDN's copy of
  ``/api/v1/status`` instead (``STATE_HEADER``).

A broken account must not take the site down: when it cannot be read or written, readers get
their pages.
"""

from __future__ import annotations

import http.client
import json
import logging
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from gjurme.api.edge_cache import (
    FALLBACK_SECONDS,
    MARGIN,
    START_LAG,
    RunClock,
    copy_ttl,
    edge_ttl,
    run_clock,
)
from gjurme.config import Settings

log = logging.getLogger(__name__)

DAY = 86_400.0
DAYS_SAVED = 3  # an unused allowance is kept this long: a busy day after quiet ones
RESERVE = 0.2  # of the savings, for the front page alone
SYNC_SECONDS = 30.0
LEASE_BYTES = 48 * 1024  # booked in advance at each sync: an instance may stop without a word
SLEEP_SECONDS = 300.0  # Neon suspends after 5 minutes without a query (fixed on the free plan)
TAIL_SECONDS = SLEEP_SECONDS + 5  # a page's requests come within seconds of the first
SHORTEST_WAIT = 120
LONGEST_WAIT = 3600
RUN_LEAD = START_LAG
RUN_TAIL = MARGIN  # when the CDN renews the front page: until then one more page costs nothing
LEAST_SHARE = 0.1  # of the plan's day awake, for readers however long the pipeline takes

VISITOR_SHARE = 0.25  # of a day's allowance, once half of the savings are gone
MAX_VISITORS = 20_000

STATE_HEADER = "X-Reader-Budget"

# What the front page asks for (frontend/src/features/stories/queries.ts). Tests on both sides
# compare with frontend/src/test/frontPageRequests.json.
FRONT_PAGE = frozenset(
    {
        "/api/v1/status?",
        "/api/v1/stories?days=3&min_sources=2&page=1&page_size=15&sort=top",
        "/api/v1/stories?days=3&min_sources=2&page=1&page_size=8&sort=latest",
        "/api/v1/stories/blindspots?days=7",
        "/api/v1/topics/taxonomy?",
        "/api/v1/analytics/trends/entities?limit=6",
    }
)


class BudgetSpent(Exception):  # noqa: N818 - an HTTP condition (503), not a programming error
    status = 503

    def __init__(self, retry_after: int) -> None:
        super().__init__(f"reader budget used up for {retry_after} s")
        self.retry_after = retry_after


class VisitorShareSpent(BudgetSpent):
    """One address has used its share: the others are not affected."""

    status = 429

    def __init__(self, retry_after: int, visitor: str) -> None:
        super().__init__(retry_after)
        self.visitor = visitor


# ------------------------------------------------------------------------------------------
# Counting what the database sends
# ------------------------------------------------------------------------------------------
class _Meter(threading.local):
    received = 0


_meter = _Meter()
STATEMENT_BYTES = 200  # a statement's own messages, and its share of BEGIN, ping and ROLLBACK
COLUMN_BYTES = 45  # a column's description
CONNECTION_BYTES = 8 * 1024  # certificates and settings of a new connection


def count_received(engine: Any) -> None:
    """Count, per thread, the bytes of every result this engine receives: the values as
    PostgreSQL sent them and the protocol around them (7 bytes a row, 4 a value)."""

    @event.listens_for(engine, "after_cursor_execute")
    def _executed(_conn: Any, cursor: Any, *_: Any) -> None:
        size = STATEMENT_BYTES
        result = getattr(cursor, "pgresult", None)
        if result is not None:
            columns = range(result.nfields)
            size += COLUMN_BYTES * result.nfields
            for row in range(result.ntuples):
                size += 7 + sum(4 + len(result.get_value(row, c) or b"") for c in columns)
        _meter.received += size

    @event.listens_for(engine, "connect")
    def _connected(*_: Any) -> None:
        _meter.received += CONNECTION_BYTES


# ------------------------------------------------------------------------------------------
# The account
# ------------------------------------------------------------------------------------------
# ``until``: when the database would fall asleep for all the account knows. ``debt``: what stays
# owed at most, so that a day after the worst flood the budget is open again.
_SYNC = text("""
WITH t AS (
  SELECT extract(epoch FROM coalesce(CAST(:now AS timestamptz), now()))::float8 AS now),
recent AS (
  SELECT started_at, finished_at, status FROM ops.pipeline_runs
  WHERE status <> 'skipped_locked' ORDER BY started_at DESC LIMIT 336),
runs AS (SELECT * FROM recent ORDER BY started_at DESC LIMIT 4),
-- what the pipeline's own runs leave of the plan's day awake
share AS (
  SELECT greatest(:awake_least, :awake_plan - 86400 / :interval * coalesce(avg(
    least(:interval, extract(epoch FROM finished_at - started_at) + :sleep)), :interval / 3)
  )::float8 AS awake_day FROM recent WHERE finished_at IS NOT NULL),
pipeline AS (
  SELECT CASE WHEN status <> 'running' THEN extract(epoch FROM finished_at) + :sleep
              WHEN extract(epoch FROM started_at) > t.now - :interval THEN t.now + :tail
         END AS until
  FROM runs, t ORDER BY started_at DESC LIMIT 1),
old AS (
  SELECT t.now, p.until AS pipeline, awake_day,
         coalesce((s.value->>'bytes')::float8, :bytes_day * :saved) AS bytes,
         coalesce((s.value->>'awake')::float8, awake_day * :saved) AS awake,
         coalesce((s.value->>'until')::float8, 0) AS until,
         greatest(0, t.now - coalesce((s.value->>'at')::float8, t.now)) AS passed
  FROM t CROSS JOIN share LEFT JOIN pipeline p ON true
  LEFT JOIN (SELECT value FROM ops.settings WHERE key = 'reader_budget' FOR UPDATE) s ON true),
cost AS (
  SELECT old.*, greatest(0, now + :tail - greatest(now, until, pipeline)) AS booked FROM old),
new AS (
  SELECT jsonb_build_object(
    'at', now,
    'bytes', greatest(-:bytes_day,
                      least(:bytes_day * :saved, bytes + passed * :bytes_day / 86400) - :used),
    'awake', greatest(-awake_day,
                      least(awake_day * :saved, awake + passed * awake_day / 86400) - booked),
    'awake_day', awake_day,
    'until', greatest(until, now + :tail),
    'booked', booked) AS value
  FROM cost)
INSERT INTO ops.settings AS s (key, value, updated_by)
SELECT 'reader_budget', value, 'reader-budget' FROM new
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
RETURNING s.value, (SELECT jsonb_agg(jsonb_build_object('started_at', started_at,
  'finished_at', finished_at, 'status', status) ORDER BY started_at DESC) FROM runs) AS runs
""")


@dataclass(frozen=True, slots=True)
class _State:
    at: float  # when it was true
    bytes: float
    awake: float
    awake_day: float
    clock: RunClock | None


@dataclass(slots=True)
class _Visitor:
    at: float
    bytes: float
    awake: float


class ReaderBudget:
    """This instance's view of the account. ``admit`` before a request uses the database,
    ``metered`` around that use."""

    def __init__(
        self,
        settings: Settings,
        session_factory: Callable[[], Session],
        now: Callable[[], float] = time.time,
        cdn_state: Callable[[], str | None] = lambda: None,
    ) -> None:
        self._factory = session_factory
        self._now = now
        self._simulated = now is not time.time  # tests: the account runs on their clock too
        self.bytes_day = settings.reader_transfer_mb_per_day * 1024 * 1024
        self.awake_plan = settings.plan_awake_minutes_per_day * 60.0
        self.interval = timedelta(minutes=settings.scheduler_interval_minutes)
        self.enabled = self.bytes_day > 0 and self.awake_plan > 0
        self._cdn_cap = settings.cdn_cache_seconds
        self._cdn_state = cdn_state
        self._learned = False
        self._state: _State | None = None
        self._used = 0.0  # since the last sync, less what was booked in advance
        self._failed_at = -math.inf
        self._warned_at = -math.inf
        self._lock = threading.Lock()
        self._learning = threading.Lock()
        self._visitors: OrderedDict[str, _Visitor] = OrderedDict()

    # -- before ----------------------------------------------------------------------------
    def learn(self, state: str | None = None) -> None:
        """A new instance takes the ``state`` that came with a shared copy, or reads the CDN's.
        The latter not for a request of the status itself, and not while a computation slot is
        held: the CDN may ask this very instance for it."""
        if self._learned:
            return
        if state is not None:
            known = _decode(state)
            with self._lock:
                self._state = self._state or known
            self._learned = self._state is not None
            return
        with self._learning:  # whoever comes while the first one asks waits for the answer
            if self._learned:
                return
            known = _decode(self._cdn_state()) if self._state is None else None
            with self._lock:
                self._state = self._state or known
            self._learned = True

    def admit(self, visitor: str, *, front_page: bool = False, search_engine: bool = False) -> None:
        """Raise ``BudgetSpent`` when this request may not use the database now."""
        floor = 0.0 if front_page else DAYS_SAVED / 2 if search_engine else RESERVE * DAYS_SAVED
        with self._lock:
            now = self._now()
            # What this instance remembers can only be too generous (others spend too), so a
            # refusal from memory stands, and does not wake the database.
            self._check(visitor, now, floor, front_page)
            if now - self._failed_at >= SYNC_SECONDS and (
                self._state is None or now - self._state.at >= SYNC_SECONDS or self._used > 0
            ):
                self._sync(visitor, now)
                self._check(visitor, now, floor, front_page)

    def _check(self, visitor: str, now: float, floor: float, front_page: bool) -> None:
        """``floor``: the days' worth of savings that this request may not touch."""
        s = self._state
        if s is None:
            return
        passed = max(0.0, now - s.at)
        bytes_left = min(self.bytes_day * DAYS_SAVED, s.bytes + passed * self.bytes_day / DAY)
        bytes_left -= max(0.0, self._used)
        awake_left = min(s.awake_day * DAYS_SAVED, s.awake + passed * s.awake_day / DAY)
        # By how much a query would put off the database's sleep, for all this instance knows.
        run_in = self._next_run(now)
        waking = 0.0 if passed < SYNC_SECONDS or run_in == 0 else min(TAIL_SECONDS, passed)

        if bytes_left <= floor * self.bytes_day:
            raise BudgetSpent(_wait(floor * self.bytes_day - bytes_left, self.bytes_day))
        if waking and awake_left < floor * s.awake_day + waking:
            missing = floor * s.awake_day + waking - awake_left
            raise BudgetSpent(_wait(missing, s.awake_day, run_in))
        if front_page:
            return
        mine = self._share(visitor, now)
        if bytes_left < self.bytes_day * DAYS_SAVED / 2 and mine.bytes <= 0:
            wait = _wait(-mine.bytes, self.bytes_day * VISITOR_SHARE)
            raise VisitorShareSpent(wait, visitor)
        if waking and awake_left < s.awake_day * DAYS_SAVED / 2 and mine.awake < waking:
            wait = _wait(waking - mine.awake, s.awake_day * VISITOR_SHARE, run_in)
            raise VisitorShareSpent(wait, visitor)

    def _next_run(self, now: float) -> float | None:
        """Seconds until the pipeline should be keeping the database awake, 0 when it should be
        now, None when it has never run."""
        clock = self._state.clock if self._state else None
        if clock is None:
            return None
        lead = RUN_LEAD.total_seconds()
        length = (clock.duration + RUN_TAIL).total_seconds() - lead
        interval = self.interval.total_seconds()
        phase = (now - clock.started_at.timestamp() - lead) % interval
        return 0 if phase < length else interval - phase

    def _sync(self, visitor: str, now: float) -> None:
        before = _meter.received
        try:
            with self._factory() as s:
                s.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
                row = s.execute(
                    _SYNC,
                    {
                        "now": datetime.fromtimestamp(now, UTC) if self._simulated else None,
                        "used": self._used + LEASE_BYTES,
                        "bytes_day": self.bytes_day,
                        "awake_plan": self.awake_plan,
                        "awake_least": self.awake_plan * LEAST_SHARE,
                        "saved": float(DAYS_SAVED),
                        "interval": self.interval.total_seconds(),
                        "sleep": SLEEP_SECONDS,
                        "tail": TAIL_SECONDS,
                    },
                ).one()
        except Exception as exc:
            # Readers come first. A database that is down says so to the request itself.
            self._failed_at = now
            log.warning("reader budget unavailable", extra={"error": str(exc)[:200]})
            return
        value = row.value
        self._used = float(_meter.received - before - LEASE_BYTES)
        self._state = _State(
            now, value["bytes"], value["awake"], value["awake_day"], run_clock(_runs(row.runs))
        )
        self._share(visitor, now).awake -= value["booked"]
        low = RESERVE * DAYS_SAVED
        if (
            value["bytes"] < low * self.bytes_day or value["awake"] < low * value["awake_day"]
        ) and now - self._warned_at > LONGEST_WAIT:
            self._warned_at = now
            log.warning(
                "reader budget used up",
                extra={
                    "mb_left": round(value["bytes"] / 1048576, 1),
                    "awake_minutes_left": round(value["awake"] / 60, 1),
                },
            )

    # -- after -----------------------------------------------------------------------------
    @contextmanager
    def metered(self, visitor: str) -> Iterator[None]:
        """Book what the database sends to this thread inside the block."""
        before = _meter.received
        try:
            yield
        finally:
            used = _meter.received - before
            with self._lock:
                self._used += used
                self._share(visitor, self._now()).bytes -= used

    def _share(self, visitor: str, now: float) -> _Visitor:
        """What is left of one visitor's share: a day's worth at first, a day's worth owed at
        most."""
        awake_day = self._state.awake_day if self._state else 0.0
        most_bytes, most_awake = self.bytes_day * VISITOR_SHARE, awake_day * VISITOR_SHARE
        v = self._visitors.get(visitor)
        if v is None:
            v = self._visitors[visitor] = _Visitor(now, most_bytes, most_awake)
            if len(self._visitors) > MAX_VISITORS:
                self._visitors.popitem(last=False)
        else:
            self._visitors.move_to_end(visitor)
        days = max(0.0, now - v.at) / DAY
        v.bytes = min(most_bytes, max(-most_bytes, v.bytes) + days * most_bytes)
        v.awake = min(most_awake, max(-most_awake, v.awake) + days * most_awake)
        v.at = now
        return v

    # -- for the CDN -----------------------------------------------------------------------
    def edge_ttl(self) -> int:
        """Seconds the CDN may keep an answer, from the runs the last sync saw: asking for them
        would wake the database for an answer that came from memory."""
        return self._ttl(edge_ttl)

    def copy_ttl(self) -> int:
        """Seconds the function may keep its own copy of the front page."""
        return self._ttl(copy_ttl)

    def _ttl(self, rule: Callable[[datetime, RunClock | None, timedelta, int], int]) -> int:
        s = self._state
        if s is None:
            return min(self._cdn_cap, FALLBACK_SECONDS)
        now = datetime.fromtimestamp(self._now(), UTC)
        return rule(now, s.clock, self.interval, self._cdn_cap)

    def header(self) -> str | None:
        """The state for ``STATE_HEADER``: when, bytes left, seconds awake left and a day's
        share of them, the last run and its length."""
        s = self._state
        if s is None:
            return None
        run = s.clock
        numbers = [s.at, s.bytes - max(0.0, self._used), s.awake, s.awake_day]
        if run is not None:
            numbers += [run.started_at.timestamp(), run.duration.total_seconds()]
        return json.dumps([round(n) for n in numbers], separators=(",", ":"))


def _decode(header: str | None) -> _State | None:
    try:
        at, left, awake, awake_day, *run = (float(n) for n in json.loads(header or ""))
        clock = (
            RunClock(datetime.fromtimestamp(run[0], UTC), False, timedelta(seconds=run[1]))
            if run
            else None
        )
        return _State(at, left, awake, awake_day, clock)
    except (ValueError, TypeError, IndexError, OverflowError):
        return None


def state_on_cdn(base_url: str) -> Callable[[], str | None]:
    """Read ``STATE_HEADER`` from the CDN's copy of this site's status."""
    url = urlsplit(base_url)

    def fetch() -> str | None:
        if url.scheme != "https":  # no CDN in front
            return None
        connection = http.client.HTTPSConnection(url.netloc, timeout=1.5)
        try:
            connection.request("GET", "/api/v1/status", headers={"User-Agent": "gjurme-api"})
            response = connection.getresponse()
            return response.getheader(STATE_HEADER) if response.status == 200 else None
        except (OSError, http.client.HTTPException) as exc:
            log.info("no reader budget on the CDN", extra={"error": str(exc)[:200]})
            return None
        finally:
            connection.close()

    return fetch


def _runs(rows: list[dict[str, Any]] | None) -> list[tuple[datetime, datetime | None, str]]:
    return [
        (
            datetime.fromisoformat(r["started_at"]),
            datetime.fromisoformat(r["finished_at"]) if r["finished_at"] else None,
            r["status"],
        )
        for r in rows or []
    ]


def _wait(missing: float, per_day: float, run_in: float | None = None) -> int:
    """Seconds until ``missing`` has refilled, or until the next run if that comes first."""
    wait = missing / per_day * DAY
    if run_in is not None:
        wait = min(wait, run_in)
    return round(min(LONGEST_WAIT, max(SHORTEST_WAIT, wait)))
