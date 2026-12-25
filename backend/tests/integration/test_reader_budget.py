"""The readers' budget for a free database (api/budget.py, ADR-043)."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import Session, sessionmaker

from gjurme.api import budget as rb
from gjurme.api.app import create_app
from gjurme.api.routers import ops, public, share
from gjurme.config import Settings
from tests.integration import budget_simulation as sim

pytestmark = pytest.mark.integration
TOKEN = "t" * 40
MB = 1024 * 1024
# Neon Free: 5 GB and 100 CU-hours a month, less the pipeline and the backups (docs/DEPLOYMENT.md)
MOST_GB = 2.7
MOST_CU_HOURS = 100 - 0.25 * 31 * 48 * (sim.RUN_LENGTH + sim.SLEEP) / 3600


# ------------------------------------------------------------------------------------------
# A month of it
# ------------------------------------------------------------------------------------------
def per_month(month: sim.Month) -> tuple[float, float]:
    """GB and CU-hours of 31 days at the pace after the savings are gone, plus the savings."""
    days, saved = month.days, rb.DAYS_SAVED
    return (
        month.mb / 1024 * (31 + saved) / (days + saved),
        month.cu_hours * (31 + saved) / (days + saved),
    )


def test_without_a_budget_one_request_every_few_minutes_uses_up_the_month(
    db: sessionmaker[Session],
) -> None:
    drip = sim.together(sim.front_page(), sim.every(270, "attacker 1"))
    _, cu_hours = per_month(sim.simulate(db, drip, 2, limited=False))
    assert cu_hours > MOST_CU_HOURS


@pytest.mark.parametrize(
    ("attack", "instances"),
    [
        (sim.flood(30, addresses=5000, instances=1), 1),  # many machines
        (sim.flood(30, addresses=5000, instances=8), 8),  # and many function instances
        (sim.every(270, "attacker 1", instance=None), 1),  # each time a new instance
    ],
    ids=["many addresses", "many instances", "new instances"],
)
def test_no_attack_uses_up_the_month_or_the_front_page(
    db: sessionmaker[Session], attack: Iterator[sim.Request], instances: int
) -> None:
    month = sim.simulate(db, sim.together(sim.front_page(), attack), 6)
    gb, cu_hours = per_month(month)
    assert gb < MOST_GB
    assert cu_hours < MOST_CU_HOURS
    assert month.share_served("front") == 1
    assert month.share_served("attacker") < 0.7


@pytest.mark.parametrize(
    "attack",
    [sim.flood(30, addresses=1, instances=1), sim.every(270, "attacker 1")],
    ids=["flood", "one request every few minutes"],
)
def test_one_address_leaves_the_others_their_pages(
    db: sessionmaker[Session], attack: Iterator[sim.Request]
) -> None:
    month = sim.simulate(db, sim.together(sim.front_page(), attack, sim.readers(40)), 6)
    assert month.share_served("reader") >= 0.95
    assert month.share_served("front") == 1
    assert month.share_served("attacker") < 0.7


def test_an_ordinary_day_is_not_limited(db: sessionmaker[Session]) -> None:
    month = sim.simulate(db, sim.together(sim.front_page(), sim.readers(80)), 6)
    assert set(month.answers) == {"front", "reader"}  # nobody had to wait
    assert month.share_served("reader") == 1


def test_search_engines_take_no_page_from_a_reader(db: sessionmaker[Session]) -> None:
    """150 stories crawled a day, each through an instance that remembers nothing (ADR-045)."""

    def month(own_rule: bool) -> sim.Month:
        crawl = sim.search_engines(150, own_rule=own_rule)
        return sim.simulate(db, sim.together(sim.front_page(), crawl, sim.readers(80)), 6)

    after = month(True)
    assert after.share_served("reader") == after.share_served("front") == 1
    assert after.share_served("crawler") > 0.3  # they come back for the rest
    assert month(False).share_served("reader") < 0.9


# ------------------------------------------------------------------------------------------
# The account
# ------------------------------------------------------------------------------------------
def limited(settings: Settings, **update: object) -> Settings:
    values = {
        "reader_transfer_mb_per_day": 80,
        "plan_awake_minutes_per_day": 720,
        "cdn_cache_seconds": 1800,
        "scheduler_interval_minutes": 30,
        "trust_proxy_headers": True,
        "admin_api_token": SecretStr(TOKEN),
        "rate_limit_per_minute": 10_000,
        "rate_limit_search_per_minute": 10_000,
    }
    return settings.model_copy(update=values | update)


def account(db: sessionmaker[Session]) -> dict[str, float]:
    with db() as s:
        value: dict[str, float] = s.execute(
            text("SELECT value FROM ops.settings WHERE key = 'reader_budget'")
        ).scalar_one()
    return value


def spend(db: sessionmaker[Session], **values: float) -> None:
    """Set what is left, as of now."""
    with db() as s, s.begin():
        s.execute(text("DELETE FROM ops.settings WHERE key = 'reader_budget'"))
        s.execute(
            text("""
            INSERT INTO ops.settings (key, value) SELECT 'reader_budget', jsonb_build_object(
              'at', extract(epoch FROM now()), 'until', 0,
              'bytes', CAST(:bytes AS float8), 'awake', CAST(:awake AS float8))"""),
            {"bytes": 240 * MB, "awake": 50_000, **values},
        )


def test_instances_that_ask_at_once_lose_nothing(
    db: sessionmaker[Session], settings: Settings
) -> None:
    """Eight instances book 10 x 1 MB each, all at the same time."""
    spend(db, bytes=239 * MB)
    instances = [rb.ReaderBudget(limited(settings), db) for _ in range(8)]
    barrier = threading.Barrier(8)

    def use(budget: rb.ReaderBudget, visitor: str) -> None:
        barrier.wait()
        for _ in range(10):
            budget.admit(visitor)
            with budget.metered(visitor):
                rb._meter.received += MB
        budget.admit(visitor)  # books the last one

    threads = [
        threading.Thread(target=use, args=(b, f"reader {i}")) for i, b in enumerate(instances)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    left = account(db)["bytes"] + 8 * rb.LEASE_BYTES
    assert left == pytest.approx((239 - 80) * MB, abs=0.1 * MB)


def test_the_pipelines_real_runs_decide_what_is_left_for_readers(
    db: sessionmaker[Session], settings: Settings
) -> None:
    def awake_minutes(run_minutes: float) -> float:
        with db() as s, s.begin():
            s.execute(text("TRUNCATE ops.pipeline_runs CASCADE"))
            s.execute(
                text("""
                INSERT INTO ops.pipeline_runs (trigger, stages, status, started_at, finished_at)
                SELECT 'schedule', '{ingest}', 'succeeded', at, at + make_interval(secs => :s)
                FROM generate_series(now() - interval '1 day', now() - interval '20 minutes',
                                     interval '30 minutes') AS at"""),
                {"s": run_minutes * 60},
            )
        rb.ReaderBudget(limited(settings), db).admit("reader")
        return account(db)["awake_day"] / 60

    assert awake_minutes(4) == pytest.approx(720 - 48 * 9)
    assert awake_minutes(6) == pytest.approx(720 - 48 * 11)
    assert awake_minutes(29) == pytest.approx(72)  # never nothing


def test_a_broken_account_does_not_close_the_site(
    db: sessionmaker[Session], settings: Settings
) -> None:
    client = TestClient(create_app(limited(settings), db))
    with db() as s, s.begin():
        s.execute(text("ALTER TABLE ops.settings RENAME TO settings_away"))
    try:
        assert client.get("/api/v1/stories?days=9").status_code == 200
    finally:
        with db() as s, s.begin():
            s.execute(text("ALTER TABLE ops.settings_away RENAME TO settings"))


# ------------------------------------------------------------------------------------------
# Over HTTP
# ------------------------------------------------------------------------------------------
@pytest.fixture
def app_db(db: sessionmaker[Session]) -> Iterator[tuple[sessionmaker[Session], list[str]]]:
    """A database of the app's own, and every statement it receives."""
    engine = create_engine(db.kw["bind"].url)
    statements: list[str] = []

    @event.listens_for(engine, "after_cursor_execute")
    def _seen(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        statements.append(statement)

    yield sessionmaker(bind=engine, expire_on_commit=False), statements
    engine.dispose()


def as_reader(ip: str) -> dict[str, str]:
    return {"X-Forwarded-For": ip}


FILL = {"story_id": "7", "article_id": "7", "entity_id": "7", "slug": "politics"}


def public_paths() -> list[str]:
    paths = [
        route.path.format(**FILL)
        for router in (public.router, share.share_router, ops.health_router)
        for route in router.routes
        if isinstance(route, APIRoute) and "GET" in route.methods
    ]
    return [p for p in paths if p not in {"/health", "/metrics"}]  # no database; admin token


def test_once_it_is_used_up_no_address_reaches_the_database(
    app_db: tuple[sessionmaker[Session], list[str]], settings: Settings
) -> None:
    """Every public route the app has, so that a new one cannot be forgotten."""
    factory, statements = app_db
    spend(factory, bytes=-1 * MB)
    client = TestClient(create_app(limited(settings), factory))
    assert client.get("/api/v1/articles", headers=as_reader("198.51.100.1")).status_code == 503
    statements.clear()
    paths = public_paths()
    assert len(paths) > 20
    for i, path in enumerate(paths):
        response = client.get(f"{path}?nocdn={i}", headers=as_reader(f"203.0.113.{i}"))
        assert response.status_code == 503, path
        assert response.json()["error"]["code"] == "over_budget"
        assert 120 <= int(response.headers["retry-after"]) <= 3600
        assert response.headers["cache-control"] == "no-store"
    assert statements == []


def test_the_front_page_outlives_the_budget_and_costs_nothing_in_between(
    app_db: tuple[sessionmaker[Session], list[str]], settings: Settings
) -> None:
    factory, statements = app_db
    spend(factory, bytes=20 * MB)  # less than the reserve
    client = TestClient(create_app(limited(settings), factory))
    assert client.get("/api/v1/stories?days=4").status_code == 503
    for path in rb.FRONT_PAGE:
        assert client.get(path).status_code == 200, path
    statements.clear()
    for i in range(3):
        for path in rb.FRONT_PAGE:
            response = client.get(f"{path}&nocdn={i}")
            assert response.status_code == 200, path
            assert "max-age" in response.headers["cdn-cache-control"]
    assert statements == []


def test_a_flood_cannot_push_the_front_page_out(
    app_db: tuple[sessionmaker[Session], list[str]], settings: Settings
) -> None:
    """Hundreds of other answers fill the cache and occupy its computation slots."""
    factory, statements = app_db
    app = create_app(limited(settings, api_max_concurrent_computations=1), factory)
    client = TestClient(app)
    latest = "/api/v1/stories?days=3&min_sources=2&page=1&page_size=8&sort=latest"
    assert client.get("/api/v1/status").status_code == 200
    statements.clear()
    for i in range(app.state.cache.max_items):
        app.state.cache.get_or_set(f"flood {i}", lambda: "x")
    hold, started = threading.Event(), threading.Event()
    busy = threading.Thread(
        target=app.state.cache.get_or_set, args=("slow", lambda: started.set() or hold.wait(10))
    )
    busy.start()
    started.wait(5)
    try:
        assert client.get("/api/v1/status").status_code == 200
        assert statements == []  # still in memory
        assert client.get(latest).status_code == 200  # and a slot for what is not
        assert client.get("/api/v1/stories?days=9").json()["error"]["code"] == "overloaded"
    finally:
        hold.set()
        busy.join()


def test_an_old_copy_beats_a_refusal(
    app_db: tuple[sessionmaker[Session], list[str]], settings: Settings
) -> None:
    factory, _ = app_db
    client = TestClient(create_app(limited(settings, api_cache_ttl_seconds=1), factory))
    assert client.get("/api/v1/stories?days=9").status_code == 200
    spend(factory, bytes=-1 * MB)
    client.app.state.budget._state = None  # type: ignore[attr-defined]  # 30 s later
    time.sleep(1.1)
    assert client.get("/api/v1/stories?days=9").status_code == 200
    assert client.get("/api/v1/stories?days=10").status_code == 503


def test_whoever_took_the_most_waits_first(
    app_db: tuple[sessionmaker[Session], list[str]], settings: Settings
) -> None:
    factory, _ = app_db
    spend(factory, bytes=110 * MB)  # less than half of what can be saved
    client = TestClient(create_app(limited(settings), factory))
    greedy, other = as_reader("203.0.113.1"), as_reader("203.0.113.2")
    assert client.get("/api/v1/stories?days=9", headers=greedy).status_code == 200
    budget: rb.ReaderBudget = client.app.state.budget  # type: ignore[attr-defined]
    with budget.metered("203.0.113.1"):
        rb._meter.received += 21 * MB
    refused = client.get("/api/v1/stories?days=10", headers=greedy)
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "over_budget")
    assert client.get("/api/v1/stories?days=10", headers=other).status_code == 200


