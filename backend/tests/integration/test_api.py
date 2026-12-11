from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from gjurme.api.app import create_app
from gjurme.config import Settings
from gjurme.db.models import Article, Enrichment, PipelineRun, Source, Story
from gjurme.enrichment.schema import EnrichmentOutput
from gjurme.enrichment.service import apply_output, requeue
from gjurme.ingestion.normalize import normalize_key, sha256_hex
from gjurme.runtime_settings import ENRICHMENT_PAUSE, RUN_REQUEST, get_setting
from tests.integration.helpers import add_source

pytestmark = pytest.mark.integration
TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
TZ = ZoneInfo("Europe/Tirane")


def today() -> date:
    return datetime.now(TZ).date()


def make_article(
    s: Session,
    source_id: int,
    title: str,
    day: date,
    *,
    topic: str = "politics",
    sentiment: str = "neutral",
    score: float = 0.0,
    entities: list[tuple[str, str]] | None = None,
    hidden: bool = False,
    hour: int = 10,
    at: datetime | None = None,
) -> int:
    """``at`` (an exact moment) overrides ``day``/``hour`` for time-window tests."""
    published = at or datetime(day.year, day.month, day.day, hour, tzinfo=TZ).astimezone(UTC)
    day = published.astimezone(TZ).date()
    art = Article(
        source_id=source_id,
        url=f"https://x.example.com/{sha256_hex(title, str(day))}",
        canonical_url="x",
        url_hash=sha256_hex(title, str(day), str(source_id)),
        title=title,
        title_normalized=normalize_key(title),
        title_hash=sha256_hex(title),
        excerpt="SECRET-EXCERPT publisher text",
        language="sq",
        published_at=published,
        published_date=day,
        content_hash=sha256_hex(title),
        is_hidden=hidden,
    )
    s.add(art)
    s.flush()
    apply_output(
        s,
        art.id,
        EnrichmentOutput(
            language="sq",
            primary_topic=topic,
            secondary_topics=[],
            sentiment=sentiment,
            sentiment_score=score,
            event_type="other",
            summary_en=f"Summary of {title}",
            summary_sq=f"Përmbledhje e {title}",
            entities=[{"name": n, "type": t} for n, t in (entities or [])],
            countries=["XK"],
            confidence=0.9,
        ),
    )
    return art.id


@pytest.fixture
def dataset(db: sessionmaker[Session]) -> dict[str, Any]:
    t = today()
    ids: dict[str, Any] = {}
    with db() as s, s.begin():
        a = add_source(s, "alfa")
        b = add_source(s, "beta")
        # Elections: 2 articles in the previous week, 8 in the current week → accelerating.
        for i in range(8):
            make_article(
                s,
                a.id if i % 2 else b.id,
                f"Zgjedhjet lajmi {i}",
                t - timedelta(days=i % 7),
                topic="elections",
                sentiment="positive",
                score=0.5,
                entities=[("KQZ", "organization")],
            )
        for i in range(2):
            make_article(
                s, a.id, f"Zgjedhjet e vjetra {i}", t - timedelta(days=8 + i), topic="elections"
            )
        # Crime: negative.
        for i in range(5):
            make_article(
                s,
                b.id,
                f"Arrestim në Prizren {i}",
                t - timedelta(days=i),
                topic="crime_justice",
                sentiment="negative",
                score=-0.6,
                entities=[("Policia e Kosovës", "organization"), ("Prizren", "location")],
            )
        # A person spiking now: 6 mentions within the last 24 hours, none before. Relative to the
        # current time (not fixed hours of "today"), so the test passes at any time of day.
        now = datetime.now(UTC)
        ids["spike_times"] = [now - timedelta(hours=i + 1) for i in range(6)]
        for i, at in enumerate(ids["spike_times"]):
            make_article(
                s,
                a.id,
                f"Drita Berisha deklaratë {i}",
                t,
                at=at,
                entities=[("Drita Berisha", "person"), ("KQZ", "organization")],
            )
        ids["hidden"] = make_article(
            s,
            a.id,
            "Artikull i fshehur pas kërkesës",
            t,
            entities=[("Drita Berisha", "person")],
            hidden=True,
        )
        ids["visible"] = make_article(
            s, b.id, "Artikull i dukshëm për Prizren", t, entities=[("Prizren", "location")]
        )
        s.add(
            PipelineRun(
                trigger="schedule",
                stages=["ingest"],
                status="succeeded",
                started_at=datetime.now(UTC) - timedelta(minutes=5),
                finished_at=datetime.now(UTC) - timedelta(minutes=4),
            )
        )
    return ids


@pytest.fixture
def api_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "admin_api_token": SecretStr(TOKEN),
            "api_cache_ttl_seconds": 0,
            "rate_limit_per_minute": 10_000,
            "rate_limit_search_per_minute": 10_000,
            "cors_origins": ["https://gjurme.example"],
        }
    )


