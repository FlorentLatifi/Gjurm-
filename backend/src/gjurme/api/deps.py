from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from gjurme.analytics.queries import Range
from gjurme.api.budget import FRONT_PAGE, BudgetSpent, ReaderBudget, VisitorShareSpent
from gjurme.api.security import client_ip, rate_key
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
        list[str] | None, Query(description="Restrict to source slugs", max_length=20)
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


def cached(
    request: Request,
    compute: Callable[[], Any],
    ttl: float | None = None,
    *,
    key: str | None = None,
    search_engine: bool = False,
) -> Any:
    """Serve an answer from the in-process cache, or compute it. Every public answer that reads
    the database goes through here: this is where the readers' budget is asked and charged.
    ``key``: the answer's name, when another endpoint gives the same one. ``search_engine``:
    readers come first (api/budget.py)."""
    state = request.app.state
    budget: ReaderBudget = state.budget
    key = key or cache_key(request)
    if not budget.enabled:
        return state.cache.get_or_set(key, compute, ttl)
    visitor = rate_key(client_ip(request, state.settings.trust_proxy_headers))
    front_page = key in FRONT_PAGE

    def within_budget() -> Any:
        budget.admit(visitor, front_page=front_page, search_engine=search_engine)
        with budget.metered(visitor):
            return compute()

    # The front page has a cache and computation slots of its own, which a flood of other
    # addresses can neither empty nor occupy, and is computed once per pipeline run: nothing
    # changes it in between.
    if front_page:
        copy = request.state.front_page = state.front_page.answer(key, within_budget)
        return copy.value
    budget.learn()
    # An answer made before the budget ran out beats none.
    try:
        return state.cache.get_or_set(key, within_budget, ttl, stale_on=(BudgetSpent,))
    except VisitorShareSpent as exc:
        if exc.visitor == visitor:
            raise
        # this request waited for the computation of a visitor who has used up their share
        return state.cache.get_or_set(key, within_budget, ttl, stale_on=(BudgetSpent,))


def cache_key(request: Request) -> str:
    """Path plus the endpoint's own query parameters, sorted, numbers normalized.

    Unknown parameters are left out and "007" counts as "7": otherwise ``?x=<random>`` (or a
    padded number) misses the cache on every request and turns each into database work.
    """
    names = _query_names(request.scope.get("route"))
    pairs = sorted(
        (name, str(int(value)) if value.isdigit() else value)
        for name, value in request.query_params.multi_items()
        if name in names
    )
    return request.url.path + "?" + urlencode(pairs)


_ROUTE_PARAMS: dict[int, frozenset[str]] = {}


def _query_names(route: Any) -> frozenset[str]:
    """Query parameter names a route accepts, its dependencies' included (computed once)."""
    if route is None:
        return frozenset()
    names = _ROUTE_PARAMS.get(id(route))
    if names is None:
        found: set[str] = set()
        stack = [route.dependant]
        while stack:
            dependant = stack.pop()
            found.update(p.alias for p in dependant.query_params)
            stack.extend(dependant.dependencies)
        names = _ROUTE_PARAMS[id(route)] = frozenset(found)
    return names
