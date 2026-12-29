# Launch checklist

Legend: ✅ done and verified (evidence linked) · 👤 needs the owner (accounts, money, or a judgement call) · ⬜ to do at launch.

## 1. Built and verified

| | Item | Evidence |
|---|---|---|
| ✅ | Pipeline: ingest → process → enrich → cluster → quality → alerts | 300 backend tests incl. 109 against PostgreSQL ([TESTING.md](TESTING.md)) |
| ✅ | Real sources work | [Source validation run](https://github.com/FlorentLatifi/Gjurm-/actions/runs/36046867715): 5 feeds verified, 91 live articles, 0 rejects |
| ✅ | Claude integration (request shape, parsing, errors, cost) | Wire-level tests with the real SDK. Claude's output quality on real articles not evaluated (no key). |
| ✅ | Analysis quality measured (free models and rules) | `gjurme enrich-eval` on hand-labelled live articles, in CI against a baseline ([AI_ENRICHMENT.md](AI_ENRICHMENT.md#measured-quality)). **Preliminary: 20 of 150 labelled**; label the rest with the labelling page, then rewrite the baseline. |
| ✅ | Site works and is accessible | 72 Playwright tests (36 scenarios × desktop and phone) incl. axe-core on every page; 53 component tests |
| ✅ | Stories group the same event across outlets | Two unseen days, 1,229 labelled articles: 97 % of the stories with several outlets hold one event; a third of the events are spread over more than one story ([ADR-047](DECISIONS.md#adr-047-group-by-how-well-all-reports-match-and-look-again-for-two-days)) |
| ✅ | Fast and stable on a slow phone | 1.6 Mbit/s, 150 ms, CPU 4× slower: first story 2.0–2.4 s, LCP ≤ 2.0 s, layout shift 0.002 ([TESTING.md](TESTING.md#frontend-cold-loads-on-a-slow-phone)); bundle budgets enforced in CI |
| ✅ | Survives a deploy with tabs open | A missing code chunk is a 404, the app reloads once and otherwise explains (end-to-end test against Caddy) |
| ✅ | Shared story links preview the story | Crawlers get the story's headline and who covered it; readers get the app (integration and end-to-end tests) |
| ✅ | CI green on GitHub | Backend, frontend, security and E2E jobs ([CI runs](https://github.com/FlorentLatifi/Gjurm-/actions/workflows/ci.yml)) |
| ✅ | Production stack, HTTPS, headers, rollback | Local rehearsal ([DEPLOYMENT.md](DEPLOYMENT.md#rehearsal-what-was-verified-locally)) |
| ✅ | Backups restore | Backup → restore verification (counts match) → disaster-recovery restore, rehearsed |
| ✅ | Performance at one year of data | [TESTING.md#performance](TESTING.md#performance): slowest endpoint ≈ 0.24 s uncached |
| ✅ | Images build and pass Trivy | Caddy rebuilt from source (ADR-017); both images passed and were pushed to GHCR ([run 11](https://github.com/FlorentLatifi/Gjurm-/actions/runs/36059125970)). Multi-arch (amd64 + arm64) builds added for the free Oracle path. |
| ✅ | Free mode is honest | Rule-based analysis is disclosed in `/api/v1/status`, a site banner and every article page (backend and frontend tests) |

## 1a. Launch review, 2026-11-18

An end-to-end review of the live site, its data and its operation before promoting it. Fixed in the code (CHANGELOG, *Fixed (launch review)*); the rows marked 👤 need the owner.

| | Item | Why it matters |
|---|---|---|
| ✅ | `robots.txt` allows `/api/v1/`; API answers carry `X-Robots-Tag: noindex` | The pages read their content from the API: while `/api/` was disallowed, search engines rendered every story without it. |
| 👤 | After the deploy: Google Search Console → *URL inspection* of one story → *Test live URL*: the page must show the headline and outlets; then *Request indexing* and watch *Pages* for a week | Confirms the fix where it counts. |
| ✅ | Status is no longer `degraded` because of an outlet disabled in `sources.yaml` | The yellow pill on every page told every visitor something was broken. |
| ✅ | New analyses keep one entity per person or place and drop an outlet's own name | "Kosovës", "Kosova", "Kosovë" and "Kosovën" were four places; "Gazeta Online Reporteri" the third most-mentioned person. |
| 👤 | *Free hosting → task: backup*, then *entities-report*, read it, then *entities-merge* | Cleans what is already stored ([OPERATIONS.md](OPERATIONS.md#clean-up-entities-outlets-own-names-case-forms)). |
| 👤 | **Neon compute**: open Neon's usage page now. The free plan has 100 CU-hours a month; the pipeline alone keeps the database awake ≈ 11 of every 30 minutes (runs take ≈ 6 minutes), and once readers arrive every cache miss wakes it, so at launch traffic it can stay awake all day (≈ 180 CU-hours at the smallest size). At the cap the compute is suspended until the next month and the site shows nothing. | Decide before promoting: Neon's paid plan, or the server path. |
| 👤 | **Neon storage**: 1 GB per project, writes fail above it. At ≈ 1,900 articles a day the database grows a few hundred MB a month; the `database_size` check warns at 80 %. | Plan the move before it warns. |
| 👤 | **Vercel Hobby is for non-commercial use only.** Ads, sponsorship or a paid tier need Vercel Pro or the server path. | A legal condition of the free host. |
| 👤 | **AI analysis**: 66 % of recent articles were analysed by keyword rules (the free models' quotas), and the site says so on every page. `claude-haiku-5-5` would analyse all of them for ≈ $12 a month; check its quality on 30–50 articles first ([AI_ENRICHMENT.md](AI_ENRICHMENT.md#cost-model)). Free tiers of some providers may use the requests (here: publishers' excerpts) to improve their products; paid tiers generally do not. | Credibility of the topic, tone and names on every page. |
| 👤 | **Who runs GJURMË**: the methodology page rates outlets' political leaning but names no operator, legal entity or funding. A short "who we are, how we are funded, how to correct us" with a named person or organisation. | Trust, and the first question an outlet that disagrees with its rating will ask. |
| 👤 | **Privacy notice** as its own page (what the site stores: nothing server-side about readers; "My news bias" stays in the browser; the host's access logs) and, if you add one, the analytics tool. | Kosovo's and Albania's data protection laws follow the GDPR; the readership includes the EU diaspora. |
| ✅ | **Measure use**: Vercel Web Analytics (cookieless, no personal data; Hobby: 50,000 events a month, collection stops when used up, no charge). Enabled in Vercel → Project → Analytics; the script `/_vercel/insights/script.js` is added to `index.html` only in a Vercel build. Read the numbers under Vercel → Project → Analytics. The privacy line is in the About page (section 9). | Without it there is no way to know whether anyone returns. |
| 👤 | **See how pages are used**: Microsoft Clarity (heatmaps, recordings), production deploy only, consent denied so it sets no cookie on the site, loaded 4 s after load (ADR-036). In the Clarity project turn *Settings → Setup → Cookies* off, so the project agrees with the consent the page sends; the Privacy page describes it. | Page counts do not show where readers get stuck. |

## 2. Owner actions (cannot be done from the codebase) 👤

### The $0 path without a server (recommended): Vercel + Neon + GitHub Actions ([ADR-027](DECISIONS.md#adr-027-a-0-path-without-a-server-vercel--neon--github-actions))

Step by step in Albanian: [NISJA.md, part B](NISJA.md#pjesa-b-faqja-online-falas-pa-server-e-rekomanduar). No card is needed.

| | Action | Where |
|---|---|---|
| 👤 | Neon project in *AWS US East 1*; copy the direct connection string (no `-pooler`) | neon.com |
| 👤 | Repository secrets `DATABASE_URL` and `BACKUP_PASSPHRASE` (keep the passphrase somewhere safe); variable `FREE_HOSTING=true` | GitHub → Settings → Secrets and variables → Actions |
| 👤 | First run: *Actions → Free hosting → Run workflow* | GitHub |
| 👤 | Vercel project from the repository with the environment variable `DATABASE_URL` | vercel.com (Hobby: non-commercial use) |
| 👤 | Variable `PUBLIC_URL=https://<project>.vercel.app` (uptime monitor); optional: alerts to a phone through ntfy (`ALERT_WEBHOOK_URL`, `ALERT_WEBHOOK_FORMAT=ntfy`), secrets `HEALTHCHECK_PING_URL` and `ANTHROPIC_API_KEY`, Vercel variable `VITE_CONTACT_URL` | GitHub, Vercel |
| 👤 | **The clock**: a fine-grained token (*Actions: read and write*, this repository only) and a cron-job.org job that starts *Free hosting* every 30 minutes. GitHub's own schedule alone ran every 2–5 hours (ADR-029) | GitHub, cron-job.org: [NISJA.md, B9](NISJA.md#b9-ora-e-saktë-cron-joborg--e-domosdoshme) |
| 👤 | Watch the usage pages of Neon and Vercel in the first weeks | [DEPLOYMENT.md](DEPLOYMENT.md#limits-and-what-to-watch) |

### The $0 path with a server: Oracle Always Free + DuckDNS + keyword-rule analysis ([ADR-018](DECISIONS.md#adr-018-a-0-launch-path-oracle-always-free--keyword-rule-analysis))

| | Action | Where |
|---|---|---|
| 👤 | **Claude quality test with the trial credit:** create an Anthropic API key (console.anthropic.com; new accounts get a small one-time credit after phone verification, reportedly ≈ $5), add it as the repository secret `ANTHROPIC_API_KEY`, then ask for the *Source validation* workflow to be run (e.g. `enrich_limit` 30 ≈ $0.12) | Anthropic console, GitHub → Settings → Secrets |
| 👤 | Oracle Cloud account (card for verification only) and an Ampere VM, 1 OCPU / 4 GB, Ubuntu 24.04 | [DEPLOYMENT.md#oracle-cloud](DEPLOYMENT.md#oracle-cloud) steps 1–2 |
| 👤 | Oracle Security List ingress: TCP 80, TCP 443 (UDP 443 optional) | step 3 |
| 👤 | DuckDNS subdomain pointing at the VM's public IP | step 4 |
| 👤 | Make the GHCR packages `gjurme-api` and `gjurme-web` public (no token needed on the server) | step 6 |
| 👤 | Decide: stay free-only (a VM stopped as idle gets restarted by hand) or convert to Pay-As-You-Go with a $1 budget alert | step 8 |

The rows below apply to the server paths (Oracle or a paid VPS). Skip the VPS/domain rows on Oracle, and keep the Anthropic key off the server until you want to pay for AI analysis. Without a server, only the outlet ratings, the contact address and the legal review below still apply.

| | Action | Where | Notes |
|---|---|---|---|
| 👤 | **Anthropic API key** with a spend limit in the Anthropic console | `.env` on the server (`ANTHROPIC_API_KEY`); optionally a repository secret for the weekly live check | Without it the site runs, but nothing is classified. |
| 👤 | **VPS** (Ubuntu 24.04, 2 vCPU, 2–4 GB) | Any provider; ≈ $12–24/month, re-check prices | [DEPLOYMENT.md §1–2](DEPLOYMENT.md#step-by-step) |
| 👤 | **Domain + DNS** A/AAAA record to the server | Registrar | Caddy needs it before the first start to obtain the certificate. |
| 👤 | `ACME_EMAIL`, generated `POSTGRES_PASSWORD` and `ADMIN_API_TOKEN` | `/opt/gjurme/.env` (chmod 600) | `openssl rand -base64 36` |
| 👤 | GHCR pull access on the server (`docker login ghcr.io`), or make the two packages public | Server / GitHub Packages | [DEPLOYMENT.md §4](DEPLOYMENT.md#4-registry-access--owner) |
| 👤 | GitHub `production` environment with `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SSH_KEY`, `DEPLOY_KNOWN_HOSTS`; variables `DEPLOY_ENABLED=true`, `DOMAIN`, `PUBLIC_URL` | GitHub → Settings | [DEPLOYMENT.md §7](DEPLOYMENT.md#7-continuous-deployment--owner) |
| 👤 | Alert webhook (Slack/Discord/ntfy) | `.env` (`ALERT_WEBHOOK_URL`, `ALERT_WEBHOOK_FORMAT`) | Test with `gjurme alert-test`. |
| 👤 | Dead-man checks for the pipeline and the backups (healthchecks.io, free) | `.env` (`HEALTHCHECK_PING_URL`, `BACKUP_HEALTHCHECK_URL`) | They alert when runs or backups stop; the webhook cannot when the server is down ([DEPLOYMENT.md](DEPLOYMENT.md#8-verify)). |
| 👤 | Off-site backup bucket (recommended) | rclone config + `RCLONE_REMOTE` | [DEPLOYMENT.md §9](DEPLOYMENT.md#9-off-site-backups-optional-recommended--owner) |
| 👤 | **Private contact for correction/removal requests** on the About page | Repository variable `CONTACT_URL` (e.g. `mailto:press@your-domain`), used at image build | The default is the repository's GitHub issues, which are public. A person asking for their name to be removed should not have to post it publicly. Also set the server's `CONTACT_URL` (User-Agent and OpenAPI contact). |
| ✅ | **Outlet ratings** (perspective and factuality) for the real outlets | `backend/src/gjurme/sources/sources.yaml`, each with its `ratings_note` | First review 2026-10-25, evidence in [RATINGS.md](RATINGS.md); next review January 2027 with 60+ days of headlines and opinion sections. |
| 👤 | Decide the default branch strategy | GitHub | Images and deploys follow the **default branch** (currently the development branch). Create `main` and make it the default if you prefer; nothing else changes. |
| 👤 | Optional legal review of the content-usage design | — | The design is conservative (metadata only, link-back, takedown), but no legal claims are made ([ADR-003](DECISIONS.md#adr-003-store-metadata-and-derived-data-only)). |

## 3. The free path is live: https://gjurm.vercel.app ✅

Verified from outside on 2026-10-25 by the *Launch check* workflow (`launch-check.yml`, also daily; [run](https://github.com/FlorentLatifi/Gjurm-/actions/runs/40219051475)):

| | Check | Result |
|---|---|---|
| ✅ | Home page, HSTS, CSP (`frame-ancestors 'none'`, `img-src https:`), `nosniff` | all present |
| ✅ | `/health/ready`; pipeline every 30 minutes (cron-job.org, ADR-029) | 1,022 articles in 24 h from 19 outlets |
| ✅ | Stories and photos (ADR-030) | 847 multi-outlet stories in 2 days; 48 of the first 50 with an outlet's photo |
| ✅ | `sitemap.xml` and `robots.txt` on the public address | 617 pages |
| ✅ | WhatsApp link preview | the story's headline and image |
| ✅ | Contact for corrections (`VITE_CONTACT_URL`) | set |
| ✅ | `/metrics` not public; admin API without a token | 401 |
| ✅ | Encrypted backup (weekly until December 2026, now every 14 days) | artifact of 2026-10-25 |
| 👤 | Submit the sitemap to Google Search Console and Bing Webmaster Tools | [NISJA.md](NISJA.md) |
| ✅ | Outlet perspective and factuality ratings | [RATINGS.md](RATINGS.md): 16 center, 2 lean left, 1 lean right; next review January 2027 |

The steps below are for the server path.

## 4. Launch-day steps (server path) ⬜

1. ⬜ **Model quality spot-check.** Run the *Source validation* workflow with the `ANTHROPIC_API_KEY` secret set and `enrich_limit` 30–50. Its review report lists every result next to its headline, with names dropped by grounding, tokens and cost per article, to compare with the ≈ $0.004 estimate. On a server with a key the equivalent is `gjurme enrich --limit 50` plus `admin quality` / `admin costs`. Optionally repeat with `LLM_MODEL=claude-haiku-4-5` before deciding the default.
2. ⬜ First deploy: `./deploy.sh <sha>` ([DEPLOYMENT.md §6](DEPLOYMENT.md#6-first-deploy)).
3. ⬜ Verify: `/health/ready`, `/api/v1/status` = `ok` after the first run, HSTS and CSP headers, `/metrics` = 404, admin endpoint without a token = 401, and the firewall (`ufw status`, or on Oracle `sudo iptables -L INPUT -n --line-numbers` showing 80/443 before the REJECT). In free mode, confirm the rule-based banner is shown.
4. ⬜ Run a backup and a restore test by hand once ([OPERATIONS.md](OPERATIONS.md#backups)).
5. ⬜ Set `PUBLIC_URL` and run the *Uptime monitor* workflow manually once.
6. ⬜ Paste a story link into WhatsApp or Telegram (or Facebook's Sharing Debugger): the preview shows the story's headline and "N outlets covered this story".
7. ⬜ Set `DEPLOY_ENABLED=true` and confirm that the next push deploys through CI.
8. ⬜ Set the repository variables `PUBLIC_URL` and `CONTACT_URL` **before** the first CI image build. CI passes them into the web build (`VITE_PUBLIC_URL`, `VITE_CONTACT_URL`), which makes canonical links, Open Graph and robots.txt point at the real domain and shows the private contact. Then submit `https://<domain>/sitemap.xml` in Google Search Console and Bing Webmaster Tools: it lists every multi-outlet story of the last 90 days, the outlets and the topics.

## 5. First week ⬜

- ⬜ Daily glance ([OPERATIONS.md](OPERATIONS.md#daily-glance-2-minutes)): runs, costs, quality, alerts.
- ⬜ Watch the backlog and the budget: raise or lower `LLM_DAILY_BUDGET_USD` to match real volume.
- ⬜ First Sunday: confirm the automatic restore verification passed (`dc logs backup`).
- ✅ Validate Albanian and North Macedonian candidates for geographic balance: Reporter.al, Euronews Albania, BalkanWeb and Portalb.mk enabled; A2 CNN excluded (404) ([SOURCES.md](SOURCES.md)).

## 6. Known limitations at launch

- Coverage still leans to Kosovo: 13 of 21 enabled sources are Kosovo-based, 7 Albanian, 1 North Macedonian (2026-12-16; Gazeta Express, Monitor and Indeksonline answer automated requests with 403). Top Channel, A2 CNN, TV Klan and Report TV, major Albanian broadcasters, have no usable feed (docs/SOURCES.md).
- Stories are grouped by the words of headline and excerpt, not by a language model: about a third of the events stay spread over more than one story, and reports of one session or one person's day can merge ([ADR-047](DECISIONS.md#adr-047-group-by-how-well-all-reports-match-and-look-again-for-two-days)). `gjurme stories-review` checks it on live data.
- Tone and entities are machine-generated from headline and excerpt only, and can be wrong; the methodology page says so.
- One server: the recovery point is the last nightly backup.

## 7. Backlog (V2 candidates)

Message Batches API for backfills (−50% cost) · story clustering with embeddings · entity alias resolution · entity graph view · email or RSS alerts for followed entities · Serbian and Macedonian sources · public dataset export · daily rollup table if analytics latency matters at larger scale.
