from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from gjurme.config import Settings
from gjurme.db.models import (
    Article,
    ArticleEntity,
    ArticleTopic,
    Enrichment,
    Entity,
    LLMQuota,
    Source,
    Story,
)
from gjurme.enrichment.pricing import Usage
from gjurme.enrichment.prompt import PROMPT_VERSION
from gjurme.enrichment.providers import FakeProvider, LLMError, LLMResult
from gjurme.enrichment.quota import QuotaConfig, begin_run, note
from gjurme.enrichment.service import enrich_stage, load_queue, requeue, run_enrichment
from gjurme.ingestion.normalize import normalize_key, sha256_hex
from gjurme.runtime_settings import ENRICHMENT_PAUSE, put_setting
from tests.integration.helpers import add_source

pytestmark = pytest.mark.integration

GOOD = {
    "language": "sq",
    "primary_topic": "crime_justice",
    "secondary_topics": ["politics"],
    "sentiment": "negative",
    "sentiment_score": -0.6,
    "event_type": "investigation_arrest",
    "summary_en": "Police in Prizren arrested two people suspected of smuggling.",
    "summary_sq": "Policia në Prizren arrestoi dy persona të dyshuar për kontrabandë.",
    "entities": [
        {"name": "Policia e Kosovës", "type": "organization"},
        {"name": "Prizren", "type": "location"},
        {"name": "Hashim Invented", "type": "person"},
    ],
    "countries": ["XK"],
    "confidence": 0.85,
}


@dataclass
class ScriptedProvider:
    """Provider returning scripted outcomes; each call pops the next one (repeats the last)."""

    outcomes: list[Any]
    model: str = "claude-sonnet-5"
    name: str = "anthropic"
    calls: int = 0
    usage: Usage = field(
        default_factory=lambda: Usage(input_tokens=300, output_tokens=200, cache_read_tokens=1400)
    )

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        self.calls += 1
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        text = outcome if isinstance(outcome, str) else json.dumps(outcome)
        return LLMResult(
            text=text, model=self.model, usage=self.usage, latency_ms=42, request_id="req_x"
        )


def _articles(db: sessionmaker[Session], n: int, *, same_text: bool = False) -> list[int]:
    ids = []
    with db() as s, s.begin():
        src = add_source(s, "src")
        for i in range(n):
            title = (
                "Policia arreston dy persona në Prizren"
                if same_text
                else (f"Policia arreston dy persona në Prizren, rasti {i}")
            )
            art = Article(
                source_id=src.id,
                url=f"https://src.example.com/{i}",
                canonical_url=f"https://src.example.com/{i}",
                url_hash=sha256_hex(str(i)),
                title=title,
                title_normalized=normalize_key(title),
                title_hash=sha256_hex(title),
                excerpt="Policia e Kosovës njoftoi arrestimin për kontrabandë.",
                language="sq",
                published_at=datetime(2026, 9, 24, 10, i % 60, tzinfo=UTC),
                published_date=date(2026, 9, 24),
                content_hash=sha256_hex(title, str(i)),
            )
            s.add(art)
            s.flush()
            ids.append(art.id)
    return ids


def test_successful_enrichment_persists_everything(db, settings: Settings) -> None:
    [aid] = _articles(db, 1)
    stats = run_enrichment(db, settings, ScriptedProvider([GOOD]))
    assert stats.succeeded == 1 and stats.entities_dropped_ungrounded == 1
    with db() as s:
        art = s.get(Article, aid)
        assert art is not None
        assert art.enrichment_status == "succeeded" and art.sentiment_label == "negative"
        assert art.primary_topic is not None and art.primary_topic.slug == "crime_justice"
        assert art.countries == ["XK"] and art.summary_en.startswith("Police in Prizren")
        assert art.summary_sq is not None and art.summary_sq.startswith("Policia në Prizren")
        topics = s.execute(select(ArticleTopic.topic_id, ArticleTopic.is_primary)).all()
        assert len(topics) == 2 and sum(p for _, p in topics) == 1
        names = set(s.scalars(select(Entity.name)))
        assert names == {"Policia e Kosovës", "Prizren"}  # invented person dropped
        enr = s.scalar(select(Enrichment))
        assert enr is not None and enr.is_current and enr.status == "succeeded"
        assert enr.prompt_version == PROMPT_VERSION and enr.model == "claude-sonnet-5"
        assert enr.cost_usd > 0 and enr.latency_ms == 42 and enr.request_id == "req_x"
        assert enr.quality_flags == {"entities_ungrounded": ["Hashim Invented"]}


def test_common_nouns_are_dropped_and_flagged(db, settings: Settings) -> None:
    _articles(db, 1)
    out = {
        **GOOD,
        "entities": [
            {"name": "Prizren", "type": "location"},
            {"name": "policët", "type": "person"},
            {"name": "qytetarëve", "type": "person"},
        ],
    }
    stats = run_enrichment(db, settings, ScriptedProvider([out]))
    assert stats.succeeded == 1 and stats.entities_dropped_not_proper == 2
    with db() as s:
        assert set(s.scalars(select(Entity.name))) == {"Prizren"}
        enr = s.scalar(select(Enrichment))
        assert enr is not None
        assert enr.quality_flags == {"entities_not_proper": ["policët", "qytetarëve"]}


def test_entities_are_shared_across_articles(db, settings) -> None:
    _articles(db, 3)
    run_enrichment(db, settings, ScriptedProvider([GOOD]))
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Entity)) == 2
        assert s.scalar(select(func.count()).select_from(ArticleEntity)) == 6


def test_identical_content_is_served_from_cache(db, settings) -> None:
    _articles(db, 3, same_text=True)
    provider = ScriptedProvider([GOOD])
    stats = run_enrichment(db, settings.model_copy(update={"enrich_concurrency": 1}), provider)
    assert provider.calls == 1 and stats.cached == 2 and stats.succeeded == 1
    with db() as s:
        statuses = sorted(s.scalars(select(Enrichment.status)))
        assert statuses == ["cached", "cached", "succeeded"]
        assert (
            s.scalar(select(func.sum(Enrichment.cost_usd)).where(Enrichment.status == "cached"))
            == 0
        )


def test_low_confidence_counts_a_model_not_the_keyword_rules(db, settings) -> None:
    """The keyword rules are unsure by design and say so on the page; the check is for a model."""
    from gjurme.quality.checks import check_low_confidence

    ids = _articles(db, 4)
    run_enrichment(db, settings, FakeProvider(), article_ids=ids[:2])
    with db() as s:
        rules_only = check_low_confidence(s)
    assert rules_only.status == "pass" and rules_only.details["rule_based"] == 2
    unsure = {**GOOD, "confidence": 0.2}
    run_enrichment(db, settings, ScriptedProvider([unsure]), article_ids=ids[2:])
    with db() as s:
        result = check_low_confidence(s)
    assert (result.status, result.observed) == ("warn", 1.0)
    assert result.details == {"low_confidence": 2, "enriched": 2, "rule_based": 2}