def test_search_engines_wait_before_any_reader_does(
    db: sessionmaker[Session], settings: Settings
) -> None:
    client = TestClient(create_app(limited(settings), db))
    # a third of the savings left: no pipeline run is known, so the database would be woken
    spend(db, bytes=80 * MB, awake=20_000)
    crawl = client.get("/api/share/search/stories/1")
    assert crawl.status_code == 503 and int(crawl.headers["retry-after"]) >= 120
    assert client.get("/api/share/stories/1").status_code == 404  # someone shares it: answered
    assert client.get("/api/v1/stories/1").status_code == 404


def test_a_new_instance_learns_the_state_from_the_cdn(
    app_db: tuple[sessionmaker[Session], list[str]], settings: Settings
) -> None:
    factory, statements = app_db
    with factory() as s, s.begin():
        at = datetime.now(UTC) - timedelta(minutes=20)
        s.execute(
            text("""
            INSERT INTO ops.pipeline_runs (trigger, stages, status, started_at, finished_at)
            VALUES ('schedule', '{ingest}', 'succeeded', :at, :at + interval '4 minutes')"""),
            {"at": at},
        )
    spend(factory, awake=-600)
    warm = TestClient(create_app(limited(settings), factory))
    copy = warm.get("/api/v1/status").headers[rb.STATE_HEADER]
    statements.clear()

    cold = create_app(limited(settings), factory)
    cold.state.budget = rb.ReaderBudget(limited(settings), factory, cdn_state=lambda: copy)
    # as if the copy were a few minutes old: just asked, the database would still be awake
    state = rb._decode(copy)
    assert state is not None and state.clock is not None
    old = rb.json.dumps([state.at - 300, *rb.json.loads(copy)[1:]])
    cold.state.budget._cdn_state = lambda: old
    refused = TestClient(cold).get("/api/v1/stories?days=9")
    assert refused.json()["error"]["code"] == "over_budget"
    # the next run starts in 10 minutes and opens every page
    assert 9 * 60 <= int(refused.headers["retry-after"]) <= 12 * 60
    assert statements == []


@pytest.mark.parametrize("copy", [None, "", "[]", "[1]", "nonsense", '{"a":1}', "[1,2,3,4,1e99,5]"])
def test_a_copy_that_says_nothing_is_ignored(copy: str | None) -> None:
    assert rb._decode(copy) is None


def test_no_free_connection_is_a_503(
    db: sessionmaker[Session], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(limited(settings), db)

    def busy(*_: object, **__: object) -> None:
        raise PoolTimeout("QueuePool limit reached")

    monkeypatch.setattr(app.state.cache, "get_or_set", busy)
    response = TestClient(app).get("/api/v1/stories?days=9")
    assert (response.status_code, response.json()["error"]["code"]) == (503, "overloaded")


def test_your_own_database_has_no_budget(
    app_db: tuple[sessionmaker[Session], list[str]], settings: Settings
) -> None:
    factory, statements = app_db
    client = TestClient(create_app(settings, factory))
    response = client.get("/api/v1/status")
    assert response.status_code == 200 and rb.STATE_HEADER not in response.headers
    assert not any("reader_budget" in s for s in statements)
