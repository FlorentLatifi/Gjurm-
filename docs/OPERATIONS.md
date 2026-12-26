# Operations runbook

**Without a server** (Vercel + Neon + GitHub Actions, [ADR-027](DECISIONS.md#adr-027-a-0-path-without-a-server-vercel--neon--github-actions)) there is nothing to log in to. The pipeline's logs are the *Free hosting* workflow runs in GitHub Actions, the API's are in Vercel (*Project → Logs*), and *Run workflow* there does what the commands below do on a server: `pipeline` runs now, `reanalyse` queues the keyword-rule results for Claude, `backup` saves a backup now. Watch the usage pages of Neon and Vercel against the free caps ([DEPLOYMENT.md](DEPLOYMENT.md#limits-and-what-to-watch)); the signals, alerts and quality checks below apply unchanged, except Docker healthchecks and `/metrics`.

On a server, commands assume you are the `deploy` user in `/opt/gjurme`, with:

```bash
# The compose file requires IMAGE_TAG; deploy.sh records the tag that is up in .deploy-state/running.
alias dc='IMAGE_TAG=$(cat .deploy-state/running) docker compose -f docker-compose.prod.yml'
alias gj='IMAGE_TAG=$(cat .deploy-state/running) docker compose -f docker-compose.prod.yml exec scheduler gjurme'   # CLI inside the running image
export TOKEN=$(grep ^ADMIN_API_TOKEN= .env | cut -d= -f2-)
admin() { curl -fsS -H "Authorization: Bearer $TOKEN" "https://$DOMAIN/api/v1/admin/$1" "${@:2}"; }
```

## Signals: what tells you something is wrong

| Signal | Where | Detects |
|---|---|---|
| **Uptime monitor** (GitHub Actions, every 30 min, a few minutes after the free-hosting pipeline) | Failed workflow run → GitHub e-mail to the owner | Site or API down, DB unreachable, **pipeline stale** (`/api/v1/status` = `stale`: no successful run for 120 min), TLS certificate < 14 days. Works when the whole server is down, but GitHub disables scheduled workflows after 60 days without repository activity, so also set up the dead-man checks below. |
| **Dead-man checks** (optional: `HEALTHCHECK_PING_URL`, `BACKUP_HEALTHCHECK_URL`) | The external service's e-mail/app | Every pipeline run and every backup pings (`/fail` on failure); the service alerts when pings stop: server down, scheduler stuck, backups not running ([DEPLOYMENT.md](DEPLOYMENT.md#8-verify)). |
| **Alert webhook** (from the scheduler) | Slack / Discord / ntfy / generic JSON | Run failed, all sources down, source auto-disabled, LLM budget exhausted, LLM fatal error, circuit breaker open, data-quality failures, abnormal article volume. Deduplicated per key for 6 h; every alert (including suppressed ones) is in `ops.alert_events`. |
| `GET /api/v1/status` (public) | Browser / curl / the dashboard's Status page | `ok` / `degraded` / `stale`, last run, scheduler heartbeat, backlog, per-source health. `degraded`: the last run was not `succeeded`, a source failed `SOURCE_FAILURE_PARTIAL_THRESHOLD` (3) fetches in a row, or a source is auto-disabled |
| `GET /health/ready` | Caddy, deploy.sh | DB reachable and migration revision (the uptime monitor reads `/health` and the status instead, so it never wakes a scale-to-zero database: ADR-037) |
| Docker healthchecks | `dc ps` | `db` (pg_isready), `api` (/health), `scheduler` (heartbeat ≤ 5 min old). Compose marks an unhealthy container but **does not restart it**, which is why the external monitor exists. |
| Logs | `dc logs -f --tail 200 scheduler api` | JSON lines with `run_id` (pipeline) and `request_id` (API) for correlation |
| Metrics | `/metrics`, internal only (404 through Caddy) | `gjurme_http_requests_total`, `gjurme_http_request_duration_seconds`, `gjurme_http_rate_limited_total`, `gjurme_pipeline_last_run_status`, `gjurme_pipeline_last_success_timestamp_seconds`, `gjurme_enrichment_backlog`, `gjurme_llm_cost_today_usd`, `gjurme_llm_daily_budget_usd`, `gjurme_source_active`, `gjurme_source_consecutive_failures`, `gjurme_metrics_db_up`. No Prometheus server is part of V1; the endpoint is ready for one on the internal network. |
| Slow queries | `dc logs db` | PostgreSQL logs every statement slower than 500 ms |

### Run status

A run ends `succeeded`, `partial` or `failed`. **`partial`** means a part of the work needs a look: a source failed `SOURCE_FAILURE_PARTIAL_THRESHOLD` (default 3) fetches in a row (`stats.ingest.sources_failing`), every source failed, most sources failed at once (an outage on this side), or a model stopped (fatal error or circuit breaker, also the fallback model's). A source that fails once or twice and is back on the next run, and an auto-disabled source probed again (every 6 h) that still fails, leave the run `succeeded`: they are in `stats.ingest.per_source`, and the second was alerted when it was disabled. **`failed`** is a stage that crashed.

On the free path, the *Free hosting* run's page shows each quality warning as an annotation that says what and where (`source_freshness_6h: not collected: gazeta-express auto-disabled (http_error: HTTP 403; last success …)`); the job fails only for a `failed` run.

### Daily glance (2 minutes)

```bash
curl -fsS https://$DOMAIN/api/v1/status | jq '{status, minutes_since_success, articles_last_24h, enrichment_backlog}'
admin runs | jq '.[0:5][] | {id, status, started_at, duration_ms}'
admin costs | jq '.today'
admin quality | jq '.[] | select(.status != "pass")'
admin alerts | jq '.[0:5]'
```

## Alerts and what to do

| Alert key | Severity | Meaning | Action |
|---|---|---|---|
| `pipeline_failed` | critical | A run ended `failed` (an exception outside the per-source isolation) | `admin runs/<id>` for the error and stage errors; `dc logs scheduler`. Fix, then [trigger a run](#trigger-a-run-now). |
| `all_sources_down` | critical | 0 of N feeds fetched | Usually the server's network or DNS: `dc exec scheduler python -c "import urllib.request;print(urllib.request.urlopen('https://telegrafi.com/feed/',timeout=10).status)"`. If only this server is blocked, check the provider's status page. |
| `source_auto_disabled:<slug>` | warning | 20 consecutive failures | [Source failing](#a-source-is-failing) |
| `llm_budget_exhausted:<date>` | warning | Daily LLM budget reached; the rest waits for tomorrow | Expected on busy days. If it happens daily: raise `LLM_DAILY_BUDGET_USD`, lower volume, or switch model ([AI_ENRICHMENT.md](AI_ENRICHMENT.md#cost-controls)). |
| `llm_fatal_error` | critical | Auth or permission error, or unknown model | Check `ANTHROPIC_API_KEY` (revoked? out of credit?) and `LLM_MODEL`. Nothing was consumed; fix `.env`, `dc up -d scheduler`. |
| `llm_circuit_open` | critical | 5 consecutive LLM failures in a run | `admin failures` for the errors. Timeouts or 5xx usually mean an Anthropic incident (check status.anthropic.com); the next run retries automatically. |
| `llm_fallback_fatal_error`, `llm_fallback_circuit_open` | critical | The second model (`LLM_FALLBACK_*`) has a bad key or unknown model, or failed 5 times in a row, after the first model's quota ran out. The run ends `partial`; the keyword rules take what no model analysed | Check `LLM_FALLBACK_API_KEY` and `LLM_FALLBACK_MODEL` (free tiers retire models); the run's log names the error. |
| `dq:<check>` | warning | A data-quality check failed (or volume anomaly or database size warned). The message ends with the check's summary: what and where | See the check table below. |

## Data-quality checks

Run after every pipeline run (and on demand: `gj quality`). Results are in `ops.data_quality_results` and at `admin quality`; a check that does not pass says in one line what and where (the run's log, its annotations, the alert).

A check warns only about something to act on. Expected limits are recorded in its details, not raised: a free model's used-up daily quota (429), articles queued again on purpose for a better analysis (`reanalyse`), a feed that is all new because nothing fetched it for hours.

| Check | Window | Warn / fail at | Likely cause when it fires |
|---|---|---|---|
| `raw_rejection_rate_24h` | 24 h | > 10% / > 30% | A feed changed format (missing links/dates) → `admin failures` |
| `duplicate_rate_24h` | 24 h | > 95% (info) | A feed republishing old items |
| `estimated_publication_dates_24h` | 24 h | > 20% | A feed dropped or broke its dates |
| `enrichment_backlog_6h` | articles with **no** analysis > 6 h after arriving (pending, or failed with attempts left) | > 200 / > 1000 | Enrichment paused or crashing, budget too small with no rules fallback, LLM failing. Articles that keep an analysis while queued for a better one (`enrich-requeue`, the workflow's *reanalyse*, a changed title) are not counted: `details.awaiting_better_analysis` |
| `enrichment_failure_rate_24h` | model calls in 24 h, from 20 answered calls (below, recorded only) | > 10% / > 30% (critical) | LLM incident (5xx, timeouts), bad key, schema problem: `details.failed_by` names model and error kind. A used-up quota (429) is not counted (`details.rate_limited`), nor are the keyword rules' results |
| `rule_based_share_24h` | analysed in 24 h, when a model is configured (≥ 20 articles) | > 50% / > 90% by the keyword rules | The models' free quotas do not cover the volume, or a model stopped (key, retired model). Above 90% it alerts. With `LLM_PROVIDER=fake` the share is only recorded |
| `enrichment_consistency` | all | any (critical) | `succeeded` article without a current enrichment, or the reverse (a bug) |
| `story_backlog_2h` | unclustered > 2 h after it could be clustered (analysed, or `STORY_ENRICHMENT_WAIT_MINUTES` passed) | > 50 / > 500 | CLUSTER stage failing or skipped (`gjurme cluster` runs it alone) |
| `malformed_entities` | all | any | Empty or markup-like entity names (prompt or repair regression) |
| `ungrounded_entity_rate_24h` | 24 h | > 15% | The model is inventing entities: review the prompt or model |
| `source_freshness_6h` | sources | any stale or auto-disabled / all stale or none active (critical) | A source this collects nothing from: no successful fetch in 6 h, or auto-disabled after 20 failures in a row (retried every 6 h, re-enabled when it works). The summary names each with its last error and last success. It needs a decision: [Source failing](#a-source-is-failing); `enabled: false` in sources.yaml ends the warning |
| `feed_overflow_24h` | 24 h | any (warning) | A fetch, one run after the previous one (≤ 1.5 × `SCHEDULER_INTERVAL_MINUTES`), in which every item (≥ 5) was new, also on the next pages ingestion then reads (`?paged=2`, `?paged=3`), or the feed has no next page: the outlet published more between two runs than its feed lists, so items were missed. The summary names the sources and how often; the *Source validation* report's *Page 2* column says whether a feed has a next page. Such a source is read a second time at the end of each run (`INGEST_SECOND_READ`, on by default, from `INGEST_SECOND_READ_AFTER_MINUTES` = 3 after the run fetched it; the run's `stats.second_read`), which leaves less time for the next overflow; if it still overflows, ask the outlet for a longer feed. A feed all new after a gap (source failing or disabled, runs missed) is only counted, in `details.after_gap` |
| `article_volume_anomaly` | 24 h vs 14-day baseline | \|z\| > 3, or 0 articles with a baseline ≥ 10 | Sources silently broken, or a real news surge |
| `foreign_domain_links_24h` | 24 h | > 5% (info) | Feed links pointing off-site (syndication, tracking redirects) |
| `low_confidence_rate_24h` | 24 h | > 30% (info) | Unusual content mix, or the model struggling |
| `database_size` | now | ≥ 80% / ≥ 95% of `DB_SIZE_LIMIT_MB` (critical; the warning already alerts). Without a limit it only records the size | A capped free database filling up: shorten `RETENTION_EXCERPT_DAYS` / `RETENTION_RAW_PAYLOAD_DAYS`, upgrade the plan, or move to a server |

## Runbooks

### Pipeline stale
1. `dc ps`: is `scheduler` running and healthy?
2. `dc logs --tail 200 scheduler`: look for the last `run finished` / exceptions.
3. `admin runs`: a run stuck in `running` for a long time? The next run marks it `abandoned` automatically once its lock is gone.
4. Restart: `dc restart scheduler`. It finishes a run in progress (10-minute grace) before stopping.
5. Confirm: `/api/v1/status` returns to `ok` after the next run (≤ 15 min), or [trigger a run](#trigger-a-run-now).

### Trigger a run now
```bash
admin pipeline/run -X POST          # picked up by the scheduler within ~20 s; never runs inside the API
gj run --stages ingest,process      # or directly, for specific stages (the advisory lock prevents overlap)
```

### A source is failing
1. `curl -fsS https://$DOMAIN/api/v1/status | jq '.sources[] | select(.consecutive_failures > 0)'`
2. Validate it the same way as when it was added: `gj sources validate --slug <slug>` (without a server: the *Source validation* workflow, which runs every Monday and on every change to `sources/`). The report shows HTTP status, robots.txt verdict, format and fields, and any autodiscovered new feed URL.
3. If the feed moved, update `feed_url` in `sources.yaml`, commit, deploy (the migrate step syncs sources). An auto-disabled source is enabled again by the new URL; one you disabled yourself needs `gj sources enable <slug>`.
4. If the publisher now blocks automated access (403) or robots.txt disallows it, **leave it disabled**. Do not circumvent. Set `enabled: false` with a note in `sources.yaml`: that ends the 6-hourly probes and the `source_freshness_6h` warning.
5. Manual control: `gj sources disable <slug> --reason "..."` / `gj sources enable <slug>` (or the admin endpoints).

### Stop all LLM spending now
```bash
admin enrichment/pause -X POST -H 'Content-Type: application/json' -d '{"reason":"cost review"}'
admin enrichment/resume -X POST
```
It takes effect from the next enrichment stage (≤ 15 min); a batch already running finishes. For an immediate hard stop, also `dc stop scheduler` (ingestion stops too), or remove `ANTHROPIC_API_KEY` from `.env` and `dc up -d scheduler`.

### Takedown request
A publisher or person asks for an article to be removed:
```bash
admin articles/<id>/hide -X POST -H 'Content-Type: application/json' -d '{"reason":"takedown request <ref>"}'
```
The article disappears from every public endpoint immediately (the API drops its cached responses). A browser that loaded a page just before may keep showing it for up to 3 minutes (`Cache-Control: max-age=60, stale-while-revalidate=120`). The row is kept (hidden) for the audit trail. Undo with `.../unhide`. If a publisher asks to stop being monitored altogether: `gj sources disable <slug> --reason "publisher request"`, and set `enabled: false` with a note in `sources.yaml`.

### Reprocess after a prompt or model change
Bump `PROMPT_VERSION`, deploy, then `gj enrich-requeue --older-than-version <old>`. The scheduler works through the queue within the daily budget. See [AI_ENRICHMENT.md](AI_ENRICHMENT.md#versioning-and-reprocessing).

### A safety copy before maintenance

On Neon, make a branch: *Branches → Create branch*, from the main branch as it is now. It takes seconds, holds the whole database and sends nothing over the network. To go back within 6 hours (the history the free plan keeps), the main branch's *Backup & Restore* page restores it to a time before the change. Later than that, put the copy's connection string in `DATABASE_URL` (GitHub and Vercel). Delete the copy once the change looks right: what changes on the main branch while it exists counts towards the storage limit.

The workflow's *task: backup* also works, but `pg_dump` receives the whole database (≈ 0.4 GB in December 2026) out of the free plan's 5 GB a month ([ADR-038](DECISIONS.md#adr-038-stay-inside-neons-monthly-transfer)). On a server, `dc run --rm backup sh /scripts/backup.sh` costs nothing.

### The free database stopped ("exceeded the quota")

Neon stops the database when a month's compute (100 CU-hours) or transfer (5 GB) is used up. The API answers 503 `database_unavailable`, readers see a notice in place of the news ([ADR-039](DECISIONS.md#adr-039-say-that-the-database-is-down)), and every pipeline run fails until the period ends; nothing is lost, and the news of those days that is still in the outlets' feeds is read afterwards.

1. Neon → *Usage*: which limit was reached, and when the period ends.
2. Then one of:
   - **Launch for a short while:** *Billing → Change plan → Launch* (in Vercel instead, if Vercel manages the Neon account). The database starts again at once, and only use is billed. Changing back to *Free* starts the free month's compute and transfer anew ([Neon plans](https://neon.com/docs/introduction/plans)). Remove the cause first, or it runs out again.
   - **Wait** for the new period ($0).
   - **A new project** in AWS us-east-1 with the newest backup restored into it ($0, but the news since that backup is missing), then the new `DATABASE_URL` in GitHub and Vercel. A stopped database cannot be dumped.
3. See that *Actions → Neon usage* is set up ([DEPLOYMENT.md](DEPLOYMENT.md#limits-and-what-to-watch)): it warns days before the limit.

### Readers see "today's share is used up"

The readers' budget for the free database ([ADR-043](DECISIONS.md#adr-043-one-budget-for-all-readers)) is empty: a flood, a crawler, or more readers than the free plan carries. The front page still works, and every page opens during each pipeline run and 2 minutes after it. Search engines are turned away first, at half of the savings, with a 503 that asks them to come back: Search Console may show some of these. The API logs `reader budget used up` once an hour.

```sql
SELECT round((value->>'bytes')::numeric / 1048576) AS mb_left,
       round((value->>'awake')::numeric / 60) AS minutes_awake_left, updated_at
FROM ops.settings WHERE key = 'reader_budget';
```

- **One afternoon is worth more than the limit:** `DELETE FROM ops.settings WHERE key = 'reader_budget';` starts it full again (240 MB and three days' minutes). Look at Neon → *Usage* first.
- **It happens on ordinary days:** the site has outgrown the free plan's compute. Raising `PLAN_AWAKE_MINUTES_PER_DAY` above 720 risks the whole month; the ways out are in the ADR.
- **An attack:** add the firewall rule in [DEPLOYMENT.md](DEPLOYMENT.md#limits-and-what-to-watch).

### "The front page was not renewed"

A warning on a *Free hosting* run. Nothing is broken: the front page is made when a reader opens it, which wakes the free database and costs the readers' budget a few minutes ([ADR-044](DECISIONS.md#adr-044-make-the-front-page-once-per-run-while-the-database-is-awake)). The message says why: `HTTP 503` (the site is down or the budget is used up), `copies from before` (normal for a run started by hand soon after another), `no X-Front-Page header` (the site still runs an older version, or `PUBLIC_URL` is another site).

To see that new function instances find the shared copies, ask after a quiet quarter of an hour; `from=shared` is the answer hoped for:

```bash
curl -s -o /dev/null -D - "https://gjurm.vercel.app/api/v1/status?run=$(date +%s)" | grep -i x-front-page
```

### Clean up entities (outlets' own names, case forms)

The entity pages count a person or place once only when its case forms are one entity (*Kosova / Kosovës / Kosovën*, *Thaçi / Thaçit*) and an outlet's own name is not an entity of its own articles (Reporteri.net's "Gazeta Online Reporteri"; outlets' other names go in `aliases` in `sources.yaml`). New analyses do both (`enrichment/entities.py`); what was stored before needs one cleanup:

1. Make [a safety copy](#a-safety-copy-before-maintenance) (the merge cannot be undone except from one).
2. *task: entities-report*: lists what would change and changes nothing: `self_references` (an outlet's own name on its own articles), `not_persons_largest` (stored "persons" with "i", "e", "të" and what each becomes: a place, an organisation, or `null` = deleted) and `largest_merges` (case forms of one person or place). Read them: organisations are never merged; persons and places only when every word but the last is the same and the last words differ by a case ending. The merges are counted before the not-persons are moved, so the applied run merges a few more.
3. *task: entities-merge*: the same, applied. Running it again finds nothing.

On a server: `gjurme entities-cleanup` (report) and `gjurme entities-cleanup --apply`. Both hold the pipeline lock.

### Fold edited headlines stored twice

An outlet that edits a headline after publishing sometimes lists the edit as a new feed entry (KOHA's "skandaloze / skandaloz / skandal"). New ones are folded as they arrive (dedup layer L3b, [ADR-034](DECISIONS.md#adr-034-one-outlets-edited-headline-is-a-revision-not-a-new-article-dedup-layer-l3b)); those stored before need one run:

1. *Actions → Free hosting → Run workflow → task: revisions-report*: lists the revisions it would fold (`by_source`, `examples`: the headline kept and its edit) and changes nothing.
2. *task: revisions-fold*: the same, applied. Each edit becomes a hidden row (`hidden_reason` "duplicate: same outlet, edited headline (L3b)") with `duplicate_of_id` pointing at the article shown, which takes the newest headline. Nothing is deleted; one edit can be shown again with the admin API's `unhide`. Running it again finds nothing.

On a server: `gjurme dedup-revisions --days 60` (report) and `--apply`. Both hold the pipeline lock.

### Changed topic rules

After a deployment that changes the keyword rules' topics (`RULES_VERSION` in `enrichment/topic_rules.py`, [ADR-046](DECISIONS.md#adr-046-topics-from-evidence-or-none)), only new articles get the new topics. The stored ones need one run, or the topic pages stay mixed for weeks and the trends show a jump on that day:

1. *Actions → Free hosting → Run workflow → task: topics-report*: how many articles of the last 35 days would move, between which topics (`moves`), with 60 headlines; it changes nothing.
2. *task: topics-relabel*: the same, applied, and the topic of their stories with it. Articles a model analysed are never touched. Running it again finds nothing. It cannot be undone except by going back to the earlier rules and running it once more, but `core.enrichments.output` keeps each article's earlier topic.

On a server: `gjurme topics-relabel` (report) and `--apply`. Both hold the pipeline lock.

### Check or retune story clustering
**Measure first.** `gj stories-eval` (in `backend/`, no database needed) scores the clustering on the hand-labelled live news in `tests/fixtures/stories/`: precision (pairs of articles in one story that report one event) and recall (pairs of one event that share a story), with the worst pairs listed. Try a value before setting it, e.g. `gj stories-eval --pair-threshold 0.9`; how to add a sample from the live feeds is in [TESTING.md](TESTING.md#story-clustering-against-labelled-news). `gj stories-review --hours 48` lists the multi-outlet stories, the weakest member of each story (possible wrong merges) and the closest near misses (possible missed merges) on a running database; the *Source validation* workflow publishes it for the live feeds.

**Settings** (`.env` on a server; repository variables of the same name on the free path, which `free-hosting.yml` passes on):

| Setting | Default | What it does |
|---|---|---|
| `STORY_PAIR_THRESHOLD` | 0.85 | how likely two single articles must report the same event (0 to 1) to form a story |
| `STORY_GROUP_THRESHOLD` | 0.5 | the average over all article pairs that two groups need to join, from four pairs on (in between for two and three) |
| `STORY_IDF_POWER` | 0.5 | IDF weights raised to this power; below 1 narrows the gap between rare and common words (1 = plain TF-IDF) |
| `STORY_ENRICHMENT_WAIT_MINUTES` | 360 | how long an article waits for its analysis before it is clustered without one |

Lower thresholds merge more. Each run groups the last 48 hours again, so new values reach those stories with the next run; to re-cluster older days, `gj cluster --rebuild-days 3` (story ids in that period change, so shared story links break; on the free path run it from a computer with `DATABASE_URL` set to the Neon database). Merges during normal runs keep links working: a merged story's URL opens the story it joined. An article joins a story only once its analysis is done, or after `STORY_ENRICHMENT_WAIT_MINUTES` without one, so while enrichment is paused or out of budget new articles reach stories with that delay. In the run's stats `articles_moved` counts reports that changed their story; a few a run is normal. See [ADR-047](DECISIONS.md#adr-047-group-by-how-well-all-reports-match-and-look-again-for-two-days).

### Rate an outlet
Edit `bias`, `factuality`, `ownership`, `owner` and `ratings_note` in `sources.yaml` ([SOURCES.md](SOURCES.md#ratings)), commit and deploy; the `migrate` step syncs them. Ratings apply to every story at once (coverage is computed at query time).

### Deploy and rollback
- Normal path: merge to the default branch; CI deploys (tests → images → Trivy → deploy with health check and automatic rollback).
- Manual: `./deploy.sh <full-sha>`; rollback: `./deploy.sh --rollback` (previous) or `./deploy.sh <sha>`.
- `.deploy-state/current` and `.deploy-state/previous` hold the last two healthy tags; `.deploy-state/running` the tag whose containers are up (also after a failed first deploy).
- **Migrations are expand/contract.** A release may add columns, tables, indexes and triggers that the previous release tolerates. Drops and renames wait for a later release. Therefore an application rollback never needs `alembic downgrade`. If a migration itself fails, `deploy.sh` aborts before replacing any container.

### Backups
Nightly `pg_dump -Fc` at `BACKUP_HOUR_UTC` (02:00), 7 daily + 4 weekly kept in `/opt/gjurme/backups`. Every Sunday the newest dump is restored into a scratch database and compared with the live one.

```bash
cat backups/status.json                                    # last backup result
ls -lh backups/daily backups/weekly
dc run --rm backup sh /scripts/backup.sh                   # backup now
dc run --rm backup sh /scripts/verify-restore.sh           # restore test now
```

A failed backup or restore test posts to `ALERT_WEBHOOK_URL`.

### Disaster recovery (restore over the live database)
```bash
dc stop api scheduler
dc run --rm -e CONFIRM=yes backup sh /scripts/restore.sh /backups/daily/gjurme-<stamp>.dump
dc up -d
curl -fsS https://$DOMAIN/api/v1/status | jq .status
```
`restore.sh` refuses to run without `CONFIRM=yes` and verifies the dump's table of contents first. New server: bootstrap it ([DEPLOYMENT.md](DEPLOYMENT.md)), copy `.env` and a dump (from off-site storage), `./deploy.sh <sha>`, then restore as above. The recovery point is the last nightly dump; feeds usually still hold the last ~10–30 items per source, so the next runs backfill part of the gap.

### Rotate secrets
| Secret | How | Downtime |
|---|---|---|
| `ADMIN_API_TOKEN` | new value in `.env` (`openssl rand -base64 36`) → `dc up -d api` | none |
| `ANTHROPIC_API_KEY` | create a new key in the Anthropic console, update `.env`, `dc up -d scheduler`, revoke the old key | none |
| `POSTGRES_PASSWORD` | `dc exec db psql -U gjurme -c "ALTER USER gjurme PASSWORD '<new>'"`, update `.env`, `dc up -d` | seconds |
| `ALERT_WEBHOOK_URL` | regenerate at the provider, update `.env`, `dc up -d scheduler backup`, `gj alert-test` | none |
| Deploy SSH key | new key pair; add the public key to `authorized_keys`, update `DEPLOY_SSH_KEY`, remove the old public key | none |

If a secret may have leaked, rotate first and investigate second. The token comparisons are constant-time, and secrets never appear in logs (`SecretStr`).

### Disk is filling up
`df -h; docker system df`. Usual suspects: backups (retention is by count, so check the dump size trend), Docker images (deploy.sh prunes images older than 7 days), container logs (capped at 5 × 10 MB per container). Database growth: `dc exec db psql -U gjurme -c "SELECT pg_size_pretty(pg_database_size('gjurme'))"`. Retention runs daily and purges raw payloads, excerpts, old feed entries, superseded analyses and old history ([DATA_MODEL.md](DATA_MODEL.md#retention)); `gj retention` shows what it would purge and `gj db-usage` which tables and indexes are large (on free hosting: *Actions → Free hosting → task: db-usage*).

### Scale up
In order: a bigger VPS (vertical scaling covers this product for a long time), a higher `ENRICH_CONCURRENCY` / budget, more uvicorn workers. At 365k articles the 30-day pages take at most ~0.25 s uncached; year-long source pages take 2–4 s ([TESTING.md](TESTING.md#performance)). Responses are cached for 2 minutes, and at most `API_MAX_CONCURRENT_COMPUTATIONS` uncached responses are computed at once.

## Releases and versioning

- Versions follow SemVer; the image tag is the git SHA, and release tags `vX.Y.Z` also publish `X.Y.Z` image tags.
- `CHANGELOG.md` (Keep a Changelog format) is updated in the same change as the code.
- To release: update `CHANGELOG.md`, `git tag -a v1.0.0 -m "…"`, `git push --tags`. CI builds and publishes the versioned images; deploying stays on the default branch's SHA.
- The running version is visible at `/api/v1/status` (`version`).