@pytest.fixture
def client(db: sessionmaker[Session], api_settings: Settings) -> TestClient:
    return TestClient(create_app(api_settings, db))


# ------------------------------------------------------------------------------------------
def test_health_and_ready(client: TestClient) -> None:
    assert client.get("/health").json()["status"] == "ok"
    ready = client.get("/health/ready").json()
    from alembic.script import ScriptDirectory

    from gjurme.cli import alembic_config

    head = ScriptDirectory.from_config(alembic_config("")).get_current_head()
    assert ready["database"] is True and ready["migrations"] == head


def test_ready_reports_database_down(api_settings: Settings) -> None:
    def broken() -> Session:
        raise RuntimeError("db down")

    app = create_app(api_settings, broken)  # type: ignore[arg-type]
    resp = TestClient(app).get("/health/ready")
    assert resp.status_code == 503 and resp.json()["database"] is False


def test_overview_numbers(client: TestClient, dataset: dict[str, Any]) -> None:
    body = client.get("/api/v1/analytics/overview", params={"days": 7}).json()
    # 8 elections + 5 crime + 6 person + 1 visible = 20 in the last 7 days (hidden excluded)
    assert body["articles"] == 20
    # elections i=0 and i=7 (7 % 7 == 0), crime i=0, the person articles dated today (all 6
    # except shortly after midnight, when some of the last 24 hours fall on yesterday), the visible
    spike_today = sum(at.astimezone(TZ).date() == today() for at in dataset["spike_times"])
    assert body["today"] == 2 + 1 + spike_today + 1
    assert body["top_topic"]["slug"] == "elections"
    assert body["sentiment"]["negative"] == 5 and body["sentiment"]["positive"] == 8
    assert body["articles_total"] == 22  # hidden excluded


def test_topic_momentum(client: TestClient, dataset: dict[str, Any]) -> None:
    body = client.get("/api/v1/analytics/trends/topics").json()
    elections = next(i for i in body["items"] if i["slug"] == "elections")
    assert elections == {
        "slug": "elections",
        "name_en": "Elections",
        "name_sq": "Zgjedhje",
        "current": 8,
        "previous": 2,
        "growth": pytest.approx((8 - 2) / 5),
    }
    assert "max(previous, 5)" in body["method"]


def test_entity_spike(client: TestClient, dataset: dict[str, Any]) -> None:
    items = client.get("/api/v1/analytics/trends/entities").json()["items"]
    drita = next(i for i in items if i["name"] == "Drita Berisha")
    assert drita["last_24h"] == 6 and drita["is_spike"] and drita["z"] == 6.0


def test_topics_and_detail(client: TestClient, dataset: dict[str, Any]) -> None:
    topics = client.get("/api/v1/topics", params={"days": 7}).json()
    assert topics[0]["slug"] in ("elections", "politics")
    assert len(topics) == 19  # every taxonomy topic is listed, zero-filled
    detail = client.get("/api/v1/topics/crime_justice", params={"days": 7}).json()
    assert sum(p["articles"] for p in detail["series"]) == 5
    assert {e["name"] for e in detail["top_entities"]} == {"Policia e Kosovës", "Prizren"}
    assert client.get("/api/v1/topics/nonexistent").status_code == 404


def test_entities_list_detail_and_search(client: TestClient, dataset: dict[str, Any]) -> None:
    people = client.get("/api/v1/entities", params={"type": "person", "days": 7}).json()
    assert [p["name"] for p in people] == ["Drita Berisha"]
    assert people[0]["mentions"] == 6  # hidden article not counted
    # Unfiltered ranking takes a different SQL path (no entity join); numbers must agree.
    everyone = client.get("/api/v1/entities", params={"days": 7}).json()
    assert next(e for e in everyone if e["name"] == "Drita Berisha") == people[0]
    mentions = [e["mentions"] for e in everyone]
    assert mentions == sorted(mentions, reverse=True) and len(everyone) > 1
    found = client.get("/api/v1/entities", params={"q": "prizr"}).json()
    assert found[0]["name"] == "Prizren"
    detail = client.get(f"/api/v1/entities/{found[0]['id']}", params={"days": 7}).json()
    assert detail["mentions"] == 6
    assert {c["name"] for c in detail["co_mentions"]} == {"Policia e Kosovës"}


def test_articles_search_filters_and_never_leaks_excerpt(
    client: TestClient, dataset: dict[str, Any]
) -> None:
    resp = client.get("/api/v1/articles", params={"q": "Arrestim", "page_size": 2})
    body = resp.json()
    assert body["total"] == 5 and body["pages"] == 3 and len(body["items"]) == 2
    assert "SECRET-EXCERPT" not in resp.text and "excerpt" not in resp.text
    neg = client.get("/api/v1/articles", params={"sentiment": "negative"}).json()
    assert neg["total"] == 5
    by_topic = client.get("/api/v1/articles", params={"topic": "elections", "days": 7}).json()
    assert by_topic["total"] == 8
    by_source = client.get("/api/v1/articles", params={"source": "beta", "days": 30}).json()
    assert all(i["source_slug"] == "beta" for i in by_source["items"])
    oldest = client.get("/api/v1/articles", params={"sort": "oldest"}).json()["items"][0]
    assert oldest["title"].startswith("Zgjedhjet e vjetra")