def test_a_used_up_quota_is_not_a_failure_rate(db, settings) -> None:
    """A free tier's quota runs out daily (429): the check is for a model that really fails."""
    from gjurme.quality.checks import check_enrichment_failure_rate

    ids = _articles(db, 24)
    run_enrichment(db, settings, ScriptedProvider([GOOD, GOOD]), article_ids=ids[:2])
    quota = LLMError("rate_limited", "HTTP 429: quota", retryable=True)
    run_enrichment(db, settings, ScriptedProvider([quota]), article_ids=ids[2:3])
    broken = LLMError("server_error", "HTTP 500", retryable=True)
    run_enrichment(db, settings, ScriptedProvider([broken]), article_ids=ids[3:4])
    with db() as s:
        few = check_enrichment_failure_rate(s)
    # 1 of 3 answered calls (the 429 is not one): too few calls for a rate, only recorded
    assert (few.status, few.threshold) == ("pass", None)
    assert (few.details["failed"], few.details["attempts"], few.details["rate_limited"]) == (
        1,
        3,
        1,
    )
    run_enrichment(db, settings, ScriptedProvider([GOOD]), article_ids=ids[4:21])
    with db() as s:
        result = check_enrichment_failure_rate(s)
    assert (result.status, result.observed) == ("pass", 0.05)  # 1 of 20
    run_enrichment(db, settings, ScriptedProvider([broken]), article_ids=ids[21:])
    with db() as s:
        result = check_enrichment_failure_rate(s)
    assert result.status == "warn" and result.details["failed"] == 4  # 4 of 23
    assert result.details["failed_by"] == {"claude-sonnet-5: server_error": 4}


