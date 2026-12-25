"""Application configuration.

All configuration comes from environment variables (12-factor). ``Settings.validate_for_env``
enforces production invariants so that a mis-configured deployment fails at startup instead of
running insecurely.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class ConfigError(RuntimeError):
    """Raised when configuration is unsafe for the current environment."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- general ---------------------------------------------------------------------------
    gjurme_env: Environment = Environment.DEVELOPMENT
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"
    public_base_url: str = "http://localhost:5173"
    contact_url: str = "https://github.com/FlorentLatifi/Gjurm-"
    timezone: str = "Europe/Tirane"

    # --- database --------------------------------------------------------------------------
    # DATABASE_URL_UNPOOLED wins when both are set: the Neon integration on Vercel sets both,
    # and its pooled one (PgBouncer, transaction mode) loses the session settings below and the
    # pipeline's advisory lock. postgres:// and postgresql:// URLs (as hosting dashboards give
    # them) are read as postgresql+psycopg://.
    database_url: str = Field(
        default="postgresql+psycopg://gjurme:gjurme@localhost:5432/gjurme",
        validation_alias=AliasChoices("database_url_unpooled", "database_url"),
    )
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_statement_timeout_ms: int = Field(default=15_000, ge=100)
    # Wait this long for a free pooled connection, then fail: requests queued behind a slow
    # burst should not all hang for SQLAlchemy's default 30 s.
    db_pool_timeout_seconds: float = Field(default=3.0, gt=0)
    # Storage the database may use, in MB (0 = no limit). Free hosted Postgres caps it (Neon's
    # free plan: 1 GB); the database_size quality check warns at 80 % and fails at 95 %.
    db_size_limit_mb: int = Field(default=0, ge=0)

    # --- ingestion -------------------------------------------------------------------------
    http_timeout_seconds: float = Field(default=15.0, gt=0)
    http_max_bytes: int = Field(default=5_000_000, gt=0)
    http_user_agent: str = (
        "GjurmeBot/1.0 (+https://github.com/FlorentLatifi/Gjurm-; news-intelligence; RSS only)"
    )
    fetch_concurrency: int = Field(default=4, ge=1, le=16)
    respect_robots_txt: bool = True
    source_failure_disable_threshold: int = Field(default=20, ge=1)
    # A source that fails this many fetches in a row makes the run "partial" (and the public
    # status "degraded"); one or two failures in a row are an outlet's blip, not a problem.
    source_failure_partial_threshold: int = Field(default=3, ge=1)
    # A source whose feed overflowed in the last 24 hours although its next pages were read, or
    # that has none (Zëri lists 10 items without a page 2), is read a second time at the end of
    # each run, once INGEST_SECOND_READ_AFTER_MINUTES have passed since the run fetched it.
    ingest_second_read: bool = True
    ingest_second_read_after_minutes: float = Field(default=3.0, ge=0)
    max_item_age_days: int = Field(default=14, ge=1)
    excerpt_max_chars: int = Field(default=1200, ge=100)

    # --- enrichment / LLM ------------------------------------------------------------------
    llm_provider: Literal["anthropic", "openai_compatible", "fake"] = "anthropic"
    llm_model: str = "claude-sonnet-5"
    anthropic_api_key: SecretStr | None = None
    # Explicit so an ambient ANTHROPIC_BASE_URL can never silently redirect production traffic.
    anthropic_base_url: str = "https://api.anthropic.com"
    # openai_compatible: a local model (Ollama: http://ollama:11434/v1) or a hosted free tier.
    llm_base_url: str | None = None
    llm_api_key: SecretStr | None = None  # not needed for a local model
    llm_response_format: Literal["json_schema", "json_object", "prompt"] = "json_schema"
    llm_requests_per_minute: int = Field(default=0, ge=0)  # 0 = no pacing; free tiers need it
    # For reasoning models (gpt-oss, qwen3): "low" leaves room for the JSON. None = not sent.
    llm_reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    # A second OpenAI-compatible model (e.g. another free tier) for when the first one's quota is
    # used up or it keeps failing: it takes the rest of the run's queue and time.
    llm_fallback_base_url: str | None = None
    llm_fallback_api_key: SecretStr | None = None
    llm_fallback_model: str | None = None
    llm_fallback_response_format: Literal["json_schema", "json_object", "prompt"] = "json_schema"
    llm_fallback_requests_per_minute: int = Field(default=0, ge=0)
    llm_fallback_reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    # Articles sent in one request (1 = one request per article). The instructions and the
    # schema are about thirty times the size of one headline with its excerpt, and free tiers
    # count requests per day: five articles a request is five times the articles a day. A batch
    # whose answer cannot be used is repeated article by article.
    llm_batch_size: int = Field(default=1, ge=1, le=20)
    llm_fallback_batch_size: int = Field(default=1, ge=1, le=20)
    # A free tier's daily quota, spread over the day (enrichment/quota.py): each run may send
    # what is left of it divided by the runs left until the quota resets (midnight in
    # LLM_QUOTA_TIMEZONE; SCHEDULER_INTERVAL_MINUTES apart), so the evening's and the night's
    # news get a model too. The figure is only a starting point: a 429 for the day teaches the
    # real one, and a day that used more without a 429 raises it. 0 = unknown: no pacing until
    # the first such 429. LLM_MAX_REQUESTS_PER_RUN caps every run besides (0 = no cap).
    llm_requests_per_day: int = Field(default=0, ge=0)
    llm_max_requests_per_run: int = Field(default=0, ge=0)
    llm_quota_timezone: str = "America/Los_Angeles"  # Gemini's free tier resets at midnight PT
    llm_fallback_requests_per_day: int = Field(default=0, ge=0)
    llm_fallback_max_requests_per_run: int = Field(default=0, ge=0)
    llm_fallback_quota_timezone: str = "UTC"
    # USD per million tokens for models not in enrichment/pricing.py. 0 for local/free models,
    # which means the daily budget never stops them; ENRICH_MAX_PER_RUN still bounds each run.
    llm_price_input_per_mtok: float = Field(default=0.0, ge=0)
    llm_price_output_per_mtok: float = Field(default=0.0, ge=0)
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_sdk_max_retries: int = Field(default=2, ge=0, le=5)
    llm_max_output_tokens: int = Field(default=1500, ge=256)
    llm_daily_budget_usd: float = Field(default=2.0, ge=0)
    enrich_max_per_run: int = Field(default=150, ge=0)
    enrich_concurrency: int = Field(default=4, ge=1, le=16)
    enrich_max_attempts: int = Field(default=3, ge=1, le=10)
    enrich_circuit_breaker_threshold: int = Field(default=5, ge=1)
    # No new calls after this many seconds of one ENRICH stage (0 = no limit): a slow local model
    # must not hold up the next feed fetches, and feeds that list only their latest 10 items
    # would overflow meanwhile. The rest of the queue waits for the next run.
    enrich_max_seconds: int = Field(default=600, ge=0)
    # An article no model could analyse within this many minutes gets the keyword-rule analysis
    # (disclosed as such), so it still has a topic, tone and names (0 = never). Articles that
    # already have an analysis and only wait for a better one keep it instead.
    enrich_rules_after_minutes: int = Field(default=0, ge=0)
    # With this above 0 the keyword-rule analysis is provisional: the rules then analyse what no
    # model did at the end of the same run (no ENRICH_RULES_AFTER_MINUTES wait, so the article
    # reaches its story at once), and for this many hours after ingestion the article stays
    # queued for a model, after the articles that have no analysis yet (0 = the rules' analysis
    # is final, until `enrich-requeue --provider fake`).
    enrich_rules_upgrade_hours: int = Field(default=0, ge=0)
    enrichment_enabled: bool = True
    # SUMMARIZE stage (stories/summaries.py, ADR-035): one summary per story of at least
    # STORY_SUMMARY_MIN_OUTLETS outlets that started in the last STORY_SUMMARY_DAYS local days,
    # written from all its outlets' headlines and opening lines; written again once
    # STORY_SUMMARY_REGROW_OUTLETS more outlets have joined. It runs before ENRICH, so a free
    # model's quota goes to the stories readers open first, at most this many a run.
    story_summaries: bool = True
    story_summary_max_per_run: int = Field(default=20, ge=0)
    story_summary_days: int = Field(default=3, ge=1, le=14)
    story_summary_min_outlets: int = Field(default=2, ge=2)
    story_summary_regrow_outlets: int = Field(default=3, ge=1)
    story_summary_max_seconds: int = Field(default=180, ge=10)
    # CLUSTER stops starting batches after this many seconds (0 = no limit); the rest waits for
    # the next run. Keeps a backlog (an outlet's back issues) inside the pipeline's time limit.
    cluster_max_seconds: int = Field(default=420, ge=0)
    # Where CLUSTER keeps the articles it read, so the next run downloads only what changed
    # (stories/row_cache.py). For a database whose transfer is metered; unset = no file.
    cluster_cache_path: Path | None = None
    # A paid model (Claude) writes summaries only when allowed: their cost is not in the
    # enrichment ledger that LLM_DAILY_BUDGET_USD reads (≈ $0.0003 a story with Haiku 5.5).
    story_summary_with_paid_model: bool = False
    allow_fake_llm_in_production: bool = False

    # --- stories (clustering of articles that report the same event) -----------------------
    # Measured on hand-labelled live news (`gjurme stories-eval`, docs/TESTING.md; ADR-020):
    # lower thresholds merge more paraphrases but also more different events.
    # Cosine similarity of an article to a story's TF-IDF centroid needed to join it.
    story_similarity_threshold: float = Field(default=0.45, gt=0, lt=1)
    # Cosine similarity to a single member that also lets an article join a story (a large
    # story's centroid is diluted by its other reports).
    story_member_similarity_threshold: float = Field(default=0.4, gt=0, lt=1)
    # Cosine of an article to a second story that merges the two stories. Higher than the
    # member threshold: merging two whole stories on one report needs stronger evidence.
    story_merge_similarity_threshold: float = Field(default=0.5, gt=0, lt=1)
    # IDF weights are raised to this power: below 1 narrows the gap between rare and common words.
    story_idf_power: float = Field(default=0.5, gt=0, le=2)
    # How long an article waits for its analysis before it is clustered without one. The guards
    # that keep look-alike events apart read the analysis' place and person names.
    story_enrichment_wait_minutes: int = Field(default=360, ge=0)

    # --- scheduler -------------------------------------------------------------------------
    scheduler_interval_minutes: int = Field(default=15, ge=1)
    # Retention (pipeline/retention.py, docs/DATA_MODEL.md#retention). The product (articles,
    # stories, entities, the current analysis) is kept forever; these only bound what no page
    # shows. Free hosting shortens them (free-hosting.yml) to stay inside 1 GB.
    retention_raw_payload_days: int = Field(default=30, ge=1)
    retention_excerpt_days: int = Field(default=90, ge=1)
    # processed feed entries the feed has not listed for this long (the payload goes earlier)
    retention_feed_item_days: int = Field(default=90, ge=7)
    retention_fetch_days: int = Field(default=90, ge=2)
    # enrichment attempts that are not an article's current analysis (and cost nothing)
    retention_superseded_enrichment_days: int = Field(default=90, ge=2)
    retention_raw_response_days: int = Field(default=90, ge=1)
    # pipeline runs with their quality results, and alert events
    retention_run_days: int = Field(default=180, ge=8)

    # --- API -------------------------------------------------------------------------------
    admin_api_token: SecretStr | None = None
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )
    # Per client IP. One dashboard view fans out ~8 API calls and many readers can share one IP
    # (offices, mobile carriers' NAT), so limits are sized for bursts of real browsing while still
    # stopping bulk scraping. Measured in docs/TESTING.md (e2e suite tripped the old 120/30).
    rate_limit_per_minute: int = Field(default=300, ge=1)
    rate_limit_search_per_minute: int = Field(default=90, ge=1)
    api_cache_ttl_seconds: int = Field(default=120, ge=0)
    # Behind a CDN that caches by CDN-Cache-Control (Vercel, Cloudflare): public answers are
    # kept at the edge until just after the next pipeline run, at most this long (0 = do not
    # send the header; api/edge_cache.py). Each answer served from the CDN is one function call
    # and one database wake-up less on free serverless hosting.
    cdn_cache_seconds: int = Field(default=0, ge=0)
    # ...and served from the CDN this long when the API fails (0 = never).
    cdn_stale_if_error_seconds: int = Field(default=7 * 86400, ge=0)
    # Responses computed at once (cache misses) per API process; the rest wait briefly, then
    # get 503. Keep it below the DB pool (DB_POOL_SIZE + DB_MAX_OVERFLOW) so cheap requests
    # always find a connection.
    api_max_concurrent_computations: int = Field(default=6, ge=1)
    # A database plan with monthly caps (api/budget.py, ADR-043; 0 = your own database, no cap).
    # Megabytes a day that all readers together may take, and the minutes a day the plan lets the
    # database be awake: readers get what the pipeline's runs leave of them.
    reader_transfer_mb_per_day: float = Field(default=0, ge=0)
    plan_awake_minutes_per_day: float = Field(default=0, ge=0, le=1440)
    trust_proxy_headers: bool = False
    expose_docs: bool = True

    # --- free database plan (gjurme neon-usage, ADR-038) --------------------------------------
    neon_api_key: SecretStr | None = None
    neon_project_id: str | None = None
    # Neon Free, December 2026: 100 CU-hours and 5 GB of public transfer a month per project.
    neon_limit_cu_hours: float = Field(default=100, gt=0)
    neon_limit_transfer_gb: float = Field(default=5, gt=0)
    neon_warn_percent: int = Field(default=70, ge=1, le=100)

    # --- alerting --------------------------------------------------------------------------
    alert_webhook_url: SecretStr | None = None
    alert_webhook_format: Literal["slack", "discord", "ntfy", "generic"] = "generic"
    alert_dedup_hours: int = Field(default=6, ge=0)
    alert_stale_pipeline_minutes: int = Field(default=120, ge=5)
    # Dead-man check (e.g. healthchecks.io): GET after every run, "/fail" appended when it
    # failed. The external service alerts when the pings stop, e.g. the whole server is down.
    healthcheck_ping_url: str | None = None

    @field_validator("database_url")
    @classmethod
    def _psycopg_driver(cls, value: str) -> str:
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value.removeprefix(prefix)
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("llm_quota_timezone", "llm_fallback_quota_timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        value = value.strip() or "UTC"
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {value!r} (e.g. America/Los_Angeles)") from exc
        return value

    @property
    def is_production(self) -> bool:
        return self.gjurme_env == Environment.PRODUCTION

    @property
    def is_deployed(self) -> bool:
        return self.gjurme_env in (Environment.STAGING, Environment.PRODUCTION)

    def validate_for_env(self) -> None:
        """Fail fast on configuration that is unsafe for a deployed environment."""
        if not self.is_deployed:
            return
        problems: list[str] = []
        token = self.admin_api_token.get_secret_value() if self.admin_api_token else ""
        if len(token) < 32:
            problems.append("ADMIN_API_TOKEN must be set and at least 32 characters")
        if "*" in self.cors_origins:
            problems.append("CORS_ORIGINS must not contain '*' in a deployed environment")
        if self.llm_provider == "fake" and not self.allow_fake_llm_in_production:
            problems.append("LLM_PROVIDER=fake is not allowed in a deployed environment")
        if self.llm_provider == "openai_compatible" and not self.llm_base_url:
            problems.append("LLM_BASE_URL must be set for LLM_PROVIDER=openai_compatible")
        if "gjurme:gjurme@" in self.database_url:
            problems.append("DATABASE_URL uses the default development password")
        if problems:
            raise ConfigError("Unsafe configuration: " + "; ".join(problems))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