def test_hidden_article_is_invisible(client: TestClient, dataset: dict[str, Any]) -> None:
    assert client.get(f"/api/v1/articles/{dataset['hidden']}").status_code == 404
    detail = client.get(f"/api/v1/articles/{dataset['visible']}")
    assert detail.status_code == 200 and "SECRET-EXCERPT" not in detail.text
    listed = client.get("/api/v1/articles", params={"q": "fshehur"}).json()
    assert listed["total"] == 0


def test_sources_compare(client: TestClient, dataset: dict[str, Any]) -> None:
    rows = {r["slug"]: r for r in client.get("/api/v1/sources", params={"days": 7}).json()}
    assert rows["beta"]["negative"] == 5
    assert rows["alfa"]["articles"] + rows["beta"]["articles"] == 20


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"from": "2026-09-10", "to": "2026-09-01"}, "invalid_range"),
        ({"from": "2020-01-01", "to": "2026-01-01"}, "invalid_range"),
        ({"to": "2099-01-01"}, "invalid_range"),
        ({"days": 0}, "validation_error"),
        ({"source": "BAD SLUG!"}, "invalid_source"),
    ],
)
def test_invalid_ranges(client: TestClient, params: dict[str, Any], code: str) -> None:
    resp = client.get("/api/v1/analytics/overview", params=params)
    assert resp.status_code == 422 and resp.json()["error"]["code"] == code


def test_invalid_article_params(client: TestClient) -> None:
    for params in (
        {"page_size": 1000},
        {"page": 0},
        {"sort": "random"},
        {"q": "x"},
        {"sentiment": "angry"},
        {"topic": "DROP TABLE"},
    ):
        resp = client.get("/api/v1/articles", params=params)
        assert resp.status_code == 422, params


def test_sql_injection_attempt_is_inert(client: TestClient, dataset: dict[str, Any]) -> None:
    resp = client.get("/api/v1/articles", params={"q": "' OR 1=1; DROP TABLE core.articles; --"})
    assert resp.status_code == 200 and resp.json()["total"] == 0
    assert client.get("/api/v1/articles").json()["total"] == 22


def test_security_and_cache_headers(client: TestClient) -> None:
    resp = client.get("/api/v1/topics")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in resp.headers["content-security-policy"]
    assert resp.headers["cache-control"].startswith("public, max-age=60")
    assert len(resp.headers["x-request-id"]) >= 8
    assert client.get("/api/v1/status").headers["cache-control"] == "public, max-age=30"
    assert client.get("/api/v1/admin/runs", headers=AUTH).headers["cache-control"] == "no-store"
    rid = client.get("/health", headers={"X-Request-ID": "trace-12345678"})
    assert rid.headers["x-request-id"] == "trace-12345678"