def test_rule_based_share_warns_only_where_a_model_is_configured(
    db, settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every article ends up analysed whichever model stopped, so the share of the keyword
    rules is the only sign that the models no longer cover the news."""
    from gjurme.quality import checks

    ids = _articles(db, 20)
    model = settings.model_copy(update={"llm_provider": "openai_compatible"})
    monkeypatch.setattr(checks, "get_settings", lambda: model)
    run_enrichment(db, settings, ScriptedProvider([GOOD] * 8), article_ids=ids[:8])
    run_enrichment(db, settings, FakeProvider(), article_ids=ids[8:])
    with db() as s:
        mixed = checks.check_rule_based_share(s)
    assert (mixed.status, mixed.observed) == ("warn", 0.6)
    assert mixed.details == {"rule_based": 12, "analysed": 20}

    run_enrichment(db, settings, FakeProvider(), article_ids=ids[:7])
    with db() as s:
        assert checks.check_rule_based_share(s).status == "fail"  # 19 of 20: alerts
        rules_mode = settings.model_copy(update={"llm_provider": "fake"})
        monkeypatch.setattr(checks, "get_settings", lambda: rules_mode)
        chosen = checks.check_rule_based_share(s)
    assert (chosen.status, chosen.severity, chosen.observed) == ("pass", "info", 0.95)


def test_invalid_output_recorded_and_retried_later(db, settings) -> None:
    [aid] = _articles(db, 1)
    stats = run_enrichment(db, settings, ScriptedProvider(["{not json"]))
    assert stats.failed == {"invalid": 1}
    with db() as s:
        art = s.get(Article, aid)
        enr = s.scalar(select(Enrichment))
        assert (
            art is not None and art.enrichment_status == "failed" and art.enrichment_attempts == 1
        )
        assert (
            enr is not None
            and enr.raw_response == "{not json"
            and "malformed JSON" in (enr.error or "")
        )
    # next run retries and succeeds
    run_enrichment(db, settings, ScriptedProvider([GOOD]))
    with db() as s:
        art = s.get(Article, aid)
        assert (
            art is not None
            and art.enrichment_status == "succeeded"
            and art.enrichment_attempts == 2
        )


def test_attempts_exhausted_stop_retries(db, settings) -> None:
    _articles(db, 1)
    cfg = settings.model_copy(update={"enrich_max_attempts": 2})
    for _ in range(4):
        run_enrichment(db, cfg, ScriptedProvider(["garbage"]))
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Enrichment)) == 2


def test_refusal_is_terminal(db, settings) -> None:
    [aid] = _articles(db, 1)
    run_enrichment(
        db,
        settings,
        ScriptedProvider(
            [LLMError("refused", "declined", retryable=False, usage=Usage(input_tokens=100))]
        ),
    )
    with db() as s:
        art = s.get(Article, aid)
        assert art is not None and art.enrichment_status == "skipped"
    assert run_enrichment(db, settings, ScriptedProvider([GOOD])).queued == 0


def test_circuit_breaker_stops_the_stage(db, settings) -> None:
    _articles(db, 20)
    cfg = settings.model_copy(
        update={"enrich_circuit_breaker_threshold": 3, "enrich_concurrency": 1}
    )
    provider = ScriptedProvider([LLMError("overloaded", "529", retryable=True)])
    stats = run_enrichment(db, cfg, provider)
    assert stats.circuit_open and provider.calls == 3


def test_used_up_rate_limit_stops_and_keeps_attempts(db, settings) -> None:
    """A free tier's daily quota (429 after the provider's own retries) is not the articles'
    fault: the stage stops, and no article loses an attempt to it."""
    _articles(db, 5)
    cfg = settings.model_copy(update={"enrich_concurrency": 1})
    provider = ScriptedProvider([LLMError("rate_limited", "HTTP 429: quota", retryable=True)])
    stats = run_enrichment(db, cfg, provider)
    assert stats.rate_limited and not stats.circuit_open and provider.calls == 1
    assert stats.as_dict()["rate_limited"] is True
    with db() as s:
        assert set(s.scalars(select(Article.enrichment_attempts))) == {0}
        assert set(s.scalars(select(Article.enrichment_status))) == {"pending"}
    # the next run, with quota again, analyses them all
    assert run_enrichment(db, cfg, ScriptedProvider([GOOD])).succeeded == 5


def test_fatal_error_stops_immediately_and_keeps_attempts(db, settings) -> None:
    _articles(db, 5)
    cfg = settings.model_copy(update={"enrich_concurrency": 1})
    provider = ScriptedProvider(
        [LLMError("auth", "invalid x-api-key", retryable=False, fatal=True)]
    )
    stats = run_enrichment(db, cfg, provider)
    assert stats.fatal_error and provider.calls == 1
    with db() as s:
        assert set(s.scalars(select(Article.enrichment_attempts))) == {0}
        assert set(s.scalars(select(Article.enrichment_status))) == {"pending"}


def test_daily_budget_is_enforced(db, settings) -> None:
    _articles(db, 50)
    # Each call's pessimistic estimate is ~$0.018 for sonnet-5 (1500 max output tokens), so a
    # $0.05 budget admits only a couple of calls; the rest stay pending.
    cfg = settings.model_copy(update={"llm_daily_budget_usd": 0.05, "enrich_concurrency": 1})
    provider = ScriptedProvider([GOOD])
    stats = run_enrichment(db, cfg, provider)
    assert stats.budget_exhausted
    assert 1 <= provider.calls <= 20
    with db() as s:
        spent = s.scalar(select(func.sum(Enrichment.cost_usd)))
        assert spent is not None and spent <= Decimal("0.05")
        assert s.scalar(select(func.count()).where(Article.enrichment_status == "pending")) > 0


def test_budget_counts_spend_from_earlier_runs(db, settings) -> None:
    _articles(db, 10)
    cfg = settings.model_copy(update={"llm_daily_budget_usd": 0.04, "enrich_concurrency": 1})
    run_enrichment(db, cfg, ScriptedProvider([GOOD]))
    second = ScriptedProvider([GOOD])
    stats = run_enrichment(db, cfg, second)
    assert stats.budget_exhausted and stats.spent_today_usd > 0


def test_kill_switch(db, settings) -> None:
    _articles(db, 3)
    with db() as s, s.begin():
        put_setting(s, ENRICHMENT_PAUSE, {"paused": True, "reason": "cost review"}, "test")
    provider = ScriptedProvider([GOOD])
    stats = run_enrichment(db, settings, provider)
    assert provider.calls == 0 and "cost review" in (stats.skipped_reason or "")


def test_reenrichment_keeps_history_and_single_current(db, settings) -> None:
    [aid] = _articles(db, 1)
    run_enrichment(db, settings, ScriptedProvider([GOOD]))
    with db() as s, s.begin():
        assert requeue(s, article_ids=[aid]) == 1
    changed = {**GOOD, "primary_topic": "politics", "sentiment": "neutral", "sentiment_score": 0.0}
    run_enrichment(db, settings, ScriptedProvider([changed]))
    with db() as s:
        rows = s.execute(select(Enrichment.is_current, Enrichment.status)).all()
        assert len(rows) == 2 and sum(r.is_current for r in rows) == 1
        art = s.get(Article, aid)
        assert art is not None and art.primary_topic is not None
        assert art.primary_topic.slug == "politics" and art.sentiment_label == "neutral"


def test_hidden_articles_are_never_sent(db, settings) -> None:
    [aid] = _articles(db, 1)
    with db() as s, s.begin():
        art = s.get(Article, aid)
        assert art is not None
        art.is_hidden = True
    assert run_enrichment(db, settings, ScriptedProvider([GOOD])).queued == 0


def test_fake_provider_end_to_end(db, settings) -> None:
    _articles(db, 5)
    stats = run_enrichment(db, settings, FakeProvider())
    assert stats.succeeded == 5 and stats.cost_usd == 0


def test_local_model_end_to_end_is_free_and_counted_as_ai(db, settings) -> None:
    """A local model over the OpenAI-compatible API: stored like Claude, priced at zero."""
    import httpx

    from gjurme.analytics.queries import analysis_mode
    from gjurme.enrichment.pricing import register_price
    from gjurme.enrichment.providers import OpenAICompatibleProvider

    def answer(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(GOOD)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1900, "completion_tokens": 260},
            },
        )

    register_price("local-test:4b", 0, 0)
    provider = OpenAICompatibleProvider(
        base_url="http://ollama:11434/v1",
        model="local-test:4b",
        max_output_tokens=1500,
        timeout_seconds=5,
        max_retries=0,
        transport=httpx.MockTransport(answer),
    )
    ids = _articles(db, 3)
    stats = run_enrichment(db, settings, provider)
    assert stats.succeeded == 3 and stats.cost_usd == 0 and stats.entities_dropped_ungrounded == 3

    with db() as s:
        rows = s.scalars(select(Enrichment).where(Enrichment.article_id.in_(ids))).all()
        assert {(r.provider, r.model, r.cost_usd) for r in rows} == {
            ("openai_compatible", "local-test:4b", Decimal(0))
        }
        assert s.get(Article, ids[0]).enrichment_status == "succeeded"
        mode = analysis_mode(s, date(2026, 9, 25))
        assert mode["mode"] == "ai" and mode["model"] == "local-test:4b"


def test_two_runs_at_once_record_every_call(db, settings) -> None:
    """A unique index allows one current analysis per article; the second run's insert used to
    raise, fail the stage and drop paid calls from the day's spend."""
    import threading
    import time

    ids = _articles(db, 12)

    class Slow(ScriptedProvider):
        def complete(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
            time.sleep(0.03)  # both runs are mid-call on the same articles
            return super().complete(system, user, schema)

    providers = [Slow([GOOD]), Slow([GOOD])]
    errors: list[BaseException] = []

    def run(provider: Slow) -> None:
        try:
            run_enrichment(db, settings.model_copy(update={"enrich_concurrency": 4}), provider)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(p,)) for p in providers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with db() as s:
        recorded = s.scalar(select(func.count()).select_from(Enrichment))
        current = s.execute(
            select(Enrichment.article_id, func.count())
            .where(Enrichment.is_current.is_(True))
            .group_by(Enrichment.article_id)
        ).all()
    assert recorded == sum(p.calls for p in providers)  # every paid call is in the spend
    assert sorted(a for a, _ in current) == ids and all(n == 1 for _, n in current)


