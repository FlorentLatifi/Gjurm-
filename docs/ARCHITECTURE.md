# Architecture

GJURMË is a **modular monolith**: one Python package (`gjurme`), one container image, one PostgreSQL database. The same image runs in three roles:

| Role | Command | What it does | Restart policy |
|---|---|---|---|
| `api` | `uvicorn gjurme.api.app:create_app --factory` | Serves `/api/v1/*`, `/health*`, `/metrics` | always |
| `scheduler` | `gjurme scheduler` | Runs the pipeline every 15 min, daily retention, admin run requests, heartbeat | always (stop grace 10 min, so a run finishes) |
| `migrate` | `gjurme db upgrade` | Applies Alembic migrations, then exits | once, before `api`/`scheduler` start |

The SPA is built into static files and served by **Caddy**, which also terminates TLS and reverse-proxies `/api` and `/health` to the API. Why this shape and not microservices, a queue or an orchestrator: [ADR-001](DECISIONS.md#adr-001-modular-monolith-one-image-two-processes), [ADR-004](DECISIONS.md#adr-004-no-queue-no-orchestrator).

The same roles also run without a server ([ADR-027](DECISIONS.md#adr-027-a-0-path-without-a-server-vercel--neon--github-actions)): `api` as a Vercel Python function (`api/index.py`) behind Vercel's CDN, which takes Caddy's place (`vercel.json`); `migrate` and `scheduler` as a GitHub Actions workflow every 30 minutes (`gjurme db upgrade`, then `gjurme scheduler --once`: one tick of the same loop); the database on Neon.

## System

```mermaid
flowchart LR
    subgraph Internet
        U[Browser]
        FEEDS[(Publisher RSS feeds)]
        LLM[Anthropic Messages API]
        GHA[GitHub Actions<br/>CI · source validation · uptime monitor]
        HOOK[Alert webhook<br/>Slack / Discord / ntfy]
    end
    subgraph VPS["Single VPS · Docker Compose"]
        CADDY["web (Caddy)<br/>TLS · SPA · CSP · reverse proxy"]
        API["api (FastAPI)"]
        SCHED["scheduler"]
        PG[("db (PostgreSQL 16)<br/>raw · core · ops")]
        BK["backup<br/>pg_dump nightly · restore check weekly"]
    end
    U -->|HTTPS 443| CADDY -->|/api /health| API
    API --> PG
    SCHED -->|conditional GET| FEEDS
    SCHED -->|structured output| LLM
    SCHED --> PG
    SCHED -->|alerts| HOOK
    BK --> PG
    GHA -->|/health, /api/v1/status| CADDY
```

Network isolation (production compose): `db` sits only on an `internal` network with no route out. `scheduler` and `backup` also join an `egress` network (feeds, LLM API, webhook, off-site storage). `api` reaches the database and nothing else. Only Caddy publishes ports (80/443).

## Pipeline

One run = `ingest → process → enrich → cluster → quality → alerts`. Every stage reads its work from PostgreSQL and writes its result back, so any stage can be re-run alone (`gjurme ingest|process|enrich|cluster|quality`), and a crash leaves work for the next run instead of losing it. CLUSTER groups the articles that report one event into a story (`story_id IS NULL` is its queue; [ADR-020](DECISIONS.md#adr-020-stories-by-tf-idf-clustering-with-name-guards-no-embeddings)).

```mermaid
sequenceDiagram
    autonumber
    participant S as Scheduler
    participant L as pg_try_advisory_lock
    participant F as Feed (publisher)
    participant R as raw.*
    participant C as core.*
    participant M as LLM
    participant O as ops.*
    S->>L: try lock (non-blocking)
    alt lock held elsewhere
        S->>O: pipeline_runs(status=skipped_locked)
    else acquired
        S->>O: pipeline_runs(status=running)
        loop each active source (isolated, 4 in parallel)
            S->>F: GET feed (robots.txt checked, If-None-Match / If-Modified-Since, 15 s timeout, 5 MB cap)
            F-->>S: 200 / 304 / error
            S->>R: feed_fetches row + feed_items upsert (L1 dedup)
        end
        S->>R: pending feed_items
        S->>C: normalize, validate, dedup L2–L4, articles upsert
        S->>C: enrichment queue (newest first, per-run cap)
        S->>M: title + excerpt → JSON (budget reserved first)
        M-->>S: structured output
        S->>C: validate, ground entities, enrichments + bridges
        S->>C: group the articles of the last 48 h into stories (pair scores, average link)
        S->>O: 16 data-quality checks → data_quality_results
        S->>O: alert evaluation → alert_events (+ webhook)
        S->>O: pipeline_runs(status, per-stage stats)
    end
```

Failure behaviour, stage by stage:

| Stage | Failure | Result |
|---|---|---|
| ingest | most feeds fail in the same run | Treated as an outage on this side (DNS, egress): the fetches are logged but do not count towards auto-disabling the outlets. `source_freshness_6h` fails once nothing has been collected for 6 h. |
| ingest | one feed times out / 5xx / is malformed | That source's fetch is recorded with the error; the others continue. From 3 failures in a row (`SOURCE_FAILURE_PARTIAL_THRESHOLD`) the run ends `partial`; one or two are an outlet's blip and leave it `succeeded`. After 20 consecutive failures (~5 h) the source is auto-disabled and an alert fires; it is fetched again every 6 h and re-enabled when a fetch succeeds. Malformed XML that feedparser can recover is used and flagged; control characters PostgreSQL cannot store (NUL) are dropped. |
| ingest | every item of a fetch is new (≥ 5) although the source was fetched before | The outlet published more since then than its feed lists: the next pages (`?paged=2`, `?paged=3`) are read until they reach items already stored; their items count towards that fetch. A next page that fails, or a feed that serves page 1 again, ends it without counting against the source. A feed that overflowed so in the last 24 h without catching up (no next page: Zëri) is read a second time at the end of each run (`INGEST_SECOND_READ`). `feed_overflow_24h` warns when even that did not catch up. |
| process | one entry lacks a title/URL, has an unsafe URL, is too old | Rejected with a reason in `raw.feed_items.rejection_reason`; counted by the rejection-rate check. |
| enrich | timeout, 429, 5xx | SDK retries, then the attempt is stored as `failed`; the article is retried in later runs (max 3 attempts). |
| enrich | invalid JSON / schema violation | One repair pass, then stored as `invalid` with the raw response. |
| enrich | auth error, model not found | Fatal: the stage stops for this run without consuming the article's attempts; alert fires. |
| enrich | daily budget reached | No further calls are dispatched; the remaining articles stay `pending` for later runs (newest first); alert fires (deduplicated per day key for 6 h). |
| enrich | 5 consecutive failures | Circuit breaker opens; the stage stops; alert fires. |
| cluster | crash mid-run | Batches commit separately; unclustered articles stay `story_id IS NULL` and are picked up by the next run (`story_backlog_2h` check). |
| any | process crash | The lock dies with the connection; the next run marks the orphaned row `abandoned`. |

## AI enrichment flow

```mermaid
flowchart TD
    Q[Queue: pending, or failed with attempts left<br/>newest first, ENRICH_MAX_PER_RUN] --> P{Paused?<br/>ops.settings kill switch}
    P -- yes --> X[skip stage]
    P -- no --> H[input_hash = prompt v · schema v · model · title · excerpt]
    H --> CH{Cache hit?<br/>same hash, another article}
    CH -- yes --> CC[store status=cached, cost 0]
    CH -- no --> B{BudgetGuard.reserve<br/>estimated cost ≤ remaining today?}
    B -- no --> BX[stop: budget exhausted → alert]
    B -- yes --> CALL[Messages API<br/>cached system prompt · JSON schema output]
    CALL -- refusal / max_tokens --> INV[status=refused / invalid]
    CALL -- error --> ERR{fatal?}
    ERR -- yes --> STOP[stop stage, attempt not consumed]
    ERR -- no --> FAIL[status=failed, attempt +1, breaker +1]
    CALL -- ok --> V[Pydantic validation + one repair pass]
    V -- invalid --> INV
    V -- valid --> G[Grounding: drop entities not in the text]
    G --> W[articles denormalized fields + topics/entities bridges<br/>enrichments is_current, tokens, cost, latency]
```

Details, including the prompt, schema, model choice and cost model, are in [AI_ENRICHMENT.md](AI_ENRICHMENT.md).

## Code layout

```
backend/src/gjurme/
  config.py            Settings from env vars; validate_for_env() refuses unsafe prod config
  logging_setup.py     JSON logs with run_id / request_id context
  taxonomy.py          19 topics, event types, entity types (controlled vocabulary)
  db/                  SQLAlchemy models, engine/session factory, reference data sync
  migrations/          Alembic (shipped in the package: gjurme:migrations)
  sources/             sources.yaml registry (incl. editorial ratings), sync, feed validator
  ingestion/           fetcher (robots, conditional GET, SSRF guard), feed parser,
                       normalizers, processor (validation + dedup L1–L4)
  enrichment/          prompt, schema, providers (Anthropic, Fake), budget, grounding,
                       pricing, service (queue, cache, persistence)
  analytics/queries.py every analytical query (parameterized SQL)
  analytics/stories.py story feed, story detail, blindspots, source profiles
  stories/             similarity (tokens, TF-IDF, names), pair scores, clustering stage, review
                       report, evaluation on labelled live news (export, scores, fitted weights),
                       front page order,
                       related stories
  quality/checks.py    16 data-quality checks
  alerts/engine.py     alert rules, dedup, webhook delivery
  pipeline/            runner, advisory locking, scheduler loop, retention
  api/                 FastAPI app, routers (public, ops/admin), schemas, security, metrics
  cli.py               `gjurme` command (Typer)
  demo.py              fictional demo data (refuses to run in staging/production)
frontend/src/          layers, imports enforced by ESLint (docs/architecture/frontend_system.md)
  app/                 bootstrap, routes, shell (header, nav, footer), error recovery, theme
  features/            one folder per domain: query hooks, stateful blocks, pages
    stories/           feed (home), story page, blindspot, story card, coverage lens
    sources/ reading/  source list and profiles · my news bias
    analytics/         dashboard, trends, topics, entities
    articles/ system/  article search and detail · status banners, about, status
    filters/           the date-range / outlet filter row
  ui/                  pure components: card, states, coverage bar, rank list, charts
  stores/              browser-only state (reading record)
  shared/              API client and types, formatting, ratings model, URL-state hooks
  design/              tokens and global styles
deploy/                production compose, deploy/rollback script, backups, server bootstrap
```

## API

Base path `/api/v1`. OpenAPI UI at `/api/docs` (disable with `EXPOSE_DOCS=false`). Every analytics endpoint accepts `days` (1–366) **or** `from`/`to` (ISO dates, ≤ 366 days), plus `source` (repeatable slug). Responses are typed (Pydantic), errors use one envelope `{"error": {"code", "message", "details"}}`, and every response carries `X-Request-ID`.

### Public (rate-limited, cached for `API_CACHE_TTL_SECONDS`, `Cache-Control: public`)

Every public answer carries a weak `ETag` (a hash of its body). A browser that sends it back in `If-None-Match` after `max-age` gets `304 Not Modified` with no body when nothing changed, so returning readers revalidate instead of downloading the same JSON again.

| Method | Path | Returns |
|---|---|---|
| GET | `/stories` | Stories that started in the range, with coverage by perspective, factuality, ownership and region, tone, first reporter (null when an estimated time within 30 minutes of the earliest report leaves it open), outlets and blindspots. `topic`, `country` (an outlet from there covered it), `q`, `min_sources`, `sort=top\|latest` (`top`: outlets, halved for every third of the range since the story's latest report; without `topic` or `q`, and up to 7 days, one event may not fill it, ADR-041), `page`, `page_size` (≤ 50) |
| GET | `/stories/blindspots` | Stories one side (`kind=perspective`) or one country's outlets (`kind=region`) barely covered; the rule is in `method`, the outlets followed on each side in `followed`. Each blindspot says how many outlets it rests on (at least `min_followed`) |
| GET | `/stories/{id}` | One story: every outlet's headline (linked to the original) with the outlet's ratings, first report, entities, topics, up to 6 related stories (about the same thing by the words of their headlines and opening lines, ADR-042; often none) |
| GET | `/sources/{slug}` | One outlet: ratings and their basis, ownership, stories covered, first reports, exclusives, overlapping outlets, topic and name focus, recent stories |
| GET | `/analytics/overview` | Headline numbers: articles, unique stories, today vs yesterday, sources, enrichment share, sentiment mix, top topic, top entity |
| GET | `/analytics/volume` | Daily counts with 7-day moving average; `group_by=source\|topic` |
| GET | `/analytics/sentiment` | Daily sentiment mix and average; or per source/topic (`group_by`) |
| GET | `/analytics/sentiment/shift` | Topics whose average tone moved most, window vs previous window (`window` 3–30) |
| GET | `/analytics/trends/topics` | Topic momentum: growth = (cur − prev) / max(prev, 5) (`window` 3–30) |
| GET | `/analytics/trends/entities` | Entity spikes: z-score of last-24 h mentions vs 28-day baseline (`limit` ≤ 50) |
| GET | `/analytics/cooccurrence` | Entity pairs most often mentioned together (`limit` ≤ 100) |
| GET | `/topics` | All 19 topics with count, share, change and tone (zero-filled) |
| GET | `/topics/taxonomy` | The controlled vocabulary (slug, English/Albanian names, description) |
| GET | `/topics/{slug}` | Daily series, top entities and per-source counts for one topic |
| GET | `/entities` | Most-mentioned entities; `type`, `q` (search, ≥ 2 chars), `limit`, `offset` |
| GET | `/entities/{id}` | Mentions over time, co-mentions, topics, sources |
| GET | `/sources` | Per source: ratings, volume, original (non-duplicate) articles, stories covered, first reports, per-day rate, tone mix, top topics, verification and fetch health |
| GET | `/articles` | Search/filter: `q`, `topic`, `entity`, `sentiment`, `sort`, `page`, `page_size` (≤ 100). Never returns the publisher excerpt. |
| GET | `/articles/{id}` | Article metadata, AI analysis, topics, entities, related coverage, link to the original |

Outside `/api/v1` and the OpenAPI schema: `GET /api/share/stories/{id}` returns a story as a plain HTML page: what the app shows, without scripts. The edge sends link-preview crawlers (by User-Agent) there for `/stories/{id}`, and search engines to `GET /api/share/search/stories/{id}`, the same page with a lower place in the readers' budget; readers get the app ([ADR-045](DECISIONS.md#adr-045-every-page-says-what-it-is-before-any-script-runs)).

### Operational

| Method | Path | Auth | Returns |
|---|---|---|---|
| GET | `/health` | — | Liveness |
| GET | `/health/ready` | — | Database reachable + migration revision; 503 otherwise |
| GET | `/api/v1/status` | — | Public freshness: `ok` / `degraded` (a source failing 3 fetches in a row, a source auto-disabled, or last run partial) / `stale` (no successful run for `ALERT_STALE_PIPELINE_MINUTES`), last run, scheduler heartbeat, articles last 24 h, enrichment backlog, per-source health |
| GET | `/metrics` | internal network, or Bearer token | Prometheus metrics (HTTP + pipeline gauges read from the DB). Caddy answers 404 publicly. |

### Admin (`Authorization: Bearer $ADMIN_API_TOKEN`, separate rate-limit bucket)

| Method | Path | Purpose |
|---|---|---|
| GET | `/admin/runs`, `/admin/runs/{id}` | Run history and full per-stage statistics |
| POST | `/admin/pipeline/run` | Request a run (picked up by the scheduler within a minute; never runs inside the API) |
| GET | `/admin/costs` | LLM calls, tokens, cost per day and model; today's spend vs budget |
| POST | `/admin/enrichment/pause`, `/admin/enrichment/resume` | Kill switch for all LLM calls (no redeploy) |
| POST | `/admin/sources/{slug}/disable`, `/enable` | Stop or resume fetching a source |
| POST | `/admin/articles/{id}/hide`, `/unhide` | Takedown: removes the article from every public response |
| POST | `/admin/articles/{id}/reenrich` | Queue one article for re-enrichment |
| GET | `/admin/quality` | Latest result of every data-quality check |
| GET | `/admin/alerts` | Recent alerts, delivered and suppressed |
| GET | `/admin/failures` | Recent enrichment failures and rejected feed items |

## Request lifecycle (API)

1. Caddy: TLS, HSTS, strict CSP for the SPA, crawlers on `/stories/{id}` routed to the share page, one HTML file per page (`404.html` with status 404 for unknown addresses, `app.html` for stories, articles and names), static files with immutable caching for hashed assets (a missing chunk is a `404` with `no-store`, never the app shell) and `no-cache` revalidation for the HTML of every route and the other unhashed files, reverse proxy with `X-Forwarded-For`.
2. Middleware: request id → rate limit (per client IP; token buckets `default` / `search` / `admin`) → security headers → timing metrics.
3. Router: validated query params → cache lookup (key = path + normalized query) → on free hosting the front page's copies, made once per run and shared by all instances ([ADR-044](DECISIONS.md#adr-044-make-the-front-page-once-per-run-while-the-database-is-awake)), and the readers' budget ([ADR-043](DECISIONS.md#adr-043-one-budget-for-all-readers)) → one `analytics/queries.py` function → typed response.
4. Exceptions become the error envelope; 5xx never leak internals and are logged with the request id.

## Deployment

```mermaid
flowchart LR
    DEV[git push] --> CI[GitHub Actions CI<br/>lint · types · tests · E2E · scans]
    CI -->|default branch / v* tag| IMG[Build images<br/>Trivy scan<br/>push to GHCR :sha]
    IMG -->|DEPLOY_ENABLED=true| SSH[SSH to VPS as deploy user]
    SSH --> D[deploy.sh sha]
    D --> MIG[migrate<br/>gjurme db upgrade]
    MIG --> UP[compose up -d api scheduler web]
    UP --> HC{health checks pass<br/>within timeout?}
    HC -- yes --> OK[record .deploy-state]
    HC -- no --> RB[automatic rollback<br/>to previous sha]
```

Without a server, Vercel builds and deploys every push to the default branch itself (and a preview for every pull request). Migrations run at the start of every *Free hosting* workflow run, and a push that brings a new migration to the default branch starts one at once, so the migration usually finishes before Vercel's build of the code that needs it goes live. Migrations are expand-only, so the release still serving meanwhile keeps working against the migrated database ([OPERATIONS.md](OPERATIONS.md#deploy-and-rollback)).

Step-by-step instructions, secrets and costs: [DEPLOYMENT.md](DEPLOYMENT.md). Day-2 operations: [OPERATIONS.md](OPERATIONS.md).
