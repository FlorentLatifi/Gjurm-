"""A month of requests against the readers' budget, on a simulated clock (ADR-043).

The account is the real one, in PostgreSQL. Only time, the pipeline's runs, the CDN's copy of the
status and what each answer weighs are simulated. The result is what Neon would bill: how many
bytes left the database, and for how long somebody kept it awake.
"""

from __future__ import annotations

import heapq
import random
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from gjurme.api import budget as rb
from gjurme.config import Settings

START = datetime(2026, 12, 1, tzinfo=UTC).timestamp()
RUN_EVERY, RUN_LENGTH, SLEEP = 1800, 240, 300
SYNC_KB = 1.5
CU = 0.25  # the smallest compute, which the free plan uses for this load


@dataclass(frozen=True)
class Request:
    at: float  # seconds since START
    visitor: str
    kb: float = 60  # what the answer takes from the database when it is allowed
    front_page: bool = False
    search_engine: bool = False
    instance: int | None = 0  # None: a new one


@dataclass
class Month:
    days: float
    answers: dict[str, Counter[str]] = field(default_factory=dict)  # by the visitor's first word
    mb: float = 0
    awake_hours: float = 0  # because of readers, beyond what the pipeline keeps awake itself

    @property
    def cu_hours(self) -> float:
        return self.awake_hours * CU

    def share_served(self, who: str) -> float:
        c = self.answers[who]
        return c["ok"] / c.total()