def test_time_limit_leaves_the_rest_for_the_next_run(db, settings) -> None:
    import time

    _articles(db, 6)

    class Slow(ScriptedProvider):
        def complete(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
            time.sleep(0.6)
            return super().complete(system, user, schema)

    cfg = settings.model_copy(update={"enrich_max_seconds": 1, "enrich_concurrency": 1})
    stats = run_enrichment(db, cfg, Slow([GOOD]))
    assert stats.time_limited and stats.queued == 6 and 1 <= stats.attempted < 6
    with db() as s:
        waiting = s.scalar(
            select(func.count()).select_from(Article).where(Article.enrichment_status == "pending")
        )
    assert waiting == 6 - stats.attempted


def test_first_claude_call_of_a_run_goes_alone(db, settings) -> None:
    """The cached system prompt is readable only once a response has started: sent together,
    the first calls of a run would each pay a cache write."""
    import threading
    import time

    _articles(db, 5)
    spans: list[tuple[float, float]] = []
    lock = threading.Lock()

    class Timed(ScriptedProvider):
        def complete(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
            start = time.monotonic()
            time.sleep(0.05)
            result = super().complete(system, user, schema)
            with lock:
                spans.append((start, time.monotonic()))
            return result

    run_enrichment(db, settings.model_copy(update={"enrich_concurrency": 4}), Timed([GOOD]))
    spans.sort()
    first_end = spans[0][1]
    assert len(spans) == 5 and all(start >= first_end for start, _ in spans[1:])
    assert any(b[0] < a[1] for a, b in pairwise(spans[1:]))  # then in parallel


# --- the fallback chain: first model, fallback model, keyword rules ---------------------------
QUOTA = LLMError("rate_limited", "HTTP 429: quota", retryable=True)


def _age(db: sessionmaker[Session], ids: list[int], hours: float) -> None:
    with db() as s, s.begin():
        s.execute(
            update(Article)
            .where(Article.id.in_(ids))
            .values(ingested_at=datetime.now(UTC) - timedelta(hours=hours))
        )


def _with_fallback(settings: Settings, monkeypatch: pytest.MonkeyPatch, fallback: Any) -> Settings:
    monkeypatch.setattr("gjurme.enrichment.service.build_fallback_provider", lambda _s: fallback)
    return settings.model_copy(update={"enrich_concurrency": 1})


def test_fallback_model_takes_over_when_the_quota_is_used_up(db, settings, monkeypatch) -> None:
    ids = _articles(db, 4)
    backup = ScriptedProvider([GOOD], model="llama-backup", name="openai_compatible")
    cfg = _with_fallback(settings, monkeypatch, backup)
    result = enrich_stage(db, cfg, ScriptedProvider([QUOTA]))
    assert result["rate_limited"] and not result["circuit_open"]
    assert result["fallback"]["succeeded"] == 4 and backup.calls == 4
    assert "rules" not in result
    with db() as s:
        models = set(s.scalars(select(Enrichment.model).where(Enrichment.is_current)))
        assert models == {"llama-backup"}
        assert {s.get(Article, i).enrichment_status for i in ids} == {"succeeded"}  # type: ignore[union-attr]


def test_no_fallback_while_the_first_model_works(db, settings, monkeypatch) -> None:
    _articles(db, 3)
    backup = ScriptedProvider([GOOD], model="llama-backup", name="openai_compatible")
    cfg = _with_fallback(settings, monkeypatch, backup)
    result = enrich_stage(db, cfg, ScriptedProvider([GOOD]))
    assert result["succeeded"] == 3 and "fallback" not in result and backup.calls == 0


def test_rules_analyse_what_no_model_could_in_time(db, settings, monkeypatch) -> None:
    old = _articles(db, 3)
    _age(db, old[:2], hours=2)
    cfg = _with_fallback(settings, monkeypatch, None).model_copy(
        update={"enrich_rules_after_minutes": 60}
    )
    result = enrich_stage(db, cfg, ScriptedProvider([QUOTA]))
    assert result["rules"]["succeeded"] == 2
    with db() as s:
        providers = dict(
            s.execute(
                select(Enrichment.article_id, Enrichment.provider).where(Enrichment.is_current)
            ).all()
        )
        assert providers == {old[0]: "fake", old[1]: "fake"}
        fresh = s.get(Article, old[2])
        assert fresh is not None and fresh.enrichment_status == "pending"  # still the model's


def test_rules_leave_articles_that_wait_for_a_better_analysis(db, settings, monkeypatch) -> None:
    """After `reanalyse`, articles keep their rule analysis until the model reaches them; the
    rules must not take them back."""
    ids = _articles(db, 2)
    run_enrichment(db, settings, FakeProvider())
    with db() as s, s.begin():
        assert requeue(s, provider="fake") == 2
    _age(db, ids, hours=5)
    cfg = _with_fallback(settings, monkeypatch, None).model_copy(
        update={"enrich_rules_after_minutes": 60}
    )
    result = enrich_stage(db, cfg, ScriptedProvider([QUOTA]))
    assert "rules" not in result
    with db() as s:
        assert set(s.scalars(select(Article.enrichment_status))) == {"pending"}


def test_rules_never_run_when_the_rules_are_the_model(db, settings, monkeypatch) -> None:
    ids = _articles(db, 2)
    _age(db, ids, hours=2)
    cfg = settings.model_copy(update={"enrich_rules_after_minutes": 60})
    result = enrich_stage(db, cfg, FakeProvider())
    assert result["succeeded"] == 2 and "rules" not in result and "fallback" not in result


# --- several articles in one request (LLM_BATCH_SIZE) -----------------------------------------
def _batch(*entries: Any) -> dict[str, Any]:
    """A batch answer: (id, analysis) pairs."""
    return {"results": [{"id": i, "analysis": a} for i, a in entries]}


@dataclass
class BatchProvider(ScriptedProvider):
    """Scripted, and records what each request carried."""

    model: str = "gemini-test"
    name: str = "openai_compatible"
    requests: list[tuple[int, int | None]] = field(default_factory=list)  # (articles, tokens)

    def complete(  # type: ignore[override]
        self,
        system: str,
        user: str,
        schema: dict[str, Any],
        *,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        self.requests.append((user.count("<headline>"), max_output_tokens))
        assert ("Several articles in one request" in system) == ("results" in schema["properties"])
        return super().complete(system, user, schema)


def _batched(settings: Settings, size: int) -> Settings:
    return settings.model_copy(update={"enrich_concurrency": 1, "llm_batch_size": size})


def test_several_articles_share_one_request(db, settings) -> None:
    ids = _articles(db, 5)
    provider = BatchProvider(
        [_batch((1, GOOD), (2, GOOD), (3, GOOD)), _batch((2, GOOD), (1, GOOD))],
        usage=Usage(input_tokens=3001, output_tokens=900),
    )
    stats = run_enrichment(db, _batched(settings, 3), provider, batch_size=3)
    assert provider.requests == [(3, 1800), (2, 1500)]  # room for three answers, then the floor
    assert (stats.succeeded, stats.batches, stats.batch_fallbacks) == (5, 2, 0)
    assert stats.entities_dropped_ungrounded == 5  # grounded article by article
    assert (stats.input_tokens, stats.output_tokens) == (6002, 1800)  # shared out exactly
    with db() as s:
        assert {s.get(Article, i).enrichment_status for i in ids} == {"succeeded"}  # type: ignore[union-attr]
        rows = s.scalars(select(Enrichment).where(Enrichment.is_current)).all()
        assert len(rows) == 5 and {r.model for r in rows} == {"gemini-test"}
        assert sorted(r.input_tokens for r in rows) == [1000, 1000, 1001, 1500, 1501]


def test_an_article_missing_from_a_batch_answer_is_asked_for_alone(db, settings) -> None:
    """One odd article must not cost the others their analysis, nor go without one."""
    _articles(db, 4)
    broken = {**GOOD, "primary_topic": "not_a_topic"}
    provider = BatchProvider([_batch((1, GOOD), (2, broken), (4, GOOD), (9, GOOD)), GOOD, GOOD])
    stats = run_enrichment(db, _batched(settings, 4), provider, batch_size=4)
    assert provider.requests == [(4, 2400), (1, None), (1, None)]
    assert (stats.succeeded, stats.batches, stats.batch_fallbacks) == (4, 1, 2)
    assert not stats.failed


@pytest.mark.parametrize(
    "answer",
    ["sure, here are the results", LLMError("truncated", "output hit max_tokens", retryable=True)],
)
def test_an_unusable_batch_answer_falls_back_to_single_requests(db, settings, answer) -> None:
    _articles(db, 3)
    provider = BatchProvider([answer, GOOD])
    stats = run_enrichment(db, _batched(settings, 3), provider, batch_size=3)
    assert provider.requests == [(3, 1800), (1, None), (1, None), (1, None)]
    assert (stats.succeeded, stats.batch_fallbacks) == (3, 3) and not stats.failed


def test_a_used_up_quota_on_a_batch_costs_no_article_an_attempt(db, settings) -> None:
    ids = _articles(db, 6)
    provider = BatchProvider([QUOTA])
    stats = run_enrichment(db, _batched(settings, 3), provider, batch_size=3)
    assert stats.rate_limited and provider.calls == 1 and not stats.circuit_open
    with db() as s:
        arts = [s.get(Article, i) for i in ids]
        assert {(a.enrichment_status, a.enrichment_attempts) for a in arts if a} == {("pending", 0)}


def test_a_failed_batch_is_one_failure_for_the_circuit_breaker(db, settings) -> None:
    _articles(db, 6)
    down = LLMError("server_error", "HTTP 503", retryable=True)
    provider = BatchProvider([down, GOOD])  # five in the failed request, then one alone
    cfg = _batched(settings, 5).model_copy(update={"enrich_circuit_breaker_threshold": 2})
    stats = run_enrichment(db, cfg, provider, batch_size=5)
    assert not stats.circuit_open and stats.failed == {"server_error": 5}
    assert stats.succeeded == 1 and provider.requests == [(5, 3000), (1, None)]


def test_the_keyword_rules_are_never_batched(db, settings) -> None:
    _articles(db, 3)
    stats = run_enrichment(db, _batched(settings, 3), FakeProvider(), batch_size=3)
    assert stats.succeeded == 3 and stats.batches == 0


# --- the rules' analysis as a provisional one (ENRICH_RULES_UPGRADE_HOURS) --------------------
def _providers(db: sessionmaker[Session]) -> dict[int, str]:
    with db() as s:
        rows = s.execute(
            select(Enrichment.article_id, Enrichment.provider).where(Enrichment.is_current)
        ).all()
    return {r.article_id: r.provider for r in rows}


def test_rules_step_in_at_once_and_a_model_upgrades_them_later(db, settings, monkeypatch) -> None:
    """Without the wait an article reaches its story in the run that fetched it; the model
    replaces the rules' analysis when its quota is back."""
    ids = _articles(db, 3)
    cfg = _with_fallback(settings, monkeypatch, None).model_copy(
        update={"enrich_rules_after_minutes": 60, "enrich_rules_upgrade_hours": 48}
    )
    first = enrich_stage(db, cfg, ScriptedProvider([QUOTA]))
    assert first["rules"]["succeeded"] == 3  # no 60-minute wait
    assert set(_providers(db).values()) == {"fake"}
    with db() as s:
        assert set(s.scalars(select(Article.enrichment_status))) == {"succeeded"}

    model = ScriptedProvider([GOOD], model="gemini-test", name="openai_compatible")
    second = enrich_stage(db, cfg, model)
    assert (second["queued"], second["queued_upgrades"], second["succeeded"]) == (3, 3, 3)
    assert "rules" not in second and set(_providers(db)) == set(ids)
    assert set(_providers(db).values()) == {"openai_compatible"}
    assert enrich_stage(db, cfg, model)["queued"] == 0  # upgraded once


def test_new_articles_go_before_upgrades_and_old_rule_analyses_stay(
    db, settings, monkeypatch
) -> None:
    old = _articles(db, 4)
    cfg = _with_fallback(settings, monkeypatch, None).model_copy(
        update={"enrich_rules_after_minutes": 60, "enrich_rules_upgrade_hours": 48}
    )
    enrich_stage(db, cfg, ScriptedProvider([QUOTA]))
    _age(db, old[:2], hours=72)  # outside the window: the rules' analysis is final
    with db() as s, s.begin():
        src_id = s.scalar(select(Article.source_id).limit(1))
        s.add(
            Article(
                source_id=src_id,
                url="https://src.example.com/new",
                canonical_url="https://src.example.com/new",
                url_hash=sha256_hex("new"),
                title="Kuvendi miraton buxhetin",
                title_normalized=normalize_key("Kuvendi miraton buxhetin"),
                title_hash=sha256_hex("Kuvendi miraton buxhetin"),
                language="sq",
                published_at=datetime(2026, 9, 20, 8, 0, tzinfo=UTC),  # older than the others
                published_date=date(2026, 9, 20),
                content_hash=sha256_hex("new"),
            )
        )
    with db() as s:
        queue = load_queue(s, cfg, "gemini-test", upgrade_rules=True)
        assert [q.upgrade for q in queue] == [False, True, True]
        assert {q.article_id for q in queue if q.upgrade} == set(old[2:])
        assert not [q for q in load_queue(s, cfg, "fake") if q.upgrade]  # only a model upgrades


def test_todays_rule_analyses_go_before_old_ones_put_back_for_a_model(
    db, settings, monkeypatch
) -> None:
    """Nov 2026: "reanalyse" put every article the rules had analysed back in the queue, and
    ranked before the day's provisional rule analyses they took a free model's whole quota for
    weeks-old news (queued_upgrades = 0 in every run). Both wait for a better analysis; the
    newer goes first. An article without any analysis still goes before both."""
    ids = _articles(db, 4)  # published oldest first
    cfg = _with_fallback(settings, monkeypatch, None).model_copy(
        update={"enrich_rules_after_minutes": 60, "enrich_rules_upgrade_hours": 48}
    )
    enrich_stage(db, cfg, ScriptedProvider([QUOTA]))  # the rules analyse all four
    with db() as s, s.begin():
        assert requeue(s, article_ids=ids[:2]) == 2  # the two oldest, put back by "reanalyse"
        s.execute(  # the newest has no analysis (e.g. it arrived after the rules ran)
            update(Enrichment).where(Enrichment.article_id == ids[3]).values(is_current=False)
        )
        s.execute(update(Article).where(Article.id == ids[3]).values(enrichment_status="pending"))
    with db() as s:
        queue = load_queue(s, cfg, "gemini-test", upgrade_rules=True)
    assert [q.article_id for q in queue] == [ids[3], ids[2], ids[1], ids[0]]
    assert [q.upgrade for q in queue] == [False, True, False, False]


def test_front_page_stories_get_the_model_first_their_headline_before_the_rest(
    db, settings, monkeypatch
) -> None:
    """Of the articles that wait for a better analysis, a free model's quota goes first to the
    stories of 2+ outlets on the front page, and within those to the article each story shows
    its headline and summary from; then to the others by date. An article without any
    analysis still goes before all of them."""
    now = datetime.now(UTC)
    local_today = datetime.now(ZoneInfo(settings.timezone)).date()
    ids: dict[str, int] = {}
    with db() as s, s.begin():
        alfa, beta = add_source(s, "alfa").id, add_source(s, "beta").id
        for name, src, hours_ago in (
            ("nothing_yet", alfa, 10),  # the oldest, but without any analysis
            ("lead", beta, 2),  # the representative of a two-outlet story
            ("member_old", alfa, 3),
            ("member_new", alfa, 1),
            ("hidden_rep", beta, 6),  # its story's representative, taken down
            ("earliest", alfa, 5),  # ... so that story shows this one
            ("member_b", beta, 4),
            ("single", alfa, 0.5),  # a story of one outlet: newer than all, but not shown
            ("single_2", alfa, 0.6),
            ("no_story", beta, 0.2),
            ("old_a", alfa, 120),  # a two-outlet story five days ago, put back by "reanalyse"
            ("old_b", beta, 121),
        ):
            at = now - timedelta(hours=hours_ago)
            title = f"Lajmi {name}"
            art = Article(
                source_id=src,
                url=f"https://src.example.com/{name}",
                canonical_url=f"https://src.example.com/{name}",
                url_hash=sha256_hex(name),
                title=title,
                title_normalized=normalize_key(title),
                title_hash=sha256_hex(title),
                language="sq",
                published_at=at,
                published_date=at.date(),
                content_hash=sha256_hex(name),
            )
            s.add(art)
            s.flush()
            ids[name] = art.id
    cfg = _with_fallback(settings, monkeypatch, None).model_copy(
        update={"enrich_rules_after_minutes": 60, "enrich_rules_upgrade_hours": 48}
    )
    enrich_stage(db, cfg, ScriptedProvider([QUOTA]))  # the rules analyse every article
    _age(db, [ids["old_a"], ids["old_b"]], hours=121)

    def story(members: list[str], rep: str | None, day: date) -> None:
        st = Story(
            first_published_at=now,
            last_published_at=now,
            published_date=day,
            representative_article_id=ids[rep] if rep else None,
        )
        s.add(st)
        s.flush()
        s.execute(
            update(Article).where(Article.id.in_([ids[m] for m in members])).values(story_id=st.id)
        )

    with db() as s, s.begin():
        story(["lead", "member_old", "member_new"], "lead", local_today)
        story(["hidden_rep", "earliest", "member_b"], "hidden_rep", local_today)
        story(["single", "single_2"], "single", local_today)
        story(["old_a", "old_b"], "old_a", local_today - timedelta(days=5))
        s.execute(update(Article).where(Article.id == ids["hidden_rep"]).values(is_hidden=True))
        assert requeue(s, article_ids=[ids["old_a"], ids["old_b"]]) == 2
        s.execute(  # an article whose analysis is gone
            update(Enrichment)
            .where(Enrichment.article_id == ids["nothing_yet"])
            .values(is_current=False)
        )
        s.execute(
            update(Article)
            .where(Article.id == ids["nothing_yet"])
            .values(enrichment_status="pending")
        )

    name = {v: k for k, v in ids.items()}
    with db() as s:
        queue = load_queue(s, cfg, "gemini-test", upgrade_rules=True)
    assert [name[q.article_id] for q in queue] == [
        "nothing_yet",
        "lead",  # the shown headlines, newest first
        "earliest",
        "member_new",  # the rest of those stories, newest first
        "member_old",
        "member_b",
        "no_story",  # then by date
        "single",
        "single_2",
        "old_a",
        "old_b",
    ]
    assert [name[q.article_id] for q in queue if q.front_page] == [
        "lead",
        "earliest",
        "member_new",
        "member_old",
        "member_b",
    ]

    # A run that can analyse three articles spends them on the first three.
    model = ScriptedProvider([GOOD], model="gemini-test", name="openai_compatible")
    small = cfg.model_copy(update={"enrich_max_per_run": 3})
    result = enrich_stage(db, small, model)
    assert (result["queued"], result["queued_front_page"], result["succeeded"]) == (3, 2, 3)
    upgraded = {name[a] for a, p in _providers(db).items() if p == "openai_compatible"}
    assert upgraded == {"nothing_yet", "lead", "earliest"}


def test_a_failed_upgrade_keeps_the_rules_analysis(db, settings, monkeypatch) -> None:
    ids = _articles(db, 1)
    cfg = _with_fallback(settings, monkeypatch, None).model_copy(
        update={"enrich_rules_after_minutes": 60, "enrich_rules_upgrade_hours": 48}
    )
    enrich_stage(db, cfg, ScriptedProvider([QUOTA]))
    model = ScriptedProvider(["{not json"], model="gemini-test", name="openai_compatible")
    for expected_attempts in (2, 3):
        result = enrich_stage(db, cfg, model)
        assert result["failed"] == {"invalid": 1} and "rules" not in result
        with db() as s:
            art = s.get(Article, ids[0])
            assert art is not None and art.enrichment_status == "succeeded"
            assert art.enrichment_attempts == expected_attempts and art.sentiment_label
    assert _providers(db) == {ids[0]: "fake"}
    assert enrich_stage(db, cfg, model)["queued"] == 0  # out of tries: the rules' stays
    with db() as s:
        from gjurme.quality.checks import check_enrichment_consistency

        assert check_enrichment_consistency(s).status == "pass"


# --- a free tier's daily quota, spread over the day (enrichment/quota.py) ---------------------
QUOTA_DAY = LLMError("rate_limited", "HTTP 429: quota", retryable=True, limit_scope="day")
QUOTA_MINUTE = LLMError("rate_limited", "HTTP 429: TPM", retryable=True, limit_scope="minute")


def _gemini(*outcomes: Any) -> ScriptedProvider:
    return ScriptedProvider(list(outcomes), model="gemini-test", name="openai_compatible")


def _paced(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, *, runs_left: int, **update: Any
) -> Settings:
    """``runs_left`` runs until the reset, whatever the time of day the tests run at."""
    monkeypatch.setattr("gjurme.enrichment.quota.runs_left", lambda *_a: runs_left)
    return settings.model_copy(update={"enrich_concurrency": 1, **update})


def _quota(db: sessionmaker[Session], model: str = "gemini-test") -> LLMQuota:
    with db() as s:
        row = s.get(LLMQuota, model)
        assert row is not None
        return row


def _models(db: sessionmaker[Session]) -> dict[int, str]:
    with db() as s:
        rows = s.execute(
            select(Enrichment.article_id, Enrichment.model).where(Enrichment.is_current)
        ).all()
    return {r.article_id: r.model for r in rows}


def test_each_run_sends_its_share_of_the_daily_quota_newest_first(
    db, settings, monkeypatch
) -> None:
    ids = _articles(db, 12)  # the higher the id, the newer
    cfg = _paced(settings, monkeypatch, runs_left=4, llm_requests_per_day=20)
    first = run_enrichment(db, cfg, _gemini(GOOD))
    assert (first.request_cap, first.requests, first.succeeded) == (5, 5, 5)  # ⌈20 / 4⌉
    assert first.quota_capped and not first.rate_limited
    assert first.as_dict()["quota"]["limit_source"] == "configured"
    assert set(_models(db)) == set(ids[-5:])
    with db() as s:  # the rest waits, without losing an attempt
        rest = s.scalars(select(Article.enrichment_attempts).where(Article.id.in_(ids[:-5])))
        assert set(rest) == {0}
    second = run_enrichment(db, cfg, _gemini(GOOD))
    assert second.quota is not None and second.quota.used == 5
    assert (second.request_cap, second.succeeded) == (4, 4)  # ⌈15 / 4⌉
    assert _quota(db).requests == 9


def test_the_fallback_model_and_the_rules_take_what_the_share_leaves(
    db, settings, monkeypatch
) -> None:
    ids = _articles(db, 10)
    backup = ScriptedProvider([GOOD], model="groq-test", name="openai_compatible")
    cfg = _paced(
        _with_fallback(settings, monkeypatch, backup),
        monkeypatch,
        runs_left=4,
        llm_requests_per_day=12,
        llm_fallback_requests_per_day=8,
        enrich_rules_after_minutes=60,
        enrich_rules_upgrade_hours=48,
    )
    result = enrich_stage(db, cfg, _gemini(GOOD))
    assert result["quota_capped"] and result["succeeded"] == 3
    assert result["fallback"]["request_cap"] == 2 and result["fallback"]["succeeded"] == 2
    assert result["rules"]["succeeded"] == 5
    models = _models(db)
    assert [models[i] for i in reversed(ids)] == ["gemini-test"] * 3 + ["groq-test"] * 2 + [
        "fake"
    ] * 5
    assert (_quota(db).requests, _quota(db, "groq-test").requests) == (3, 2)


def test_a_429_for_the_day_makes_the_next_runs_ask_once_first(db, settings) -> None:
    _articles(db, 6)
    cfg = settings.model_copy(update={"enrich_concurrency": 4})
    first = run_enrichment(db, cfg, _gemini(QUOTA_DAY))
    assert first.rate_limited and first.rate_limit_scope == "day" and first.requests == 0
    assert _quota(db).limited_at is not None

    still_out = _gemini(QUOTA_DAY)
    second = run_enrichment(db, cfg, still_out)
    assert second.quota is not None and second.quota.limited
    assert still_out.calls == 1 and second.rate_limited  # one request, not four
    with db() as s:  # a 429 costs no article an attempt
        assert set(s.scalars(select(Article.enrichment_attempts))) == {0}

    back = _gemini(GOOD)
    third = run_enrichment(db, cfg, back)
    assert (third.succeeded, third.requests) == (6, 6)  # answered: the rest follows at once
    row = _quota(db)
    assert (row.limited_at, row.limited_requests, row.requests) == (None, None, 6)


def test_a_429_per_minute_is_pacing_not_the_days_quota(db, settings) -> None:
    _articles(db, 3)
    first = run_enrichment(db, settings, _gemini(QUOTA_MINUTE))
    assert first.rate_limited and first.rate_limit_scope == "minute"
    assert _quota(db).limited_at is None
    second = run_enrichment(db, settings, _gemini(GOOD))
    assert second.quota is not None and not second.quota.limited and second.succeeded == 3


def test_requests_are_counted_as_the_provider_answered_them(db, settings) -> None:
    """A request for several articles is one; an article asked for again alone is one more."""
    _articles(db, 3)
    provider = BatchProvider(["{not json", GOOD])
    stats = run_enrichment(db, _batched(settings, 3), provider, batch_size=3)
    assert (stats.succeeded, stats.batch_fallbacks, stats.requests) == (3, 3, 4)
    assert len(provider.requests) == _quota(db).requests == 4


def test_articles_asked_for_by_id_are_counted_but_not_held_back(db, settings, monkeypatch) -> None:
    ids = _articles(db, 3)
    cfg = _paced(settings, monkeypatch, runs_left=4, llm_requests_per_day=4)  # a share of 1
    stats = run_enrichment(db, cfg, _gemini(GOOD), article_ids=ids)
    assert stats.request_cap is None and stats.succeeded == 3 and _quota(db).requests == 3


def test_identical_articles_reuse_a_result_after_the_share_is_used(
    db, settings, monkeypatch
) -> None:
    ids = _articles(db, 3)
    with db() as s, s.begin():  # the oldest is a copy of the newest (syndicated)
        newest = s.get(Article, ids[2])
        assert newest is not None
        s.execute(update(Article).where(Article.id == ids[0]).values(title=newest.title))
    cfg = _paced(settings, monkeypatch, runs_left=4, llm_requests_per_day=4)
    stats = run_enrichment(db, cfg, _gemini(GOOD))
    assert (stats.requests, stats.succeeded, stats.cached) == (1, 1, 1)
    assert stats.quota_capped and set(_models(db)) == {ids[0], ids[2]}


def test_the_daily_limit_is_learned_from_the_providers_answers(db) -> None:
    model, cfg = "gemini-test", QuotaConfig(requests_per_day=250, timezone="UTC")
    day1 = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    with db() as s, s.begin():
        plan = begin_run(s, model, cfg, day1)
        assert (plan.daily_limit, plan.limit_source, plan.runs_left, plan.cap) == (
            250,
            "configured",
            24,
            11,  # ⌈250 / 24⌉
        )
        note(s, model, day1, requests=180)
        note(s, model, day1, limited=True)  # the quota ran out after 180 requests
        note(s, model, day1, requests=2)  # answers still in flight: counted, the mark stays
        later = begin_run(s, model, cfg, day1 + timedelta(hours=1))
        assert later.limited and later.used == 182

    day2 = datetime(2026, 11, 15, 0, 30, tzinfo=UTC)
    with db() as s, s.begin():
        plan = begin_run(s, model, cfg, day2)
        assert (plan.used, plan.limited) == (0, False)
        assert (plan.daily_limit, plan.limit_source, plan.cap) == (180, "learned", 4)  # ⌈180/47⌉
        note(s, model, day2, requests=200)  # more than that, and no 429

    day3 = day2 + timedelta(days=1)
    with db() as s, s.begin():
        assert begin_run(s, model, cfg, day3).daily_limit == 200
        # a 429 that an answer cleared later the same day teaches nothing
        note(s, model, day3, requests=50)
        note(s, model, day3, limited=True)
        note(s, model, day3, requests=1, cleared=True)

    day4 = day3 + timedelta(days=1)
    with db() as s, s.begin():
        assert begin_run(s, model, cfg, day4).daily_limit == 200
        # a new LLM_REQUESTS_PER_DAY replaces what was learned
        plan = begin_run(s, model, QuotaConfig(requests_per_day=300, timezone="UTC"), day4)
        assert (plan.daily_limit, plan.limit_source) == (300, "configured")


def test_without_a_known_limit_nothing_is_held_back_until_a_429_teaches_one(db) -> None:
    model, cfg = "gemini-test", QuotaConfig(timezone="UTC")
    day1 = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    with db() as s, s.begin():
        assert begin_run(s, model, cfg, day1).cap is None
        note(s, model, day1, requests=270)
        note(s, model, day1, limited=True)
    with db() as s, s.begin():
        plan = begin_run(s, model, cfg, day1 + timedelta(days=1))
        assert (plan.daily_limit, plan.limit_source, plan.cap) == (270, "learned", 12)


def test_a_case_form_joins_the_entity_already_stored(db, settings) -> None:
    """ "Kosovës" in one answer and "Kosova" in the next are one place, not two entities."""
    _articles(db, 2)
    first = {**GOOD, "entities": [{"name": "Kosovës", "type": "location"}]}
    second = {**GOOD, "entities": [{"name": "Kosova", "type": "location"}]}
    serial = settings.model_copy(update={"enrich_concurrency": 1, "llm_batch_size": 1})
    stats = run_enrichment(db, serial, ScriptedProvider([first, second]))
    assert stats.succeeded == 2
    with db() as s:
        places = s.execute(select(Entity.id, Entity.name).where(Entity.type == "location")).all()
        assert len(places) == 1
        assert s.scalar(select(func.count()).select_from(ArticleEntity)) == 2


def test_an_outlet_naming_itself_is_dropped_and_flagged(db, settings) -> None:
    with db() as s, s.begin():
        src = Source(
            slug="reporteri",
            name="Reporteri.net",
            homepage_url="https://reporteri.example.com/",
            feed_url="https://reporteri.example.com/feed/",
            language="sq",
            country="XK",
        )
        s.add(src)
        s.flush()
        title = "Policia arreston dy persona në Prizren"
        s.add(
            Article(
                source_id=src.id,
                url="https://reporteri.example.com/1",
                canonical_url="https://reporteri.example.com/1",
                url_hash=sha256_hex("r1"),
                title=title,
                title_normalized=normalize_key(title),
                title_hash=sha256_hex(title),
                excerpt="Policia njoftoi arrestimin. Gazeta Online Reporteri",
                language="sq",
                published_at=datetime(2026, 9, 24, 10, 0, tzinfo=UTC),
                published_date=date(2026, 9, 24),
                content_hash=sha256_hex(title, "r1"),
            )
        )
    out = {
        **GOOD,
        "entities": [
            {"name": "Gazeta Online Reporteri", "type": "person"},
            {"name": "Prizren", "type": "location"},
        ],
    }
    assert run_enrichment(db, settings, ScriptedProvider([out])).succeeded == 1
    with db() as s:
        assert set(s.scalars(select(Entity.name))) == {"Prizren"}
        enr = s.scalar(select(Enrichment))
        assert enr is not None
        assert enr.quality_flags == {"entities_self_reference": ["Gazeta Online Reporteri"]}


def test_no_transaction_stays_open_while_the_model_answers(db, settings) -> None:
    """Neon suspends a compute after 5 minutes without an active query, and counts a connection
    "idle in transaction" as active (docs/DEPLOYMENT.md, "What keeps Neon awake"). While a
    model answers (up to ENRICH_MAX_SECONDS), every connection of the run, the pipeline lock's
    included, must be plain idle: the run must not keep the database awake by waiting."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    from gjurme.pipeline.runner import run_pipeline
    from tests.conftest import TEST_DATABASE_URL

    _articles(db, 3)
    observer = create_engine(TEST_DATABASE_URL, poolclass=NullPool)
    seen: list[list[str]] = []

    class Watched(ScriptedProvider):
        def complete(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
            with observer.connect() as conn:
                seen.append(
                    list(
                        conn.execute(
                            text("""
                            SELECT state FROM pg_stat_activity
                            WHERE datname = current_database() AND pid <> pg_backend_pid()
                              AND backend_type = 'client backend'""")
                        ).scalars()
                    )
                )
            return super().complete(system, user, schema)

    cfg = settings.model_copy(update={"enrich_concurrency": 1, "llm_batch_size": 1})
    try:
        result = run_pipeline(cfg, db, trigger="test", stages=["enrich"], provider=Watched([GOOD]))
    finally:
        observer.dispose()
    assert result.status == "succeeded" and len(seen) == 3
    for states in seen:
        assert "idle" in states  # the pipeline lock's connection, at least
        assert set(states) == {"idle"}, states