def test_api_answers_are_fetchable_but_never_indexed(client: TestClient) -> None:
    """robots.txt lets search engines fetch /api/v1/ (the pages they render read it); the JSON
    answers themselves carry noindex, the share pages and the sitemap do not."""
    assert client.get("/api/v1/topics").headers["x-robots-tag"] == "noindex"
    assert client.get("/api/v1/stories/999999").headers["x-robots-tag"] == "noindex"
    assert client.get("/health").headers["x-robots-tag"] == "noindex"
    first = client.get("/api/v1/topics")
    again = client.get("/api/v1/topics", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.headers["x-robots-tag"] == "noindex"
    assert "x-robots-tag" not in client.get("/api/share/sitemap.xml").headers
    assert "x-robots-tag" not in client.get("/api/share/stories/999999").headers


def test_cdn_cache_header_only_when_configured(
    db: sessionmaker[Session], api_settings: Settings, client: TestClient
) -> None:
    assert "cdn-cache-control" not in client.get("/api/v1/topics").headers
    behind_cdn = TestClient(
        create_app(api_settings.model_copy(update={"cdn_cache_seconds": 300}), db)
    )
    public = behind_cdn.get("/api/v1/topics")
    # no pipeline run yet: nothing will change the answer soon, so the whole CDN_CACHE_SECONDS
    assert public.headers["cdn-cache-control"] == (
        "public, max-age=300, stale-while-revalidate=900, stale-if-error=604800"
    )
    assert public.headers["cache-control"].startswith("public, max-age=60")  # browsers: as before
    assert "cdn-cache-control" in behind_cdn.get("/api/share/sitemap.xml").headers
    # private, failed and uncacheable answers never reach the CDN's cache
    assert "cdn-cache-control" not in behind_cdn.get("/api/v1/admin/runs", headers=AUTH).headers
    assert "cdn-cache-control" not in behind_cdn.get("/api/v1/stories/999999").headers
    assert "cdn-cache-control" not in behind_cdn.get("/health").headers


def test_cdn_keeps_answers_until_just_after_the_next_run(
    db: sessionmaker[Session], api_settings: Settings
) -> None:
    """Free hosting (ADR-037): answers expire a couple of minutes after the next pipeline run
    should end, while that run keeps the database awake; status is cached like the rest."""
    now = datetime.now(UTC)
    with db() as s, s.begin():
        s.add(
            PipelineRun(
                trigger="test",
                stages=["ingest"],
                status="succeeded",
                started_at=now - timedelta(minutes=10),
                finished_at=now - timedelta(minutes=6),
            )
        )
    cfg = api_settings.model_copy(
        update={"cdn_cache_seconds": 1800, "scheduler_interval_minutes": 30}
    )
    client = TestClient(create_app(cfg, db))
    for path in ("/api/v1/topics", "/api/v1/status", "/api/share/sitemap.xml"):
        header = client.get(path).headers["cdn-cache-control"]
        ttl = int(header.split("max-age=")[1].split(",")[0])
        # next run: started 10 min ago + 30 min interval + 4 min run + 2 min margin
        assert 25 * 60 <= ttl <= 26 * 60, (path, header)
        assert header.endswith("stale-while-revalidate=1800, stale-if-error=604800")
    # browsers keep a short max-age
    assert client.get("/api/v1/topics").headers["cache-control"].startswith("public, max-age=60")
    assert client.get("/api/v1/status").headers["cache-control"] == "public, max-age=30"


def test_unchanged_answers_revalidate_with_304(client: TestClient, dataset: dict[str, Any]) -> None:
    first = client.get("/api/v1/topics", params={"days": 7})
    etag = first.headers["etag"]
    assert etag.startswith('W/"') and first.json()
    again = client.get("/api/v1/topics", params={"days": 7}, headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.content == b""
    assert again.headers["etag"] == etag
    assert again.headers["cache-control"].startswith("public, max-age=60")
    assert again.headers["x-content-type-options"] == "nosniff"
    # a strong form of the same tag, or one of several, matches too (weak comparison)
    strong = etag.removeprefix("W/")
    assert (
        client.get(
            "/api/v1/topics", params={"days": 7}, headers={"If-None-Match": f'"x", {strong}'}
        ).status_code
        == 304
    )
    # another answer, or a stale tag, gets the full body
    other = client.get("/api/v1/topics", params={"days": 30}, headers={"If-None-Match": etag})
    assert other.status_code == 200 and other.headers["etag"] != etag
    stale = client.get("/api/v1/topics", params={"days": 7}, headers={"If-None-Match": 'W/"0"'})
    assert stale.status_code == 200 and stale.json() == first.json()
    # private answers are never tagged
    assert "etag" not in client.get("/api/v1/admin/runs", headers=AUTH).headers


def test_cors(client: TestClient) -> None:
    ok = client.options(
        "/api/v1/topics",
        headers={"Origin": "https://gjurme.example", "Access-Control-Request-Method": "GET"},
    )
    assert ok.headers.get("access-control-allow-origin") == "https://gjurme.example"
    bad = client.options(
        "/api/v1/topics",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in bad.headers


def test_rate_limit(db: sessionmaker[Session], api_settings: Settings) -> None:
    app = create_app(api_settings.model_copy(update={"rate_limit_per_minute": 3}), db)
    c = TestClient(app)
    codes = [c.get("/api/v1/topics/taxonomy").status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    limited = c.get("/api/v1/topics/taxonomy")
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["retry-after"]) >= 1
    assert c.get("/health").status_code == 200  # health is never rate limited


def test_admin_requires_token(client: TestClient, db, settings: Settings) -> None:  # type: ignore[no-untyped-def]
    assert client.get("/api/v1/admin/runs").status_code == 401
    assert (
        client.get("/api/v1/admin/runs", headers={"Authorization": "Bearer nope"}).status_code
        == 401
    )
    no_token = TestClient(create_app(settings, db))
    assert no_token.get("/api/v1/admin/runs", headers=AUTH).status_code == 503


def test_admin_actions(client: TestClient, db, dataset: dict[str, Any]) -> None:  # type: ignore[no-untyped-def]
    runs = client.get("/api/v1/admin/runs", headers=AUTH).json()
    assert runs[0]["status"] == "succeeded"
    assert client.post("/api/v1/admin/pipeline/run", headers=AUTH).status_code == 202
    assert client.post(
        "/api/v1/admin/enrichment/pause", headers=AUTH, json={"reason": "budget review"}
    ).json() == {"paused": True}
    assert (
        client.post("/api/v1/admin/enrichment/pause", headers=AUTH, json={"reason": ""}).status_code
        == 422
    )
    with db() as s:
        assert get_setting(s, RUN_REQUEST)["pending"] is True  # type: ignore[index]
        assert get_setting(s, ENRICHMENT_PAUSE)["paused"] is True  # type: ignore[index]
    costs = client.get("/api/v1/admin/costs", headers=AUTH).json()
    assert costs["enrichment_paused"] is True and costs["daily_budget_usd"] == 5.0

    visible = dataset["visible"]
    assert (
        client.post(
            f"/api/v1/admin/articles/{visible}/hide",
            headers=AUTH,
            json={"reason": "publisher request"},
        ).status_code
        == 200
    )
    assert client.get(f"/api/v1/articles/{visible}").status_code == 404
    assert client.post(f"/api/v1/admin/articles/{visible}/unhide", headers=AUTH).status_code == 200
    assert client.get(f"/api/v1/articles/{visible}").status_code == 200
    assert client.post("/api/v1/admin/articles/999999/unhide", headers=AUTH).status_code == 404
    assert (
        client.post(f"/api/v1/admin/articles/{visible}/reenrich", headers=AUTH).status_code == 202
    )
    with db() as s:
        art = s.get(Article, visible)
        assert art is not None and art.enrichment_status == "pending"

    assert (
        client.post(
            "/api/v1/admin/sources/alfa/disable", headers=AUTH, json={"reason": "terms review"}
        ).json()["is_active"]
        is False
    )
    assert client.post("/api/v1/admin/sources/zzz/enable", headers=AUTH).status_code == 404
    assert isinstance(client.get("/api/v1/admin/failures", headers=AUTH).json()["enrichment"], list)


def test_metrics_access(client: TestClient, dataset: dict[str, Any]) -> None:
    direct = client.get("/metrics")
    assert direct.status_code == 200 and "gjurme_articles_ingested_24h" in direct.text
    proxied = client.get("/metrics", headers={"X-Forwarded-For": "8.8.8.8"})
    assert proxied.status_code == 401
    assert client.get("/metrics", headers={**AUTH, "X-Forwarded-For": "8.8.8.8"}).status_code == 200


def test_public_status(client: TestClient, dataset: dict[str, Any]) -> None:
    body = client.get("/api/v1/status").json()
    assert body["last_run_status"] == "succeeded" and body["status"] in ("ok", "degraded")
    assert body["minutes_since_success"] < 10


def test_public_status_is_cached_briefly_and_reports_lost_sources(
    db,
    api_settings: Settings,  # type: ignore[no-untyped-def]
    dataset: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gjurme.api.routers.ops as ops

    calls: list[int] = []
    real = ops._public_status
    monkeypatch.setattr(ops, "_public_status", lambda *a: calls.append(1) or real(*a))
    c = TestClient(create_app(api_settings, db))  # the response cache TTL is 0 here
    first = c.get("/api/v1/status")
    assert first.headers["Cache-Control"] == "public, max-age=30"
    assert c.get("/api/v1/status").json() == first.json() and len(calls) == 1

    with db() as s, s.begin():  # a run in progress is not a problem
        s.add(PipelineRun(trigger="schedule", stages=["ingest"], status="running"))
    running = TestClient(create_app(api_settings, db)).get("/api/v1/status").json()
    assert running["last_run_status"] == "running" and running["status"] == "ok"

    def status_with_failures(n: int) -> str:
        with db() as s, s.begin():
            s.execute(update(Source).where(Source.slug == "beta").values(consecutive_failures=n))
        body = TestClient(create_app(api_settings, db)).get("/api/v1/status").json()
        return str(body["status"])

    threshold = api_settings.source_failure_partial_threshold
    assert status_with_failures(threshold - 1) == "ok"  # a blip: back on the next run
    assert status_with_failures(threshold) == "degraded"  # failing again and again
    status_with_failures(0)
    with db() as s, s.begin():  # one outlet auto-disabled after failing in a row
        s.execute(
            update(Source)
            .where(Source.slug == "beta")
            .values(is_active=False, verification_status="failing", disabled_reason="auto-disabled")
        )
    assert TestClient(create_app(api_settings, db)).get("/api/v1/status").json()["status"] == (
        "degraded"
    )
    with db() as s, s.begin():  # the operator then disables it in sources.yaml: a decision
        s.execute(
            update(Source)
            .where(Source.slug == "beta")
            .values(disabled_reason="disabled in sources.yaml")
        )
    switched_off = TestClient(create_app(api_settings, db)).get("/api/v1/status").json()
    assert switched_off["status"] == "ok"
    beta = next(s for s in switched_off["sources"] if s["slug"] == "beta")
    assert beta["verification_status"] == "failing" and "auto_disabled" not in beta
    with db() as s, s.begin():  # nothing is collected any more
        s.execute(update(Source).values(is_active=False))
    assert TestClient(create_app(api_settings, db)).get("/api/v1/status").json()["status"] == (
        "stale"
    )


def _current_enrichment(s: Session, article_id: int, provider: str, model: str) -> None:
    s.add(
        Enrichment(
            article_id=article_id,
            provider=provider,
            model=model,
            prompt_version="v1.0",
            schema_version="test",
            status="succeeded",
            attempt=1,
            input_hash=sha256_hex(str(article_id), provider),
            is_current=True,
        )
    )


def _story(s: Session, members: list[int], *, rep: int | None, day: date | None = None) -> int:
    """A story of the given articles, dated ``day`` (by default its first article's)."""
    arts = s.scalars(select(Article).where(Article.id.in_(members))).all()
    first = min(a.published_at for a in arts)
    story = Story(
        first_published_at=first,
        last_published_at=max(a.published_at for a in arts),
        published_date=day or min(a.published_date for a in arts),
        representative_article_id=rep,
    )
    s.add(story)
    s.flush()
    s.execute(update(Article).where(Article.id.in_(members)).values(story_id=story.id))
    return story.id


def test_front_page_share_counts_the_stories_the_front_page_shows(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    """The banner's front-page figure: stories of 2+ outlets from the last three local days,
    all their visible analysed articles, and the article each story shows its headline from."""
    t = today()
    with db() as s, s.begin():
        a, b = add_source(s, "alfa").id, add_source(s, "beta").id

        def art(src: int, title: str, day: date, hour: int, provider: str | None) -> int:
            aid = make_article(s, src, title, day, hour=hour)
            if provider:
                _current_enrichment(s, aid, provider, provider)
            return aid

        # shown headline analysed by AI, one other article by rules
        lead = art(a, "Kuvendi voton", t, 9, "anthropic")
        _story(s, [lead, art(b, "Kuvendi voton sot", t, 8, "fake")], rep=lead)
        # the representative is hidden: the story shows its earliest visible article (rules)
        hidden = make_article(s, b, "Qeveria vendos", t, hidden=True, hour=7)
        early = art(a, "Qeveria vendos sot", t, 8, "fake")
        _story(s, [hidden, early, art(b, "Qeveria vendos dje", t, 11, "anthropic")], rep=hidden)
        # a member not analysed yet: not counted in the shares
        _story(
            s, [art(a, "Zgjedhjet", t, 10, "fake"), art(b, "Zgjedhjet sot", t, 12, None)], rep=None
        )
        # not on the front page: one outlet only, and a story of two outlets four days ago
        _story(
            s,
            [art(a, "Lajm i vetëm", t, 9, "fake"), art(a, "Lajm i vetëm 2", t, 10, "fake")],
            rep=None,
        )
        old = t - timedelta(days=3)
        _story(
            s, [art(a, "E vjetër", old, 9, "fake"), art(b, "E vjetër 2", old, 9, "fake")], rep=None
        )
    front = client.get("/api/v1/status").json()["analysis"]["front_page"]
    assert front == {
        "days": 3,
        "min_sources": 2,
        "stories": 3,
        "articles": 5,  # 6 visible members, one without an analysis
        "ai_share": 0.4,
        "headline_ai_share": round(1 / 3, 3),  # the earliest of "Zgjedhjet" is the rules'
    }


def test_analysis_method_is_disclosed(
    client: TestClient, db: sessionmaker[Session], dataset: dict[str, Any]
) -> None:
    """Rule-based (keyword) analysis must be labelled as such everywhere the public sees it."""
    no_front_page = {
        "days": 3,
        "min_sources": 2,
        "stories": 0,
        "articles": 0,
        "ai_share": None,
        "headline_ai_share": None,
    }
    assert client.get("/api/v1/status").json()["analysis"] == {
        "mode": "none",
        "rule_based_share": None,
        "model": None,
        "front_page": no_front_page,
    }
    with db() as s, s.begin():
        ids = s.scalars(select(Article.id).where(~Article.is_hidden).order_by(Article.id)).all()
        rules_id, ai_id = ids[0], ids[1]
        _current_enrichment(s, rules_id, "fake", "fake")
        _current_enrichment(s, ai_id, "anthropic", "claude-sonnet-5")
        for other in ids[2:5]:
            _current_enrichment(s, other, "fake", "fake")
        # two outlets (beta, alfa) report one story whose headline is the rule-analysed article
        _story(s, [rules_id, ai_id], rep=rules_id)
    client.app.state.cache.clear()  # the status is cached for 30 s
    analysis = client.get("/api/v1/status").json()["analysis"]
    assert analysis == {
        "mode": "mixed",
        "rule_based_share": 0.8,
        "model": "claude-sonnet-5",
        "front_page": {
            **no_front_page,
            "stories": 1,
            "articles": 2,
            "ai_share": 0.5,
            "headline_ai_share": 0.0,
        },
    }

    rules = client.get(f"/api/v1/articles/{rules_id}").json()
    assert (rules["analysis_method"], rules["analysis_model"]) == ("rules", None)
    ai = client.get(f"/api/v1/articles/{ai_id}").json()
    assert (ai["analysis_method"], ai["analysis_model"]) == ("ai", "claude-sonnet-5")

    # Once an API key exists, rule-based analyses can be queued for the LLM in one step.
    with db() as s, s.begin():
        assert requeue(s, provider="fake") == 4
        statuses = s.scalars(select(Article.enrichment_status).where(Article.id == ai_id)).all()
    assert statuses == ["succeeded"]


def test_openapi_documents_every_public_route(client: TestClient) -> None:
    spec = client.get("/api/openapi.json").json()
    paths = set(spec["paths"])
    for expected in (
        "/api/v1/analytics/overview",
        "/api/v1/articles",
        "/api/v1/entities/{entity_id}",
        "/api/v1/topics/{slug}",
        "/api/v1/sources",
        "/api/v1/status",
        "/api/v1/admin/costs",
    ):
        assert expected in paths
    assert client.get("/api/docs").status_code == 200


def test_docs_load_only_pinned_assets_with_integrity(client: TestClient) -> None:
    # The docs pages share the site's origin (and its readers' localStorage): every script and
    # stylesheet they load from elsewhere is an exact version checked by its hash.
    import re

    for page in ("/api/docs", "/api/redoc"):
        resp = client.get(page)
        assert resp.status_code == 200
        assert "Content-Security-Policy" in resp.headers
        tags = re.findall(r"<(?:script|link)\b[^>]*>", resp.text)
        external = [t for t in tags if re.search(r'(?:src|href)="https://', t)]
        assert external, page
        for tag in external:
            if 'rel="shortcut icon"' in tag:
                continue  # an image: no code
            assert 'integrity="sha384-' in tag and 'crossorigin="anonymous"' in tag, tag
            assert re.search(r"@\d+\.\d+\.\d+/", tag), tag  # an exact version, not a tag like @5


def test_unhandled_errors_do_not_leak(
    db,
    api_settings: Settings,  # type: ignore[no-untyped-def]
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gjurme.analytics.queries as q

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("password=hunter2 in stack trace")

    monkeypatch.setattr(q, "topics", boom)
    app = create_app(api_settings, db)
    c = TestClient(app, raise_server_exceptions=False)
    resp = c.get("/api/v1/topics", headers={"X-Request-ID": "trace-500-abc"})
    assert resp.status_code == 500 and "hunter2" not in resp.text
    assert resp.json()["error"]["code"] == "internal_error"
    # handled inside the request middleware: traceable, with the usual headers, and counted
    assert resp.headers["X-Request-ID"] == "trace-500-abc"
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    counted = app.state.metrics.requests.labels("GET", "/api/v1/topics", 500)._value.get()
    assert counted == 1


def test_unknown_parameters_do_not_bypass_the_cache(
    db,
    api_settings: Settings,  # type: ignore[no-untyped-def]
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gjurme.analytics.queries as q

    calls: list[int] = []
    real = q.topics
    monkeypatch.setattr(q, "topics", lambda *a, **k: calls.append(1) or real(*a, **k))
    c = TestClient(create_app(api_settings.model_copy(update={"api_cache_ttl_seconds": 600}), db))
    for params in ({"days": 7}, {"days": "007", "x": "a"}, {"x": "b", "days": 7, "cb": "c"}):
        assert c.get("/api/v1/topics", params=params).status_code == 200
    assert len(calls) == 1
    c.get("/api/v1/topics", params={"days": 8})
    assert len(calls) == 2  # a real parameter still selects a different response


def test_only_integer_parameters_are_normalized_in_the_cache_key(
    db,
    api_settings: Settings,  # type: ignore[no-untyped-def]
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gjurme.analytics.queries as q

    searched: list[str | None] = []
    real = q.search_articles
    monkeypatch.setattr(
        q, "search_articles", lambda *a, **k: searched.append(k.get("q")) or real(*a, **k)
    )
    c = TestClient(create_app(api_settings.model_copy(update={"api_cache_ttl_seconds": 600}), db))
    for term in ("007", "07"):  # a search term made of digits is text, not a number
        assert c.get("/api/v1/articles", params={"q": term, "page": 1}).status_code == 200
    assert searched == ["007", "07"]
    # ...while a padded page number still shares the cached answer
    assert c.get("/api/v1/articles", params={"q": "007", "page": "01"}).status_code == 200
    assert len(searched) == 2


@pytest.mark.parametrize("value", ["²²", "١٢", "x²"])
def test_non_ascii_digits_in_a_parameter_are_not_a_server_error(
    db,
    api_settings: Settings,  # type: ignore[no-untyped-def]
    value: str,
) -> None:
    # str.isdigit() accepts superscripts that int() rejects: this once answered 500
    c = TestClient(
        create_app(api_settings.model_copy(update={"api_cache_ttl_seconds": 600}), db),
        raise_server_exceptions=False,
    )
    assert c.get("/api/v1/articles", params={"q": value}).status_code == 200
    assert c.get("/api/v1/stories", params={"q": value}).status_code == 200
    # a duplicate of an integer parameter is in the key too, and must not break it either
    resp = c.get("/api/v1/topics", params=[("days", "7"), ("days", value)])
    assert resp.status_code in (200, 422)


def test_overload_answers_503_with_retry_after(
    db,
    api_settings: Settings,  # type: ignore[no-untyped-def]
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gjurme.api.security import Overloaded

    app = create_app(api_settings, db)

    def busy(*_a: Any, **_k: Any) -> Any:
        raise Overloaded

    monkeypatch.setattr(app.state.cache, "get_or_set", busy)
    resp = TestClient(app).get("/api/v1/topics")
    assert resp.status_code == 503 and resp.headers["Retry-After"] == "5"
    assert resp.json()["error"]["code"] == "overloaded" and "X-Request-ID" in resp.headers


def test_cache_invalidated_by_admin_mutation(
    db,
    api_settings: Settings,  # type: ignore[no-untyped-def]
    dataset: dict[str, Any],
) -> None:
    c = TestClient(create_app(api_settings.model_copy(update={"api_cache_ttl_seconds": 600}), db))
    before = c.get("/api/v1/analytics/overview", params={"days": 7}).json()["articles"]
    c.post(
        f"/api/v1/admin/articles/{dataset['visible']}/hide",
        headers=AUTH,
        json={"reason": "takedown"},
    )
    after = c.get("/api/v1/analytics/overview", params={"days": 7}).json()["articles"]
    assert after == before - 1
    with db() as s:
        assert s.scalar(select(Article.is_hidden).where(Article.id == dataset["visible"]))


def test_volume_and_sentiment_series(client: TestClient, dataset: dict[str, Any]) -> None:
    vol = client.get("/api/v1/analytics/volume", params={"days": 7}).json()
    assert len(vol["series"]) == 7  # gap-filled
    assert sum(p["articles"] for p in vol["series"]) == 20
    assert vol["series"][-1]["ma7"] == pytest.approx(20 / 7, abs=0.01)
    grouped = client.get("/api/v1/analytics/volume", params={"days": 7, "group_by": "source"})
    assert {p["key"] for p in grouped.json()["series"]} == {"alfa", "beta"}
    by_topic = client.get("/api/v1/analytics/volume", params={"days": 7, "group_by": "topic"})
    assert "elections" in {p["key"] for p in by_topic.json()["series"]}
    sent = client.get("/api/v1/analytics/sentiment", params={"days": 7}).json()
    assert sum(p["negative"] for p in sent["series"]) == 5
    groups = client.get(
        "/api/v1/analytics/sentiment", params={"days": 7, "group_by": "topic"}
    ).json()["groups"]
    assert groups[0]["key"] == "crime_justice" and groups[0]["average"] == -0.6
    shift = client.get("/api/v1/analytics/sentiment/shift").json()
    assert "window_days" in shift and "method" in shift


def test_albanian_names_and_methods_for_the_site(
    client: TestClient, dataset: dict[str, Any]
) -> None:
    """The site's default language is Albanian: topic names, descriptions and method notes."""
    overview = client.get("/api/v1/analytics/overview", params={"days": 7}).json()
    assert overview["top_topic"]["name_sq"] == "Zgjedhje"
    momentum = client.get("/api/v1/analytics/trends/topics").json()
    assert "max(më parë, 5)" in momentum["method_sq"]
    for path in ("volume", "sentiment", "sentiment/shift", "trends/entities"):
        body = client.get(f"/api/v1/analytics/{path}").json()
        assert body["method_sq"] and body["method_sq"] != body["method"], path
    detail = client.get("/api/v1/topics/crime_justice", params={"days": 7}).json()["topic"]
    assert detail["name_sq"] == "Krim, Drejtësi & Korrupsion"
    assert detail["description_sq"].startswith("Krimi, policia")
    row = next(
        r for r in client.get("/api/v1/sources", params={"days": 7}).json() if r["top_topics"]
    )
    assert {"name_en", "name_sq"} <= set(row["top_topics"][0])
    item = client.get("/api/v1/articles", params={"days": 7, "topic": "elections"}).json()["items"][
        0
    ]
    assert item["topic_name"] == "Elections" and item["topic_name_sq"] == "Zgjedhje"


def test_cooccurrence(client: TestClient, dataset: dict[str, Any]) -> None:
    pairs = client.get("/api/v1/analytics/cooccurrence", params={"days": 7}).json()
    names = {frozenset((p["a_name"], p["b_name"])): p["together"] for p in pairs}
    assert names[frozenset(("Drita Berisha", "KQZ"))] == 6
    assert names[frozenset(("Policia e Kosovës", "Prizren"))] == 5


def test_taxonomy(client: TestClient) -> None:
    topics = client.get("/api/v1/topics/taxonomy").json()
    assert [t["slug"] for t in topics][:3] == ["politics", "elections", "kosovo_serbia"]
