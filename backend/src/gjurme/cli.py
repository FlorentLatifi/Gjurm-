"""``gjurme`` command-line interface — every pipeline stage and operational task.

Examples::

    gjurme db upgrade                 # migrate + sync reference data + sync sources
    gjurme run                        # full pipeline once
    gjurme ingest --source telegrafi  # one stage, one source
    gjurme enrich --limit 20
    gjurme cluster                    # group articles into stories
    gjurme sources validate --markdown report.md
    gjurme scheduler                  # long-running (production)
    gjurme api                        # HTTP API (production: via uvicorn in Docker)
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
from alembic.config import Config
from sqlalchemy.orm import Session, sessionmaker

from gjurme.config import Settings, get_settings
from gjurme.logging_setup import configure_logging

app = typer.Typer(no_args_is_help=True, add_completion=False, help="GJURMË news intelligence.")
db_app = typer.Typer(no_args_is_help=True, help="Database migrations and reference data.")
sources_app = typer.Typer(no_args_is_help=True, help="Source registry management.")
demo_app = typer.Typer(no_args_is_help=True, help="Synthetic demo data (never in production).")
app.add_typer(db_app, name="db")
app.add_typer(sources_app, name="sources")
app.add_typer(demo_app, name="demo")

log = logging.getLogger("gjurme.cli")


def _settings(validate: bool = True) -> Settings:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    if validate:
        settings.validate_for_env()
    return settings


def alembic_config(database_url: str) -> Config:
    """Alembic config built in code: migrations ship inside the package (``gjurme:migrations``),
    so this works identically from a source checkout and from an installed wheel/image."""
    cfg = Config()
    cfg.set_main_option("script_location", "gjurme:migrations")
    cfg.attributes["database_url"] = database_url
    return cfg


def _echo_json(data: object) -> None:
    typer.echo(json.dumps(data, indent=2, default=str, ensure_ascii=False))


# =============================================================================================
# db
# =============================================================================================
@db_app.command("upgrade")
def db_upgrade(
    skip_sources: Annotated[bool, typer.Option(help="Do not sync sources.yaml")] = False,
) -> None:
    """Apply migrations, then sync topics and sources (idempotent)."""
    settings = _settings()
    from alembic import command

    from gjurme.db.reference import sync_topics
    from gjurme.db.session import session_scope
    from gjurme.sources.registry import load_registry, sync_sources

    config = alembic_config(settings.database_url)
    current = _db_revision(settings.database_url)
    if current is None or _known_revision(config, current):
        command.upgrade(config, "head")
        migrated = "head"
    else:
        # A rollback: the database was migrated by a newer release. Migrations are expand-only
        # (docs/DATA_MODEL.md#migrations), so this release runs on that schema as it is; failing
        # here would stop deploy.sh from rolling back at all.
        migrated = f"skipped: database is at {current}, newer than this release"
        typer.echo(f"warning: {migrated}", err=True)
    with session_scope() as s:
        topics = sync_topics(s)
        result = sync_sources(s, load_registry()) if not skip_sources else {}
    _echo_json({"migrated": migrated, "topics": topics, "sources": result})


def _db_revision(database_url: str) -> str | None:
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import create_engine

    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(
                conn, opts={"version_table_schema": "ops"}
            ).get_current_revision()
    finally:
        engine.dispose()


def _known_revision(config: Config, revision: str) -> bool:
    from alembic.script import ScriptDirectory

    try:
        return ScriptDirectory.from_config(config).get_revision(revision) is not None
    except Exception:  # alembic raises for a revision its scripts do not contain
        return False


@db_app.command("check")
def db_check() -> None:
    """Exit non-zero if the database is unreachable or migrations are pending."""
    settings = _settings(validate=False)
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine

    head = ScriptDirectory.from_config(alembic_config(settings.database_url)).get_current_head()
    engine = create_engine(settings.database_url)
    with engine.connect() as conn:
        current = MigrationContext.configure(
            conn, opts={"version_table_schema": "ops"}
        ).get_current_revision()
    _echo_json({"current": current, "head": head})
    if current != head:
        raise typer.Exit(1)


# =============================================================================================
# sources
# =============================================================================================
@sources_app.command("list")
def sources_list() -> None:
    _settings(validate=False)
    from sqlalchemy import select

    from gjurme.db.models import Source
    from gjurme.db.session import session_scope

    with session_scope() as s:
        rows = [
            {
                "slug": x.slug,
                "active": x.is_active,
                "verification": x.verification_status,
                "failures": x.consecutive_failures,
                "last_success": x.last_success_at,
                "disabled_reason": x.disabled_reason,
                "feed_url": x.feed_url,
            }
            for x in s.scalars(select(Source).order_by(Source.slug))
        ]
    _echo_json(rows)


@sources_app.command("sync")
def sources_sync() -> None:
    """Upsert sources.yaml into the database."""
    _settings()
    from gjurme.db.session import session_scope
    from gjurme.sources.registry import load_registry, sync_sources

    with session_scope() as s:
        _echo_json(sync_sources(s, load_registry()))


def _set_active(slug: str, active: bool, reason: str | None) -> None:
    from sqlalchemy import select

    from gjurme.db.models import Source
    from gjurme.db.session import session_scope

    with session_scope() as s:
        src = s.scalar(select(Source).where(Source.slug == slug))
        if src is None:
            typer.echo(f"unknown source: {slug}", err=True)
            raise typer.Exit(2)
        src.is_active = active
        src.disabled_reason = None if active else (reason or "disabled by operator")
        if active:
            src.consecutive_failures = 0
    typer.echo(f"{slug}: {'enabled' if active else 'disabled'}")


@sources_app.command("enable")
def sources_enable(slug: str) -> None:
    _settings()
    _set_active(slug, True, None)


@sources_app.command("disable")
def sources_disable(slug: str, reason: Annotated[str, typer.Option()] = "operator") -> None:
    _settings()
    _set_active(slug, False, reason)


@sources_app.command("validate")
def sources_validate(
    slug: Annotated[list[str] | None, typer.Option("--slug", help="Limit to these slugs")] = None,
    markdown: Annotated[Path | None, typer.Option(help="Write a Markdown report")] = None,
    json_out: Annotated[Path | None, typer.Option("--json", help="Write a JSON report")] = None,
    strict: Annotated[bool, typer.Option(help="Exit 1 if an enabled source fails")] = False,
) -> None:
    """Fetch every registered feed (no database needed) and report what actually works."""
    settings = get_settings()
    configure_logging(settings.log_level, "text")
    from gjurme.ingestion.fetcher import FeedFetcher, build_http_client
    from gjurme.sources.registry import load_registry
    from gjurme.sources.validator import to_json, to_markdown, validate_source

    registry = load_registry()
    selected = [c for c in registry.sources if not slug or c.slug in slug]
    fetcher = FeedFetcher(
        client=build_http_client(settings.http_timeout_seconds),
        user_agent=settings.http_user_agent,
        max_bytes=settings.http_max_bytes,
        respect_robots=settings.respect_robots_txt,
    )
    reports = [validate_source(fetcher, cfg) for cfg in selected]
    fetcher.client.close()
    md = to_markdown(reports)
    typer.echo(md)
    if markdown:
        markdown.write_text(md, "utf-8")
    if json_out:
        json_out.write_text(
            json.dumps(to_json(reports), indent=2, default=str, ensure_ascii=False), "utf-8"
        )
    failing = [r.slug for r in reports if r.enabled and not r.ok]
    if strict and failing:
        typer.echo(f"failing enabled sources: {failing}", err=True)
        raise typer.Exit(1)


# =============================================================================================
# pipeline stages
# =============================================================================================
def _session_factory() -> sessionmaker[Session]:
    from gjurme.db.session import get_sessionmaker

    return get_sessionmaker()


@contextmanager
def _pipeline_lock(factory: sessionmaker[Session]) -> Iterator[None]:
    """Hold the scheduler's pipeline lock, so a stage run by hand never overlaps a scheduled run
    (two ENRICH stages analyse the same articles; two CLUSTER stages split the same stories)."""
    from gjurme.pipeline.locking import PIPELINE_LOCK_KEY, advisory_lock

    with advisory_lock(factory.kw["bind"], PIPELINE_LOCK_KEY) as acquired:
        if not acquired:
            typer.echo(
                "A pipeline run is in progress (it holds the lock). Try again shortly.", err=True
            )
            raise typer.Exit(1)
        yield


@app.command()
def run(
    stages: Annotated[str, typer.Option(help="Comma-separated stages")] = (
        "ingest,process,summarize,enrich,cluster,quality"
    ),
    source: Annotated[list[str] | None, typer.Option("--source")] = None,
) -> None:
    """Run the pipeline once (with the pipeline lock, recorded in ops.pipeline_runs)."""
    settings = _settings()
    from gjurme.pipeline.runner import run_pipeline

    result = run_pipeline(
        settings,
        _session_factory(),
        trigger="cli",
        stages=[x.strip() for x in stages.split(",") if x.strip()],
        only_sources=source,
    )
    _echo_json({"run_id": result.run_id, "status": result.status, "stats": result.stats})
    if result.status == "failed":
        raise typer.Exit(1)


@app.command()
def ingest(source: Annotated[list[str] | None, typer.Option("--source")] = None) -> None:
    """INGEST stage only."""
    settings = _settings()
    from gjurme.pipeline.runner import run_pipeline

    result = run_pipeline(
        settings, _session_factory(), trigger="cli", stages=["ingest"], only_sources=source
    )
    _echo_json(result.stats)


@app.command()
def process() -> None:
    """PROCESS stage only (raw → articles)."""
    settings = _settings()
    from gjurme.ingestion.processor import process_pending

    factory = _session_factory()
    with _pipeline_lock(factory), factory() as s:
        _echo_json(process_pending(s, settings).as_dict())


@app.command()
def enrich(
    limit: Annotated[int | None, typer.Option(help="Override ENRICH_MAX_PER_RUN")] = None,
    article_id: Annotated[list[int] | None, typer.Option("--article-id")] = None,
) -> None:
    """ENRICH stage only (respects budget, kill switch and circuit breaker)."""
    settings = _settings()
    if limit is not None:
        settings = settings.model_copy(update={"enrich_max_per_run": limit})
    from gjurme.enrichment.service import build_provider, run_enrichment

    factory = _session_factory()
    with _pipeline_lock(factory):
        stats = run_enrichment(factory, settings, build_provider(settings), article_ids=article_id)
    _echo_json(stats.as_dict())


@app.command()
def cluster(
    rebuild_days: Annotated[
        int | None,
        typer.Option(help="Re-cluster the last N days from scratch (story ids change)"),
    ] = None,
) -> None:
    """CLUSTER stage only: group articles that report the same event into stories."""
    settings = _settings()
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from gjurme.stories.clustering import cluster_pending, rebuild

    factory = _session_factory()
    with _pipeline_lock(factory), factory() as s:
        if rebuild_days is not None:
            since = datetime.now(ZoneInfo(settings.timezone)).date() - timedelta(days=rebuild_days)
            _echo_json(rebuild(s, settings, since))
        else:
            _echo_json(cluster_pending(s, settings).as_dict())


@app.command("stories-review")
def stories_review(
    hours: Annotated[int, typer.Option(help="Look-back window")] = 48,
    markdown: Annotated[Path | None, typer.Option(help="Also write the report here")] = None,
) -> None:
    """Markdown review of story clustering on the latest headlines (to check the thresholds)."""
    settings = _settings(validate=False)
    from gjurme.stories.review import review_report

    with _session_factory()() as s:
        report = review_report(s, settings, hours=hours)
    typer.echo(report)
    if markdown is not None:
        markdown.write_text(report, "utf-8")


@app.command("stories-sample")
def stories_sample(
    out: Annotated[Path, typer.Option(help="Write the sample (JSON) here")],
    hours: Annotated[int, typer.Option(help="Look-back window")] = 72,
) -> None:
    """Export the latest articles as a story-evaluation sample to label (derived data only:
    headlines, entities and the excerpt's content words, never its text; ADR-003)."""
    _settings(validate=False)
    from gjurme.stories.evaluation import dumps, export_sample

    with _session_factory()() as s:
        sample = export_sample(s, hours=hours)
    out.write_text(dumps(sample), "utf-8")
    typer.echo(f"{len(sample['articles'])} articles → {out}")


@app.command("enrich-sample")
def enrich_sample(
    out: Annotated[Path, typer.Option(help="Write the gold set to label (JSON) here")],
    api: Annotated[str, typer.Option(help="The site whose public API to read")] = (
        "https://gjurm.vercel.app"
    ),
    size: Annotated[int, typer.Option(help="Articles to draw")] = 150,
    days: Annotated[int, typer.Option(help="Window, in days, ending yesterday")] = 7,
    seed: Annotated[int, typer.Option(help="Random seed (the same seed, the same sample)")] = 2026,
) -> None:
    """Draw a gold set for ``enrich-eval`` from the public API, spread over outlets and topics,
    one article per story (no database; derived data only, ADR-003)."""
    from datetime import UTC, datetime, timedelta

    from gjurme.enrichment.evaluation import dumps, sample_from_api

    until = datetime.now(UTC).date() - timedelta(days=1)
    data = sample_from_api(api.rstrip("/"), size=size, days=days, until=until, seed=seed)
    out.write_text(dumps(data), "utf-8")
    outlets = len({a["outlet"] for a in data["articles"]})
    typer.echo(f"{len(data['articles'])} articles from {outlets} outlets → {out}")


@app.command("enrich-record")
def enrich_record(
    gold: Annotated[Path, typer.Option(help="Gold set (JSON)")],
    out: Annotated[Path, typer.Option(help="Write the recorded run (JSON) here")],
    name: Annotated[str, typer.Option(help="The provider's name in the results table")],
    rules: Annotated[
        bool, typer.Option(help="Record the keyword rules too (as 'keyword rules, full text')")
    ] = False,
    shard: Annotated[str, typer.Option(help="k/n: only every n-th article from the k-th")] = "0/1",
    pause: Annotated[float, typer.Option(help="Seconds between requests")] = 0.0,
    print_tag: Annotated[
        str | None, typer.Option(help="Also print the recorded run to stdout, in tagged chunks")
    ] = None,
) -> None:
    """Analyse every article of a gold set with the configured model (``LLM_*``), as the ENRICH
    stage would, reading the excerpts from the database; store the answers and the inputs'
    tokens, never the excerpts. Changes nothing in the database."""
    settings = _settings(validate=False)
    from gjurme.enrichment.evaluation import (
        excerpts_from_db,
        load_gold,
        record_run,
        recorded_file,
    )
    from gjurme.enrichment.providers import FakeProvider
    from gjurme.enrichment.service import build_provider

    k, n = (int(x) for x in shard.split("/"))
    articles = [a for i, a in enumerate(load_gold(gold, labelled_only=False)) if i % n == k]
    with _session_factory()() as s:
        excerpts = excerpts_from_db(s, [a.article_id for a in articles])
    missing = sum(1 for a in articles if not excerpts.get(a.article_id))
    typer.echo(f"{len(articles)} articles, {missing} without an excerpt in the database", err=True)
    provider = build_provider(settings)
    batch = settings.llm_batch_size if settings.llm_provider == "openai_compatible" else 1

    def progress(done: int, total: int) -> None:
        typer.echo(f"{name}: {done}/{total}", err=True)

    providers = {
        name: {
            "model": provider.model,
            "batch_size": batch,
            "records": [
                r.as_dict()
                for r in record_run(
                    articles,
                    excerpts,
                    provider,
                    batch_size=batch,
                    max_output_tokens=settings.llm_max_output_tokens,
                    pause_seconds=pause,
                    progress=progress,
                )
            ],
        }
    }
    if rules:
        providers["keyword rules, full text"] = {
            "model": "fake",
            "batch_size": 1,
            "records": [r.as_dict() for r in record_run(articles, excerpts, FakeProvider())],
        }
    data = recorded_file(articles, excerpts, providers)
    out.write_text(json.dumps(data, ensure_ascii=False))
    typer.echo(f"recorded → {out}", err=True)
    if print_tag:
        from gjurme.enrichment.evaluation import log_chunks

        for line in log_chunks(data, print_tag):
            typer.echo(line)


@app.command("enrich-eval")
def enrich_eval(
    gold: Annotated[Path, typer.Option(help="Labelled gold set")] = Path(
        "tests/fixtures/enrich/gold.json"
    ),
    recorded: Annotated[
        list[Path] | None,
        typer.Option(help="Recorded runs [tests/fixtures/enrich/recorded-*.json]"),
    ] = None,
    baseline: Annotated[
        Path | None, typer.Option(help="Fail when a score falls below this baseline")
    ] = None,
    tolerance: Annotated[float, typer.Option(help="Allowed fall below the baseline")] = 0.02,
    write_baseline: Annotated[
        Path | None, typer.Option(help="Write the current scores as the baseline")
    ] = None,
    merge: Annotated[
        Path | None, typer.Option(help="Merge the recorded runs (shards) into this file, then stop")
    ] = None,
    from_log: Annotated[
        list[Path] | None,
        typer.Option(help="With --merge: read the runs from Enrichment evaluation job logs"),
    ] = None,
    json_out: Annotated[
        Path | None, typer.Option("--json", help="Write the scores as JSON")
    ] = None,
) -> None:
    """Score the analysis on the hand-labelled gold set: the keyword rules anew, every model from
    its recorded answers through the pipeline's own parsing and grounding (no model is called,
    no database; docs/AI_ENRICHMENT.md#measured-quality)."""
    from gjurme.enrichment.evaluation import (
        baseline_of,
        evaluate,
        load_recorded,
        merge_recorded,
        regressions,
        report,
    )

    paths = recorded or sorted(gold.parent.glob("recorded-*.json"))
    if merge is not None:
        from gjurme.enrichment.evaluation import from_logs

        parts = (
            from_logs([p.read_text("utf-8", errors="replace") for p in from_log])
            if from_log
            else [load_recorded(p) for p in paths]
        )
        merge.write_text(json.dumps(merge_recorded(parts), ensure_ascii=False, indent=1) + "\n")
        typer.echo(f"{len(parts)} recorded parts → {merge}")
        return
    from gjurme.enrichment.evaluation import label_free, report_label_free

    if paths:
        typer.echo(report_label_free(label_free(gold, paths)))
    results = evaluate(gold, paths)
    typer.echo(report(results))
    if json_out is not None:
        json_out.write_text(json.dumps([r.as_dict() for r in results], indent=2) + "\n")
    if write_baseline is not None:
        write_baseline.write_text(json.dumps(baseline_of(results), indent=2) + "\n")
        typer.echo(f"baseline → {write_baseline}")
    if baseline is not None:
        problems = regressions(results, json.loads(baseline.read_text("utf-8")), tolerance)
        for p in problems:
            typer.echo(f"REGRESSION {p}", err=True)
        if problems:
            raise typer.Exit(1)
        typer.echo(f"no score below the baseline (tolerance {tolerance})")


@app.command("stories-eval")
def stories_eval(
    paths: Annotated[
        list[Path] | None,
        typer.Argument(help="Labelled samples, files or directories [tests/fixtures/stories]"),
    ] = None,
    pair_threshold: Annotated[float | None, typer.Option(help="Pair threshold to try")] = None,
    group_threshold: Annotated[float | None, typer.Option(help="Group threshold")] = None,
    idf_power: Annotated[float | None, typer.Option(help="IDF power")] = None,
    errors: Annotated[int, typer.Option(help="Wrong and missed pairs to list")] = 20,
    fit: Annotated[
        bool,
        typer.Option(
            "--fit",
            help="Fit the pair weights on the samples, print them, and score each day with "
            "weights fitted on the other days",
        ),
    ] = False,
) -> None:
    """Score story clustering on hand-labelled real news: precision and recall over article
    pairs (no database; docs/TESTING.md). Parameters default to the current settings."""
    settings = _settings(validate=False)
    from dataclasses import replace

    from gjurme.stories.clustering import ClusterParams
    from gjurme.stories.evaluation import load_samples, report, summary_line
    from gjurme.stories.fit import fit_weights, leave_one_day_out

    params = ClusterParams.from_settings(settings)
    params = replace(
        params,
        pair_threshold=params.pair_threshold if pair_threshold is None else pair_threshold,
        group_threshold=params.group_threshold if group_threshold is None else group_threshold,
        idf_power=params.idf_power if idf_power is None else idf_power,
    )
    samples = load_samples(paths or [Path("tests/fixtures/stories")])
    if not samples:
        typer.echo("no samples found", err=True)
        raise typer.Exit(2)
    if fit:
        weights = fit_weights(samples, idf_power=params.idf_power)
        typer.echo(f"base {weights.base:.2f}")
        for name, weight in weights.signals._asdict().items():
            typer.echo(f"{name} {weight:.2f}")
        typer.echo("\nEach day with weights fitted on the other days:")
        for name, scores in leave_one_day_out(samples, params):
            typer.echo(f"{name}: {summary_line(scores)}")
        return
    typer.echo(report(samples, params, errors=errors)[1])


@app.command("enrich-requeue")
def enrich_requeue(
    older_than_version: Annotated[str | None, typer.Option(help="Prompt version cut-off")] = None,
    failed: Annotated[bool, typer.Option(help="Requeue failed/skipped articles")] = False,
    article_id: Annotated[list[int] | None, typer.Option("--article-id")] = None,
    provider: Annotated[
        str | None,
        typer.Option(help="Articles analysed by this provider, e.g. 'fake' (keyword rules)"),
    ] = None,
) -> None:
    """Mark articles for re-enrichment (new prompt/model, post-outage recovery)."""
    _settings()
    from gjurme.db.session import session_scope
    from gjurme.enrichment.service import requeue

    with session_scope() as s:
        n = requeue(
            s,
            older_than_prompt=older_than_version,
            article_ids=article_id,
            include_failed=failed,
            provider=provider,
        )
    typer.echo(f"requeued {n} articles")


@app.command()
def quality() -> None:
    """Run data-quality checks now."""
    _settings()
    from gjurme.db.session import session_scope
    from gjurme.quality.checks import run_checks

    with session_scope() as s:
        results = run_checks(s, None)
    _echo_json(
        [
            {"check": r.name, "status": r.status, "observed": r.observed, "threshold": r.threshold}
            for r in results
        ]
    )


@app.command()
def openapi(
    out: Annotated[Path | None, typer.Option(help="Write to this file instead of stdout.")] = None,
) -> None:
    """Print the API's OpenAPI schema. The frontend generates its API types from it
    (frontend/src/shared/api/openapi.json, then `npm run api:types`)."""
    from gjurme.api.app import create_app

    doc = create_app(_settings(validate=False), sessionmaker()).openapi()
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.write_text(text, encoding="utf-8")


@app.command()
def retention(dry_run: Annotated[bool, typer.Option()] = True) -> None:
    """Apply the retention policy (default: dry run)."""
    settings = _settings()
    from gjurme.db.session import session_scope
    from gjurme.pipeline.retention import apply_retention

    with session_scope() as s:
        _echo_json(apply_retention(s, settings, dry_run=dry_run))


@app.command("db-usage")
def db_usage(
    days: Annotated[int, typer.Option(min=1, help="Pipeline runs of the last N days")] = 7,
    as_json: Annotated[bool, typer.Option("--json", help="JSON instead of a table")] = False,
) -> None:
    """Database and table sizes (with indexes), each pipeline stage's average duration, and the
    compute time the pipeline keeps a scale-to-zero database awake. Reads only."""
    _settings()
    from gjurme.db.session import session_scope
    from gjurme.db.usage import database_usage, format_usage

    with session_scope() as s:
        usage = database_usage(s, days)
    if as_json:
        _echo_json(usage)
    else:
        typer.echo(format_usage(usage), nl=False)


@app.command("neon-usage")
def neon_usage() -> None:
    """How much of Neon's monthly compute and transfer is used, from Neon's API (NEON_API_KEY,
    NEON_PROJECT_ID). Does not touch the database. Exits 1 when a limit is nearly used, when
    the pace so far would use it up, or when the usage cannot be read."""
    from datetime import UTC, datetime

    from gjurme.db.neon import NeonUsageError, describe, fetch_usage

    settings = _settings(validate=False)
    key = settings.neon_api_key.get_secret_value().strip() if settings.neon_api_key else ""
    project = (settings.neon_project_id or "").strip()
    if not key or not project:
        typer.echo("neon-usage: not configured (NEON_API_KEY and NEON_PROJECT_ID)")
        return
    try:
        usage = fetch_usage(
            project,
            key,
            limit_cu_hours=settings.neon_limit_cu_hours,
            limit_transfer_gb=settings.neon_limit_transfer_gb,
        )
    except NeonUsageError as exc:
        typer.echo(f"neon-usage: {exc}", err=True)
        raise typer.Exit(1) from None
    lines, warnings = describe(usage, datetime.now(UTC), settings.neon_warn_percent)
    typer.echo("\n".join(lines))
    for warning in warnings:
        if os.environ.get("GITHUB_ACTIONS"):
            typer.echo(f"::error title=Neon quota::{_annotation(warning)}")
    if warnings:
        raise typer.Exit(1)


@app.command("refresh-front-page")
def refresh_front_page() -> None:
    """Ask the live site (PUBLIC_BASE_URL) for the front page's answers right after a run, while
    the database is awake, so that readers' first visits need not wake it. For free hosting; run
    it as the pipeline ends. Never fails: at worst the front page is made when a reader asks."""
    settings = _settings(validate=False)
    from gjurme.pipeline.front_page import last_finished, refresh

    if not settings.public_base_url.startswith("https://"):
        typer.echo("front page: no public site to refresh (PUBLIC_BASE_URL)")
        return
    with _session_factory()() as s:
        finished = last_finished(s)
    problem = refresh(settings.public_base_url, finished, say=typer.echo) if finished else None
    if problem and os.environ.get("GITHUB_ACTIONS"):
        typer.echo(f"::warning title=Front page::{_annotation(problem)}")


@app.command("entities-cleanup")
def entities_cleanup(
    apply: Annotated[bool, typer.Option(help="Make the changes (default: report only)")] = False,
    show: Annotated[int, typer.Option(help="Merges to list in the report")] = 40,
) -> None:
    """Remove outlets' own names from their articles' entities and merge the case forms of one
    person or place (Kosova / Kosovës / Kosovën). Read the report first: --apply cannot be undone
    except from a backup."""
    _settings()
    from gjurme.enrichment.entities import cleanup_entities

    factory = _session_factory()
    with _pipeline_lock(factory), factory() as s, s.begin():
        _echo_json(cleanup_entities(s, apply=apply, show=show))


@app.command("topics-relabel")
def topics_relabel(
    days: Annotated[int, typer.Option(help="Articles published in the last N days")] = 35,
    apply: Annotated[bool, typer.Option(help="Make the changes (default: report only)")] = False,
    show: Annotated[int, typer.Option(help="Changed articles to list in the report")] = 20,
) -> None:
    """Apply the current topic rules to articles the keyword rules analysed before they changed
    (ADR-046), and give their stories the new topic. Articles a model analysed stay as they are."""
    settings = _settings()
    from zoneinfo import ZoneInfo

    from gjurme.enrichment.relabel import relabel_topics

    factory = _session_factory()
    with _pipeline_lock(factory), factory() as s:
        tz = ZoneInfo(settings.timezone)
        _echo_json(relabel_topics(s, tz, days=days, apply=apply, examples=show))


@app.command("dedup-revisions")
def dedup_revisions(
    days: Annotated[int, typer.Option(help="Articles published in the last N days")] = 30,
    apply: Annotated[bool, typer.Option(help="Make the changes (default: report only)")] = False,
    show: Annotated[int, typer.Option(help="Revisions to list in the report")] = 40,
) -> None:
    """Fold one outlet's edited headlines stored before dedup layer L3b existed: the edit is
    hidden and linked to the article readers see, which takes the newest wording. Nothing is
    deleted; an edit can be unhidden like a takedown."""
    settings = _settings()
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from gjurme.ingestion.revisions import fold_revisions

    tz = ZoneInfo(settings.timezone)
    since = datetime.now(tz).date() - timedelta(days=days)
    factory = _session_factory()
    with _pipeline_lock(factory), factory() as s, s.begin():
        _echo_json(fold_revisions(s, tz, since, apply=apply, show=show))


@app.command()
def scheduler(
    once: Annotated[
        bool,
        typer.Option(
            "--once",
            help="One tick, then exit: for hosting without a long-running process, where an "
            "external timer (the free-hosting GitHub workflow) starts it. Exits 1 if the run "
            "failed.",
        ),
    ] = False,
    skip_if_recent: Annotated[
        int,
        typer.Option(
            "--skip-if-recent",
            min=0,
            help="With --once: do nothing when a run started within this many minutes and did "
            "not fail. For a second, fallback timer: two clocks must not mean two runs.",
        ),
    ] = 0,
) -> None:
    """Run forever: pipeline every SCHEDULER_INTERVAL_MINUTES, retention daily."""
    settings = _settings()
    from gjurme.pipeline.scheduler import Scheduler

    if once and skip_if_recent:
        from sqlalchemy import text

        from gjurme.db.session import session_scope

        with session_scope() as s:
            recent = s.execute(
                text("""
                SELECT round(extract(epoch FROM now() - max(started_at)) / 60)
                FROM ops.pipeline_runs
                WHERE status IN ('running', 'succeeded', 'partial')
                  AND started_at >= now() - make_interval(mins => :minutes)
            """),
                {"minutes": skip_if_recent},
            ).scalar()
        if recent is not None:
            typer.echo(f"pipeline run: skipped (a run started {int(recent)} min ago)")
            return
    sched = Scheduler(settings, _session_factory())
    if once:
        sched.tick()
        typer.echo(f"pipeline run: {sched.last_status}")
        quality = sched.last_stats.get("quality") or {}
        in_github = os.environ.get("GITHUB_ACTIONS") == "true"
        found = {r["name"]: r.get("summary") or "" for r in quality.get("results") or []}
        for level, key in (("warning", "warnings"), ("error", "failures")):
            for name in quality.get(key) or []:
                line = f"{name}: {found[name]}" if found.get(name) else name
                typer.echo(f"data quality {level}: {line}")
                if in_github:  # an annotation on the run's summary page, saying what and where
                    typer.echo(
                        f"::{level} title=Data quality::{_annotation(line)} (docs/OPERATIONS.md)"
                    )
        if sched.last_status in ("failed", "crashed"):
            raise typer.Exit(1)
        return
    sched.install_signal_handlers()
    sched.run_forever()


def _annotation(message: str) -> str:
    """A GitHub Actions workflow command's message: %, CR and LF are its escapes."""
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


@app.command()
def healthcheck(
    component: Annotated[str, typer.Option(help="api | scheduler | db")] = "db",
    max_age_minutes: Annotated[int, typer.Option(help="Scheduler heartbeat max age")] = 5,
) -> None:
    """Container health probe. Exit 0 = healthy, 1 = unhealthy (used by Docker HEALTHCHECK)."""
    settings = get_settings()
    from datetime import UTC, datetime

    from sqlalchemy import create_engine, text

    try:
        engine = create_engine(settings.database_url, connect_args={"connect_timeout": 5})
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            if component == "scheduler":
                row = conn.execute(
                    text("SELECT value->>'at' FROM ops.settings WHERE key = 'scheduler_heartbeat'")
                ).scalar()
                if row is None:
                    typer.echo("no heartbeat yet", err=True)
                    raise typer.Exit(1)
                age = (datetime.now(UTC) - datetime.fromisoformat(row)).total_seconds() / 60
                if age > max_age_minutes:
                    typer.echo(f"heartbeat is {age:.1f} min old", err=True)
                    raise typer.Exit(1)
        engine.dispose()
    except typer.Exit:
        raise
    except Exception as exc:
        typer.echo(f"unhealthy: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo("ok")


@app.command("alert-test")
def alert_test() -> None:
    """Send a test alert through the configured webhook."""
    settings = _settings()
    from gjurme.alerts.engine import Alert, AlertDispatcher
    from gjurme.db.session import session_scope

    with session_scope() as s:
        events = AlertDispatcher(settings).dispatch(
            s, [Alert("test", "info", "Test alert", "If you can read this, alerting works.")]
        )
    _echo_json([{"delivered": e.delivered, "error": e.delivery_error} for e in events])


@app.command()
def api(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8000,
    reload: Annotated[bool, typer.Option()] = False,
) -> None:
    """Serve the HTTP API (development convenience; production runs uvicorn directly)."""
    _settings()
    import uvicorn

    uvicorn.run(
        "gjurme.api.app:create_app",
        factory=True,
        host=host,
        port=port,
        reload=reload,
        log_config=None,
    )


# =============================================================================================
# demo
# =============================================================================================
@demo_app.command("seed")
def demo_seed(
    days: Annotated[int, typer.Option()] = 30,
    enrich_all: Annotated[bool, typer.Option(help="Enrich with the fake provider")] = True,
) -> None:
    """Load a synthetic dataset through the real process, enrich and cluster stages (dev only)."""
    settings = _settings()
    from gjurme import demo
    from gjurme.db.reference import sync_topics
    from gjurme.db.session import session_scope
    from gjurme.enrichment.providers import FakeProvider
    from gjurme.enrichment.service import run_enrichment
    from gjurme.ingestion.processor import process_pending
    from gjurme.stories.clustering import cluster_pending

    try:
        with session_scope() as s:
            sync_topics(s)
            n = demo.seed(s, settings, days=days)
    except demo.DemoRefusedError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    with _session_factory()() as s:
        processed = process_pending(s, settings, max_items=1_000_000).as_dict()
    enriched = {}
    if enrich_all:
        fake_settings = settings.model_copy(
            update={"enrich_max_per_run": 1_000_000, "enrich_concurrency": 1}
        )
        enriched = run_enrichment(_session_factory(), fake_settings, FakeProvider()).as_dict()
    with _session_factory()() as s:
        clustered = cluster_pending(s, settings, max_articles=1_000_000).as_dict()
    _echo_json({"raw_items": n, "process": processed, "enrich": enriched, "cluster": clustered})


def main() -> None:  # pragma: no cover
    try:
        app()
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":  # pragma: no cover
    main()