def simulate(
    db: sessionmaker[Session],
    requests: Iterator[Request],
    days: float,
    *,
    limited: bool = True,
    cdn: bool = True,
) -> Month:
    """Play ``requests`` (in order of time). ``cdn``: whether a new instance can read the state
    from the CDN, whose copy of the status is renewed after each run."""
    now = START
    settings = Settings(
        cdn_cache_seconds=1800,
        scheduler_interval_minutes=30,
        reader_transfer_mb_per_day=80 if limited else 0,
        plan_awake_minutes_per_day=720 if limited else 0,
    )
    copy: str | None = None  # the CDN's status
    engine = create_engine(db.kw["bind"].url)  # its own: what the account itself sends counts too
    rb.count_received(engine)
    account = sessionmaker(bind=engine)
    syncs = [0]

    @event.listens_for(engine, "after_cursor_execute")
    def _asked(*_: object) -> None:
        syncs[0] += 1

    def instance() -> rb.ReaderBudget:
        fetch: Callable[[], str | None] = (lambda: copy) if cdn else (lambda: None)
        return rb.ReaderBudget(settings, account, now=lambda: now, cdn_state=fetch)

    month = Month(days)
    warm: dict[int, rb.ReaderBudget] = {}
    reader_awake_until = 0.0
    run = -1
    with db() as s:
        s.execute(text("DELETE FROM ops.settings WHERE key = 'reader_budget'"))
        s.execute(text("DELETE FROM ops.pipeline_runs"))
        s.commit()

    def pipeline_until(t: float) -> float:
        """When the database would fall asleep if there were only the pipeline."""
        started = START + ((t - START) // RUN_EVERY) * RUN_EVERY
        return started + RUN_LENGTH + SLEEP

    def touch(t: float) -> None:
        """A query at ``t``: count the seconds it adds to the time awake."""
        nonlocal reader_awake_until
        begin = max(t, reader_awake_until)
        end = t + SLEEP
        # the part of (begin, end) during which the pipeline does not keep it awake
        step = begin
        while step < end:
            covered = pipeline_until(step)
            if step < covered:
                step = covered
                continue
            next_run = START + ((step - START) // RUN_EVERY + 1) * RUN_EVERY
            stop = min(end, next_run)
            month.awake_hours += (stop - step) / 3600
            step = stop
        reader_awake_until = max(reader_awake_until, end)

    for r in requests:
        if r.at >= days * 86400:
            break
        now = START + r.at
        if int(r.at // RUN_EVERY) != run:
            run = int(r.at // RUN_EVERY)
            with db() as s:
                # the previous run has ended, this one is under way
                s.execute(
                    text("""
                    UPDATE ops.pipeline_runs SET status = 'succeeded',
                           finished_at = started_at + make_interval(secs => :length)
                    WHERE status = 'running'"""),
                    {"length": RUN_LENGTH},
                )
                s.execute(
                    text("""
                    INSERT INTO ops.pipeline_runs (trigger, stages, status, started_at)
                    VALUES ('simulation', '{ingest}', 'running', to_timestamp(:at))"""),
                    {"at": START + run * RUN_EVERY},
                )
                s.commit()
            done = False
        if not done and (r.at % RUN_EVERY) >= RUN_LENGTH:
            done = True
            with db() as s:
                s.execute(
                    text("""
                    UPDATE ops.pipeline_runs SET status = 'succeeded',
                           finished_at = started_at + make_interval(secs => :length)
                    WHERE status = 'running'"""),
                    {"length": RUN_LENGTH},
                )
                s.commit()
        if r.instance is None:
            budget = instance()
        else:
            if r.instance not in warm:
                warm[r.instance] = instance()
            budget = warm[r.instance]
        asked = syncs[0]
        answer = "ok"
        if limited:
            budget.learn()
            try:
                budget.admit(r.visitor, front_page=r.front_page, search_engine=r.search_engine)
                with budget.metered(r.visitor):
                    rb._meter.received += int(r.kb * 1024)
            except rb.BudgetSpent as exc:
                answer = "refused"
                month.answers.setdefault("wait", Counter())[str(exc.retry_after // 600)] += 1
        if answer == "ok":
            month.mb += r.kb / 1024
        if syncs[0] != asked:
            month.mb += SYNC_KB / 1024
        if answer == "ok" or syncs[0] != asked:
            touch(now)
            if r.front_page:
                copy = budget.header()  # the status is part of the front page
        month.answers.setdefault(r.visitor.split()[0], Counter())[answer] += 1
    engine.dispose()
    return month


def together(*streams: Iterator[Request]) -> Iterator[Request]:
    return heapq.merge(*streams, key=lambda r: r.at)


# ------------------------------------------------------------------------------------------
# Who asks
# ------------------------------------------------------------------------------------------
def every(seconds: float, visitor: str, *, start: float = 0, **kw: object) -> Iterator[Request]:
    at = start
    while True:
        yield Request(at, visitor, **kw)  # type: ignore[arg-type]
        at += seconds


def flood(seconds: float, addresses: int, instances: int, kb: float = 100) -> Iterator[Request]:
    rng = random.Random(1)
    at = 0.0
    while True:
        yield Request(
            at, f"attacker {rng.randrange(addresses)}", kb, instance=rng.randrange(instances)
        )
        at += seconds


def readers(page_views_a_day: float, seed: int = 2, instances: int = 1) -> Iterator[Request]:
    """Pages the CDN does not hold, opened by day (7 to 24 h) at random moments."""
    rng = random.Random(seed)
    at = 0.0
    while True:
        at += rng.expovariate(page_views_a_day / (17 * 3600))
        clock = at % 86400
        if clock < 7 * 3600:
            at += 7 * 3600 - clock
        yield Request(at, f"reader {rng.randrange(1000)}", 17, instance=rng.randrange(instances))


def search_engines(
    pages_a_day: float, *, own_rule: bool = True, seed: int = 5
) -> Iterator[Request]:
    """Stories crawled day and night from many machines, each time through a new function
    instance, which does not remember who took what. ``own_rule``: whether they are known as
    search engines, or count as readers like any other."""
    rng = random.Random(seed)
    at = 0.0
    while True:
        at += rng.expovariate(pages_a_day / 86400)
        visitor = f"crawler {rng.randrange(60)}"
        yield Request(at, visitor, 17, search_engine=own_rule, instance=None)


def front_page(after: float = 3) -> Iterator[Request]:
    """The pipeline asks for it as each run ends (gjurme refresh-front-page); every reader gets
    a copy of that (test_front_page.py)."""
    return every(RUN_EVERY, "front", start=RUN_LENGTH + after, kb=64, front_page=True)
