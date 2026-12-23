"""``gjurme neon-usage`` and the workflows that keep the free database plan within its month
(ADR-038). Neon's answers are fixtures shaped after its API reference."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from gjurme.cli import app
from gjurme.config import get_settings
from gjurme.db import neon
from gjurme.db.neon import NeonUsage, NeonUsageError, describe, fetch_usage

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
KEY = "napi_not_a_real_key"
Handler = Callable[[httpx.Request], httpx.Response]


def project(cu_hours: float, gigabytes: float, **period: str) -> dict[str, Any]:
    return {
        "id": "quiet-dawn-1",
        "compute_time_seconds": round(cu_hours * 3600),
        "data_transfer_bytes": round(gigabytes * 1e9),
        **period,
    }


DECEMBER = {
    "consumption_period_start": "2026-12-01T00:00:00Z",
    "consumption_period_end": "2027-01-01T00:00:00Z",
}


def usage(data: dict[str, Any]) -> NeonUsage:
    return neon.parse_project(data, limit_cu_hours=100, limit_transfer_gb=5)


def warnings(data: dict[str, Any], day: int) -> list[str]:
    now = datetime(2026, 12, day, 6, 37, tzinfo=UTC)
    return [w.split(":")[0] for w in describe(usage(data), now, 70)[1]]


def test_the_units_are_cu_hours_and_decimal_gigabytes() -> None:
    lines, warned = describe(
        usage(project(20, 1.5, **DECEMBER)), datetime(2026, 12, 16, 12, tzinfo=UTC), 70
    )
    assert lines == [
        "compute: 20.0 of 100 CU-hours (20%), 40% by the end of the period at this pace",
        "transfer: 1.5 of 5 GB (30%), 60% by the end of the period at this pace",
        "the period ends 2027-01-01 00:00 UTC",
    ]
    assert warned == []


def test_it_warns_near_a_limit_and_at_a_pace_that_would_reach_it() -> None:
    assert warnings(project(20, 3.5, **DECEMBER), 28) == ["transfer"]
    assert warnings(project(70, 1, **DECEMBER), 28) == ["compute"]
    # the estimate for 10 December 2026: far from the limit, and on the way past it
    assert warnings(project(20, 2.2, **DECEMBER), 10) == ["transfer"]
    # one early backup is no trend
    assert warnings(project(5, 0.9, **DECEMBER), 3) == []


def test_without_the_periods_dates_it_still_compares_with_the_limits() -> None:
    assert warnings(project(20, 2.2), 10) == []
    assert warnings(project(20, 2.2, consumption_period_start="soon"), 10) == []
    assert warnings(project(20, 5.1), 10) == ["transfer"]


def fetch(handler: Handler, project_id: str = "quiet-dawn-1") -> NeonUsage:
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return fetch_usage(project_id, KEY, limit_cu_hours=100, limit_transfer_gb=5, client=client)


def test_it_asks_neon_for_the_one_project() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"project": project(1, 1)})

    fetch(handler)
    fetch(handler, "../users/me?x=")  # a mistyped id stays one path segment
    assert str(seen[0].url) == "https://console.neon.tech/api/v2/projects/quiet-dawn-1"
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert seen[1].url.raw_path == b"/api/v2/projects/..%2Fusers%2Fme%3Fx%3D"


def refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"no route, {request.headers['authorization']}")


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: httpx.Response(401, json={"message": KEY}),
        lambda _: httpx.Response(200, text="<html>"),
        lambda _: httpx.Response(200, json=[]),
        lambda _: httpx.Response(200, json={"project": {"compute_time_seconds": None}}),
        refused,
    ],
)
def test_an_unreadable_answer_is_an_error_without_the_key(handler: Handler) -> None:
    with pytest.raises(NeonUsageError) as error:
        fetch(handler)
    assert KEY not in str(error.value)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv("DATABASE_URL", raising=False)  # the workflow does not set it
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("NEON_API_KEY", KEY)
    monkeypatch.setenv("NEON_PROJECT_ID", "quiet-dawn-1")

    def invoke(result: NeonUsage | NeonUsageError | None = None) -> tuple[int, str]:
        def answer(*_: Any, **__: Any) -> NeonUsage:
            assert result is not None, "asked Neon"
            if isinstance(result, NeonUsageError):
                raise result
            return result

        monkeypatch.setattr(neon, "fetch_usage", answer)
        get_settings.cache_clear()
        done = CliRunner().invoke(app, ["neon-usage"])
        return done.exit_code, done.output

    yield invoke
    get_settings.cache_clear()


def test_the_command_fails_only_when_there_is_something_to_do(run: Any) -> None:
    code, output = run(usage(project(20, 1)))
    assert code == 0 and "transfer: 1.0 of 5 GB (20%)" in output and "::error" not in output
    code, output = run(usage(project(20, 4)))
    assert code == 1 and "::error title=Neon quota::transfer: 4.0 of 5 GB (80%25)" in output
    code, output = run(NeonUsageError("Neon's API answered HTTP 401"))
    assert code == 1 and "HTTP 401" in output


@pytest.mark.parametrize("name", ["NEON_API_KEY", "NEON_PROJECT_ID"])
def test_the_command_passes_while_it_is_not_configured(
    run: Any, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "")  # an unset secret arrives as an empty string
    code, output = run()
    assert code == 0 and "not configured" in output


def test_the_pipeline_job_restores_and_keeps_the_row_cache() -> None:
    workflow = (WORKFLOWS / "free-hosting.yml").read_text(encoding="utf-8")
    restore = workflow.index("actions/cache/restore@")
    tick = workflow.index("CLUSTER_CACHE_PATH: .cluster-cache/rows.json")
    save = workflow.index("actions/cache/save@")
    assert restore < tick < save
    key = "key: cluster-rows-${{ github.run_id }}-${{ github.run_attempt }}"
    assert workflow.count(key) == 2 and "restore-keys: cluster-rows-\n" in workflow
    assert workflow.count("path: backend/.cluster-cache\n") == 2
    ignored = (WORKFLOWS.parents[1] / ".gitignore").read_text(encoding="utf-8")
    assert "backend/.cluster-cache/" in ignored.splitlines()


def test_a_months_backups_leave_room_for_the_site() -> None:
    """pg_dump receives every row; weekly dumps would again be a third of the month's transfer."""
    workflow = (WORKFLOWS / "free-hosting.yml").read_text(encoding="utf-8")
    due = re.search(r"date -d '(\d+) days ago'", workflow)
    kept = re.search(r"retention-days: (\d+)", workflow)
    assert due and kept
    assert int(due[1]) >= 14
    assert int(kept[1]) >= 2 * int(due[1])  # always two backups to choose from


def test_the_daily_check_does_not_touch_the_database() -> None:
    workflow = (WORKFLOWS / "neon-usage.yml").read_text(encoding="utf-8")
    assert "DATABASE_URL" not in workflow and "gjurme neon-usage" in workflow
