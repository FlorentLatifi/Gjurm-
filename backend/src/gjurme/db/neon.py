"""How much of Neon's free quota is used, from Neon itself: ``gjurme neon-usage`` (ADR-038).

Past a monthly limit Neon stops the database until the next period, and the site with it. The
figures come from Neon's API, not from the database: asking does not wake the compute, and the
answer still comes when the database is already suspended. The command fails when a limit is
nearly used, or when the period's pace would use it up, so the daily workflow's failure e-mail
arrives while there is time to act.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx

API_URL = "https://console.neon.tech/api/v2/projects/"
# In the first days one backup would swing the projection past a limit.
PROJECT_AFTER = timedelta(days=7)


class NeonUsageError(RuntimeError):
    """The usage could not be read; the message is safe to print (it never holds the key)."""


@dataclass(frozen=True, slots=True)
class Quota:
    name: str
    unit: str
    used: float
    limit: float

    @property
    def share(self) -> float:
        return self.used / self.limit


@dataclass(frozen=True, slots=True)
class NeonUsage:
    quotas: tuple[Quota, ...]
    period_start: datetime | None = None
    period_end: datetime | None = None

    def elapsed(self, now: datetime) -> float | None:
        """The share of the period that has passed, once it is long enough to project from."""
        if self.period_start is None or self.period_end is None:
            return None
        if not self.period_start + PROJECT_AFTER <= now < self.period_end:
            return None
        return (now - self.period_start) / (self.period_end - self.period_start)


def parse_project(
    project: dict[str, Any], *, limit_cu_hours: float, limit_transfer_gb: float
) -> NeonUsage:
    """The usage in Neon's project details. ``compute_time_seconds`` counts CU-seconds, and
    Neon's gigabyte is 10^9 bytes."""
    try:
        compute = float(project["compute_time_seconds"]) / 3600
        transfer = float(project["data_transfer_bytes"]) / 1e9
    except (KeyError, TypeError, ValueError) as exc:
        raise NeonUsageError(f"Neon's answer has no usable usage figures ({exc!r})") from None
    return NeonUsage(
        quotas=(
            Quota("compute", "CU-hours", compute, limit_cu_hours),
            Quota("transfer", "GB", transfer, limit_transfer_gb),
        ),
        period_start=_time(project.get("consumption_period_start")),
        period_end=_time(project.get("consumption_period_end")),
    )


def _time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def fetch_usage(
    project_id: str,
    api_key: str,
    *,
    limit_cu_hours: float,
    limit_transfer_gb: float,
    client: httpx.Client | None = None,
) -> NeonUsage:
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        response = client.get(
            API_URL + quote(project_id, safe=""), headers={"Authorization": f"Bearer {api_key}"}
        )
        response.raise_for_status()
        project = response.json()["project"]
    except httpx.HTTPStatusError as exc:
        raise NeonUsageError(f"Neon's API answered HTTP {exc.response.status_code}") from None
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise NeonUsageError(f"Neon's API could not be read ({type(exc).__name__})") from None
    finally:
        if own:
            client.close()
    return parse_project(
        project, limit_cu_hours=limit_cu_hours, limit_transfer_gb=limit_transfer_gb
    )


def describe(usage: NeonUsage, now: datetime, warn_percent: int) -> tuple[list[str], list[str]]:
    """The report's lines, and the warnings among them (none: all is well)."""
    lines, warnings = [], []
    elapsed = usage.elapsed(now)
    for q in usage.quotas:
        line = f"{q.name}: {q.used:.1f} of {q.limit:g} {q.unit} ({q.share:.0%})"
        projected = q.share / elapsed if elapsed else None
        if projected is not None:
            line += f", {projected:.0%} by the end of the period at this pace"
        lines.append(line)
        if q.share * 100 >= warn_percent or (projected is not None and projected >= 1):
            warnings.append(line)
    if usage.period_end is not None:
        lines.append(f"the period ends {usage.period_end:%Y-%m-%d %H:%M} UTC")
    return lines, warnings
