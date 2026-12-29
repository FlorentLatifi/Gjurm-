# GJURMË

**See every side of the Albanian-language news.** GJURMË (*"trace, footprint"*) reads Kosovo, Albanian and North Macedonian news feeds every 15–30 minutes and, like [Ground News](https://ground.news/), groups the articles that report the same event into **stories**: for each story you see which outlets covered it, how their coverage splits by perspective, region, ownership and factuality, who reported it first, and how each outlet headlined it. **Blindspots** show what one side, or one country's media, barely covered, and **My news bias** shows the balance of your own reading. Underneath, a language model (or keyword rules at $0) classifies every article — topic, tone, people, organizations, places, a one-line summary — for a dashboard of what dominates coverage and who is suddenly in the news.

> **Status:** V1 is complete and tested (CI on GitHub: lint, strict types, 945 backend tests including integration tests on PostgreSQL, 136 frontend tests, 136 end-to-end browser tests, bundle budgets, security scans). **The site at [gjurm.vercel.app](https://gjurm.vercel.app) is paused:** on 20 December 2026 its free database used up its monthly quota and was stopped for the rest of the month ([ADR-038](docs/DECISIONS.md#adr-038-stay-inside-neons-monthly-transfer)). When it is up, it collects the news every 30 minutes. It runs for **$0** **without a server**, on Vercel + Neon + GitHub Actions, with no card needed ([ADR-027](docs/DECISIONS.md#adr-027-a-0-path-without-a-server-vercel--neon--github-actions)); it can also run on an Oracle Cloud Always Free ARM server with a free subdomain. The site analyses articles with Google Gemini's [free tier](docs/AI_ENRICHMENT.md#free-models). When its quota runs out, Groq's free tier takes over, then keyword rules, and the site says when the rules did the work ([DEPLOYMENT.md](docs/DEPLOYMENT.md), [LAUNCH_CHECKLIST.md](docs/LAUNCH_CHECKLIST.md)).

## What it does

- **Stories, as on Ground News.** The home page lists the news as stories, most covered first; one event may not fill it ([ADR-041](docs/DECISIONS.md#adr-041-one-event-may-not-fill-the-front-page)). Each story has a coverage bar (left · center · right · unrated, or by region, ownership, factuality), the outlets that covered it and who was first. The story page puts every outlet's headline side by side, linked to the original, with a timeline and related stories ([ADR-020](docs/DECISIONS.md#adr-020-stories-by-tf-idf-clustering-with-name-guards-no-embeddings), [ADR-042](docs/DECISIONS.md#adr-042-related-stories-share-telling-words-not-names)).
- **Blindspot.** Stories that left- or right-leaning outlets barely covered, and stories about a country whose own outlets did not report them. Shown only where at least 3 outlets of that side or country are followed, with their number: today that is Kosovo and Albania, not yet left or right.
- **Source profiles.** Each outlet's ratings and their basis, ownership, how much of the news it covers, how often it reports first, its exclusives and which outlets cover the same stories. Perspective and factuality ratings are editorial and documented in `sources.yaml`; every enabled outlet has a perspective rating, and factuality stays *unrated* where no public record supports one ([RATINGS.md](docs/RATINGS.md), [ADR-021](docs/DECISIONS.md#adr-021-outlet-ratings-are-editorial-declared-with-their-basis-unrated-by-default), [how to rate](docs/SOURCES.md#ratings)).
- **My news bias.** The balance of the outlets you read here, kept only in your browser ([ADR-022](docs/DECISIONS.md#adr-022-my-news-bias-without-accounts)).
- **Made to be shared.** A story link shows its own headline and who covered it in WhatsApp, Facebook, X or Telegram, and `?lens=` keeps the chosen split ([ADR-025](docs/DECISIONS.md#adr-025-story-link-previews-for-crawlers-only)).

- **Ingests** RSS feeds and news sitemaps from 21 verified outlets in Kosovo, Albania and North Macedonia (Telegrafi, KOHA, Klan Kosova, KosovaPress, Kallxo, Radio Evropa e Lirë, Reporteri, Zëri, Dukagjini, Lajmi.net, Sinjali, Hibrid.info, Ekonomia Online, A2 CNN, Euronews Albania, BalkanWeb, RTSH, ATA, Reporter.al, Faktoje.al, Portalb) politely: robots.txt, conditional GET, per-source isolation, auto-disable on repeated failure.
- **Cleans and deduplicates** in four layers: feed entry, canonical URL, same-source headline, and cross-outlet near-verbatim copies.
- **Enriches** each headline and excerpt with a language model (on the live site Gemini's free tier, then Groq's, then keyword rules; Claude is also supported), using structured JSON output that is validated, repaired, and checked against the source text so the model cannot invent names. It runs under a hard daily budget with a kill switch. **Measured** on hand-labelled live news with `gjurme enrich-eval` ([results](docs/AI_ENRICHMENT.md#measured-quality), preliminary: 20 of 150 articles labelled): the live site's free model, Gemini, puts 60 % of articles in the right one of 19 topics and gets the tone of 70 %; the keyword rules 25 % and 60 %; every model answered valid JSON, and the small local models' invented names (in 10–16 % of articles) were all dropped by the grounding check. CI fails when a change lowers these scores.
- **Clusters** articles from different outlets into stories: every pair of articles gets a score, how likely both report the same event, from their words, word parts, names and time (weights fitted on labelled news); a story grows by the average over all its pairs and is checked again for 48 h ([ADR-047](docs/DECISIONS.md#adr-047-group-by-how-well-all-reports-match-and-look-again-for-two-days)). On two unseen days 97 % of the stories with several outlets held one event only, and a third of the events were spread over more than one story (`gjurme stories-eval`; labelled by the coding assistant).
- **Analyses:** volume with a moving average, topic momentum, entity spikes (z-scores), tone shifts, co-occurrence, source profiles, first reports, blindspots. Every method is stated next to the chart.
- **Serves** a typed FastAPI (OpenAPI docs) and an accessible, fast React site: Stories, Story, Blindspot, My news bias, Source profiles, Dashboard, Trends, Topics, Entities, Sources, Articles, About/Methodology, Status. Its architecture and every performance trade-off are measured and documented ([frontend_system.md](docs/architecture/frontend_system.md)).
- **Operates itself:** scheduler with overlap protection, 16 data-quality checks per run, webhook alerts, an external uptime monitor, nightly backups with weekly restore tests, and deploy with automatic rollback.

It stores metadata and its own analysis only. It never republishes article text, and every item links to the original ([why](docs/DECISIONS.md#adr-003-store-metadata-and-derived-data-only)).

## Architecture

```mermaid
flowchart LR
    FEEDS[(RSS feeds)] --> ING[ingest] --> RAW[(raw)] --> PROC[process + dedup] --> CORE[(core)]
    CORE --> ENR[enrich<br/>AI model · budget · validation] --> CORE
    CORE --> CLU[cluster<br/>stories] --> CORE
    CORE --> DQ[quality checks + alerts] --> OPS[(ops)]
    CORE --> API[FastAPI] --> WEB[React dashboard<br/>via Caddy · HTTPS]
```

A modular monolith: one Python package, one image running as `api` and `scheduler`, and one PostgreSQL database with `raw` / `core` / `ops` schemas. It runs on one VPS with Docker Compose, or without a server on Vercel + Neon + GitHub Actions, as the live site does ([ADR-027](docs/DECISIONS.md#adr-027-a-0-path-without-a-server-vercel--neon--github-actions)). No queue, orchestrator or microservices, because the problem doesn't need them ([ARCHITECTURE.md](docs/ARCHITECTURE.md), [DECISIONS.md](docs/DECISIONS.md)).

| Layer | Stack |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Alembic, psycopg 3, feedparser, httpx, Pydantic 2, Typer, Anthropic SDK |
| Data | PostgreSQL 16 (`pg_trgm`) |
| Frontend | React 19, TypeScript, Vite, TanStack Query, Zustand, React Router, Recharts; headlines in a subset of Source Serif 4, the interface in the system font |
| Ops | Docker (non-root, read-only), Caddy, GitHub Actions (CI, Trivy, gitleaks, deploy), Prometheus metrics |

## Quick start (demo data, no API key)

```bash
docker compose --profile demo up --build
# open http://localhost:8080
```

This builds the images, migrates the database, seeds 45 days of **fictional** demo news (clearly labelled in the UI) — including events several fictional outlets cover with differently worded headlines, and fictional outlet ratings — through the real pipeline with the zero-cost heuristic enricher, and serves the site. For the live pipeline against real feeds, copy `.env.example` to `.env` and run `docker compose up --build`. The heuristic enricher is the default; set `LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY` for Claude, or `LLM_PROVIDER=openai_compatible` for a free local or hosted model.

## Ask GJURMË from Claude (MCP)

GJURMË is also a read-only [MCP](https://modelcontextprotocol.io) server, so an AI client such as Claude Code can answer from its data how the outlets covered a story. Four tools: `search_stories`, `get_story` (every outlet's headline, grouped by the outlet's country, with its perspective rating), `get_blindspots` and `get_outlet_profile`. The server reads only the public API through the site's CDN, holds no database credentials, and cannot see anything a reader cannot ([`mcp_server.py`](backend/src/gjurme/mcp_server.py)).

Connect it without cloning anything (needs [uv](https://docs.astral.sh/uv/)):

```bash
claude mcp add gjurme -- uvx --from "gjurme[mcp] @ git+https://github.com/FlorentLatifi/Gjurm-.git#subdirectory=backend" gjurme-mcp
```

`claude mcp list` should then show `gjurme: … ✓ Connected`. In another client, run the same `uvx` command over stdio; `GJURME_API_URL` points it at another instance (default `https://gjurm.vercel.app`). From a checkout: `cd backend && uv sync --extra mcp && uv run gjurme-mcp`.

**An example**, with the tools' real answers of 16 Dec 2026:

> **You:** Si e mbuluan mediat e Kosovës dhe të Shqipërisë lajmin për Ramën në Bruksel këtë javë?
>
> *Claude calls* `search_stories(query="Bruksel", days=7, min_outlets=4)` → 11 stories; the most covered, story 44099, *"Rama në Bruksel, Shqipëria mbyll negociatat për dy kapituj të tjerë me BE-në"*: 14 outlets, 8 from Kosovo and 6 from Albania. *Then* `get_story(story_id=44099)` → 54 headlines grouped by country.
>
> **Claude:** Të dyja vendet e raportuan, por ndryshe. **Në Shqipëri** e nisi A2 CNN në 06:13 (*"Sot konferenca e 11-të ndërqeveritare Shqipëri-BE…"*), dhe 6 media botuan 41 artikuj gjatë ditës: agjencia shtetërore ATA (center) dhe transmetuesi publik RTSH (lean left) ndoqën çdo deklaratë të Ramës, Marta Kos-it dhe Hoxhës; BalkanWeb (lean right) e Euronews Albania (lean left) i dhanë të njëjtat fakte; i vetmi kënd kritik ishte i Reporter.al: *"Rama mbron në Bruksel zgjerimin e hetimit për protestat te media dhe shoqëria civile"*. **Në Kosovë** lajmi erdhi një orë më vonë (Telegrafi, 07:14) dhe 8 media, të gjitha të vlerësuara center, botuan 13 artikuj, kryesisht mbylljen e dy kapitujve dhe citatin e Ramës *"Do ta marrim Evropën"*; asnjë s'e mori pyetjen e hetimit. Toni: kryesisht neutral (40 nga 54), 13 pozitivë, 1 negativ. Faqja: https://gjurm.vercel.app/stories/44099
>
> *(Perspektiva është vlerësim editorial i medies, jo i artikullit; toni dhe emrat janë të gjeneruar nga makina.)*

## Development

```bash
# backend (needs PostgreSQL 16)
cd backend
uv sync
export DATABASE_URL=postgresql+psycopg://gjurme:gjurme@localhost:5432/gjurme
uv run gjurme db upgrade          # migrations + source/topic registry sync
uv run gjurme demo seed --days 30 # or: uv run gjurme run   (live pipeline once)
uv run gjurme api --reload        # http://127.0.0.1:8000/api/docs

# frontend
cd frontend
npm ci
npm run dev                        # http://localhost:5173, proxies /api to :8000
```

Useful commands: `gjurme sources validate`, `gjurme run --stages ingest,process`, `gjurme enrich --limit 20`, `gjurme cluster`, `gjurme stories-review`, `gjurme quality`, `gjurme retention`, `gjurme scheduler`. Tests: [TESTING.md](docs/TESTING.md).

## Repository layout

```
backend/    gjurme package (ingestion, enrichment, stories, analytics, api, pipeline, MCP server), tests, migrations
frontend/   React site (stories, blindspot, dashboard), Vitest + Playwright tests, Caddy config
api/        the API as a Vercel function (free hosting without a server; vercel.json routes it)
deploy/     production compose, deploy/rollback script, backups, server bootstrap
docs/       blueprint, architecture, data model, AI, sources, deployment, operations,
            security, testing, decisions, launch checklist, portfolio
.github/    CI/CD, weekly source validation, uptime monitor, Dependabot
```

## Documentation

| | |
|---|---|
| [BLUEPRINT](docs/BLUEPRINT.md) | The plan: requirements, scope, architecture, roadmap |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Components, pipeline, failure behaviour, API reference |
| [FRONTEND](docs/architecture/frontend_system.md) | Frontend layers, state, performance budgets and design system, with the measurements behind each choice |
| [DATA_MODEL](docs/DATA_MODEL.md) | ERD, DDL, dedup, sample SQL, retention, migrations policy |
| [AI_ENRICHMENT](docs/AI_ENRICHMENT.md) | Prompt, schema, validation, reliability, cost model |
| [SOURCES](docs/SOURCES.md) | Verified sources with evidence; how to add one |
| [DEPLOYMENT](docs/DEPLOYMENT.md) | Hosting, costs, step-by-step deploy |
| [NISJA](docs/NISJA.md) | Launch guide in Albanian: Claude quality test, the free deploy without a server (Vercel + Neon + GitHub), or on Oracle |
| [OPERATIONS](docs/OPERATIONS.md) | Runbook: alerts, checks, incidents, backups, secrets |
| [SECURITY](docs/SECURITY.md) | Threats, controls, accepted risks |
| [TESTING](docs/TESTING.md) | Test strategy, failure tests, performance measurements |
| [DECISIONS](docs/DECISIONS.md) | Architecture decision records |
| [LAUNCH_CHECKLIST](docs/LAUNCH_CHECKLIST.md) | What remains before going public |
| [CHANGELOG](CHANGELOG.md) | Release notes |

## Data and attribution

Headlines and links belong to their publishers; GJURMË links every item to its original. Topic, tone, entity and summary data are machine-generated and can be wrong; story grouping is automatic; outlet ratings are editorial and state their basis. The methodology page explains how every number is produced. Publishers or people who want an item removed can use the contact on the About page ([takedown process](docs/OPERATIONS.md#takedown-request)).

## License

[MIT](LICENSE) © Florent Latifi
