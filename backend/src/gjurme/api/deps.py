from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from types import UnionType
from typing import Annotated, Any, Union, get_args, get_origin
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Query, Request
from pydantic import Field
from sqlalchemy.orm import Session

from gjurme.analytics.queries import Range
from gjurme.config import Settings

MAX_RANGE_DAYS = 366
DEFAULT_RANGE_DAYS = 30
SLUG_PATTERN = r"^[a-z0-9][a-z0-9-]{0,63}$"


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_db(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


DB = Annotated[Session, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_settings_dep)]


def local_today(settings: Settings) -> date:
    return datetime.now(ZoneInfo(settings.timezone)).date()


def date_range(
    settings: AppSettings,
    start: Annotated[date | None, Query(alias="from", description="First day (YYYY-MM-DD)")] = None,
    end: Annotated[date | None, Query(alias="to", description="Last day (YYYY-MM-DD)")] = None,
    days: Annotated[
        int | None, Query(ge=1, le=MAX_RANGE_DAYS, description="Window length ending at `to`")
    ] = None,
    source: Annotated[
        # the pattern is checked below, with an error naming the slug; declared here too, so
        # the OpenAPI schema does not call an invalid slug valid
        list[Annotated[str, Field(json_schema_extra={"pattern": SLUG_PATTERN})]] | None,
        Query(description="Restrict to source slugs", max_length=20),
    ] = None,
) -> Range:
    today = local_today(settings)
    end = end or today
    start = start or end - timedelta(days=(days or DEFAULT_RANGE_DAYS) - 1)
    if start > end:
        raise HTTPException(
            422, detail={"code": "invalid_range", "message": "`from` is after `to`"}
        )
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise HTTPException(
            422, detail={"code": "invalid_range", "message": f"range exceeds {MAX_RANGE_DAYS} days"}
        )
    if end > today + timedelta(days=1):
        raise HTTPException(
            422, detail={"code": "invalid_range", "message": "`to` is in the future"}
        )
    slugs = tuple(sorted(set(source or [])))
    for slug in slugs:
        if not re.match(SLUG_PATTERN, slug):
            raise HTTPException(
                422, detail={"code": "invalid_source", "message": f"invalid source slug: {slug!r}"}
            )
    return Range(start, end, slugs)


DateRangeDep = Annotated[Range, Depends(date_range)]


def cached(request: Request, compute: Callable[[], Any]) -> Any:
    """Serve an analytics result from the in-process TTL cache."""
    return request.app.state.cache.get_or_set(cache_key(request), compute)


def cache_key(request: Request) -> str:
    """Path plus the endpoint's own query parameters, sorted, numbers normalized.

    Unknown parameters are left out and an integer parameter's "007" counts as "7": otherwise
    ``?x=<random>`` (or a padded number) misses the cache on every request and turns each into
    database work. Only parameters declared as integers are normalized: a search for "007" is
    not a search for "7".
    """
    names = _query_names(request.scope.get("route"))
    pairs = sorted(
        (name, _normalized(value) if names[name] else value)
        for name, value in request.query_params.multi_items()
        if name in names
    )
    return request.url.path + "?" + urlencode(pairs)


def _normalized(value: str) -> str:
    """An integer's canonical spelling. ASCII digits only: ``str.isdigit`` accepts "²", which
    ``int()`` rejects, and stripping zeros needs no ``int()`` (nor its 4300-digit limit)."""
    if value.isascii() and value.isdigit():
        return value.lstrip("0") or "0"
    return value


# route id -> {query parameter name: declared as an integer}
_ROUTE_PARAMS: dict[int, dict[str, bool]] = {}


def _query_names(route: Any) -> dict[str, bool]:
    """Query parameters a route accepts, its dependencies' included, each with whether it is an
    integer (computed once per route)."""
    if route is None:
        return {}
    names = _ROUTE_PARAMS.get(id(route))
    if names is None:
        found: dict[str, bool] = {}
        stack = [route.dependant]
        while stack:
            dependant = stack.pop()
            for param in dependant.query_params:
                found[param.alias] = _is_int(param.field_info.annotation)
            stack.extend(dependant.dependencies)
        names = _ROUTE_PARAMS[id(route)] = found
    return names


def _is_int(annotation: Any) -> bool:
    """``int`` or ``int | None``."""
    if annotation is int:
        return True
    args = [a for a in get_args(annotation) if a is not type(None)]
    return get_origin(annotation) in (Union, UnionType) and args == [int]
