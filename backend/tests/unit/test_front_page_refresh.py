"""Renewing the front page as a run ends (pipeline/front_page.py, ADR-044)."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from gjurme.api.budget import FRONT_PAGE
from gjurme.api.edge_cache import LOOK_AGAIN, RunClock, copy_ttl, edge_ttl
from gjurme.api.front_page import COPY_HEADER, SharedCopies
from gjurme.api.serverless import serverless_defaults
from gjurme.pipeline.front_page import PAUSE_SECONDS, ROUNDS, refresh

ROOT = Path(__file__).resolve().parents[3]
AT = datetime(2026, 12, 25, 16, 0, tzinfo=UTC)
HALF_HOUR = timedelta(minutes=30)
FOUR = timedelta(minutes=4)


# -- how long a copy is good ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("minutes", "running", "expected"),
    [
        (4.05, False, 26.95),  # as the run ends: until the next one starts, a minute late
        (20, False, 11),
        (30.9, False, 0.1),
        (1, True, 1),  # it may end at any moment
        (31.5, False, 1),  # the next one is under way, for all we know
        (35.5, False, 1),
        (40, False, 2),  # late: the CDN's own steps (edge_ttl), so as not to wake the database
        (65, True, 1),  # died without a word: the same steps
    ],
)
def test_a_copy_is_good_until_the_next_run_starts(
    minutes: float, running: bool, expected: float
) -> None:
    clock = RunClock(AT, running, FOUR)
    now = AT + timedelta(minutes=minutes)
    assert copy_ttl(now, clock, HALF_HOUR, 1800) == pytest.approx(expected * 60, abs=1)
    assert copy_ttl(now, clock, HALF_HOUR, 1800) <= edge_ttl(now, clock, HALF_HOUR, 1800)


def test_no_run_yet_and_no_cdn() -> None:
    assert copy_ttl(AT, None, HALF_HOUR, 1800) == 1800
    assert copy_ttl(AT, RunClock(AT, False, FOUR), HALF_HOUR, 0) == 0


def test_all_attempts_end_while_the_database_is_awake() -> None:
    assert (ROUNDS - 1) * PAUSE_SECONDS < 240
    assert LOOK_AGAIN.total_seconds() < PAUSE_SECONDS  # a copy from during the run is gone


# -- asking ---------------------------------------------------------------------------------
Answer = Callable[[httpx.Request, int], httpx.Response]


def run(answer: Answer) -> tuple[str | None, list[str], list[float]]:
    asked: list[str] = []
    pauses: list[float] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return answer(request, len(pauses))

    problem = refresh(
        "https://site.test/",
        AT,
        say=lambda _: None,
        client=httpx.Client(transport=httpx.MockTransport(handle)),
        sleep=pauses.append,
    )
    return problem, asked, pauses


def made(seconds_after_the_run: float) -> httpx.Response:
    at = AT.timestamp() + seconds_after_the_run
    return httpx.Response(200, headers={COPY_HEADER: f"made={at:.0f}; from=database"})


def test_it_asks_for_the_whole_front_page_past_the_cdn() -> None:
    problem, asked, pauses = run(lambda *_: made(3))
    assert problem is None and pauses == []
    ours = {re.sub(r"[?&]run=\d+$", "", url).rstrip("?") for url in asked}
    assert ours == {"https://site.test" + key.rstrip("?") for key in FRONT_PAGE}
    assert len({url.split("run=")[1] for url in asked}) == len(asked)  # never a stored answer


def test_it_asks_again_only_for_what_is_still_old() -> None:
    def answer(request: httpx.Request, pauses: int) -> httpx.Response:
        return made(-20) if "sort=top" in str(request.url) and not pauses else made(3)

    problem, asked, pauses = run(answer)
    assert problem is None and pauses == [PAUSE_SECONDS]
    assert len(asked) == len(FRONT_PAGE) + 1 and "sort=top" in asked[-1]
    assert len(set(asked)) == len(asked)


def broken(_request: httpx.Request, _pauses: int) -> httpx.Response:
    raise httpx.ConnectTimeout("no answer")


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (lambda *_: made(-600), "copies from before"),
        (lambda *_: httpx.Response(503), "HTTP 503"),
        (lambda *_: httpx.Response(200), "no X-Front-Page header"),
        (lambda *_: httpx.Response(200, headers={COPY_HEADER: "made=x; y"}), "no X-Front-Page"),
        (broken, "ConnectTimeout"),
    ],
)
def test_it_gives_up_and_says_why(answer: Answer, why: str) -> None:
    problem, asked, pauses = run(answer)
    assert problem is not None and why in problem
    assert len(asked) == ROUNDS * len(FRONT_PAGE) and len(pauses) == ROUNDS - 1


# -- where it runs --------------------------------------------------------------------------
def test_the_workflow_renews_the_front_page_after_the_run_and_cannot_fail_for_it() -> None:
    workflow = (ROOT / ".github" / "workflows" / "free-hosting.yml").read_text(encoding="utf-8")
    line = re.search(r"\n +uv run gjurme refresh-front-page (.*)\n", workflow)
    assert line and line.group(1).startswith("|| echo ")
    assert workflow.rindex("uv run gjurme scheduler --once") < line.start()


def test_the_function_gets_the_client_and_it_reports_nothing_to_vercel() -> None:
    script = (ROOT / "deploy" / "scripts" / "vercel-install.sh").read_text(encoding="utf-8")
    assert "--extra vercel" in script
    assert serverless_defaults({})["VERCEL_TELEMETRY_DISABLED"] == "1"


def test_nothing_is_shared_where_there_is_no_shared_cache() -> None:
    copies = SharedCopies("v1", client=lambda: None)
    copies.put("/api/v1/status?", {"value": 1}, 60)
    copies.clear()
    assert copies.get("/api/v1/status?") is None
