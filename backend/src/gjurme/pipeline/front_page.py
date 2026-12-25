"""Renew the front page as a run ends, while the database is still awake (ADR-044).

The site makes the answers itself; this only asks for them at the right moment. The parameter
``run`` is unknown to the API, which ignores it, but gives each request an address the CDN has no
copy of. Nothing here is privileged: anyone may ask the same, and gets the same copies.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from gjurme.api.budget import FRONT_PAGE
from gjurme.api.front_page import COPY_HEADER

ROUNDS = 3
# longer than an instance keeps a copy made during a run (edge_cache.LOOK_AGAIN); all rounds end
# well before the database falls asleep, 5 minutes after the run
PAUSE_SECONDS = 65.0
CLOCK_SKEW = 2.0  # GitHub's clock against Vercel's


def last_finished(session: Session) -> datetime | None:
    finished: datetime | None = session.execute(
        text("SELECT max(finished_at) FROM ops.pipeline_runs WHERE status <> 'skipped_locked'")
    ).scalar()
    return finished


def refresh(
    base_url: str,
    finished: datetime,
    *,
    say: Callable[[str], None] = print,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """Ask until every answer was made after ``finished``. Returns what went wrong, if anything."""
    pending = sorted(FRONT_PAGE)
    problem = ""
    with client or httpx.Client(timeout=25, headers={"User-Agent": "gjurme-pipeline"}) as http:
        for attempt in range(ROUNDS):
            if attempt:
                sleep(PAUSE_SECONDS)
            old = []
            for key in pending:
                made, problem_here = _ask(http, base_url.rstrip("/") + key)
                if made is None or made < finished.timestamp() - CLOCK_SKEW:
                    old.append(key)
                    problem = problem_here or "the site still answers with copies from before"
            pending = old
            if not pending:
                say(f"front page: renewed ({len(FRONT_PAGE)} answers, attempt {attempt + 1})")
                return None
    problem = f"{len(pending)} of {len(FRONT_PAGE)} answers were not renewed: {problem}"
    say(f"front page: {problem}")
    return problem


def _ask(http: httpx.Client, url: str) -> tuple[float | None, str]:
    """When the answer was made (unix time), or what is wrong."""
    separator = "" if url.endswith("?") else "&"
    try:
        response = http.get(f"{url}{separator}run={time.time_ns()}")
    except httpx.HTTPError as exc:
        return None, type(exc).__name__
    if response.status_code != 200:
        return None, f"HTTP {response.status_code}"
    fields = dict(
        part.strip().split("=", 1)
        for part in response.headers.get(COPY_HEADER, "").split(";")
        if "=" in part
    )
    try:
        return float(fields["made"]), ""
    except (KeyError, ValueError):
        return None, f"no {COPY_HEADER} header"
