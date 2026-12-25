# Sources

Every source is declared in `backend/src/gjurme/sources/sources.yaml`. Nothing about a feed is assumed: a source is enabled only after the validator has fetched it from the open internet and confirmed a working, robots-permitted feed with the fields the pipeline needs.

## Current registry (validated 2026-09-24, extended 2026-10-05 and 2026-10-21)

Validation ran on GitHub's runners, because the build container's egress policy blocks news domains: [Source validation run #2](https://github.com/FlorentLatifi/Gjurm-/actions/runs/36046867715) (`validate` job: feed check and autodiscovery; `live-pipeline` job: real ingest → process → enrich → quality).

| Source | Country / lang | Feed | Status | Evidence |
|---|---|---|---|---|
| Telegrafi | XK / sq | `https://telegrafi.com/feed/` | **enabled** | RSS 2.0, 30 items; title / link / date present on 100% |
| KOHA | XK / sq | `https://www.koha.net/rss` | **enabled** | 20 items; fields 100% |
| Gazeta Express | XK / sq | `https://www.gazetaexpress.com/feed/` | **disabled** (2026-12-10) | 10 items (short window, so it needs frequent polling). The XML is not well-formed; feedparser recovers it and the fetch is flagged `malformed` in `raw.feed_fetches`. HTTP 403 to automated requests in November 2026 and again since 2026-12-02, see *Occasional 403s* below. |
| Kallxo (BIRN Kosovo) | XK / sq | `https://kallxo.com/feed/` | **enabled** | 11 items; investigative / justice |
| Radio Evropa e Lirë (RFE/RL) | XK / sq | `https://www.evropaelire.org/api/` | **enabled** | The declared `/rssfeeds` page is not a feed; the validator's **autodiscovery** found the feed (20 items) |
| Top Channel | AL / sq | `https://top-channel.tv/feed/` | **excluded** | HTTP 403 to automated requests. Not circumvented. |
| Balkan Insight | regional / en | `https://balkaninsight.com/feed/` | **excluded** | `robots.txt` disallows the feed path for generic agents. Respected. |
| Reporter.al (BIRN Albania) | AL / sq | `https://www.reporter.al/feed/` | **enabled** | 10 items; fields 100% (2026-09-28 and 2026-10-05) |
| Euronews Albania | AL / sq | `https://euronews.al/feed/` | **enabled** | 10 items; fields 100% (both runs) |
| BalkanWeb | AL / sq | `https://www.balkanweb.com/feed/` | **enabled** | 10 items; fields 100% (both runs) |
| Portalb.mk | MK / sq | `https://portalb.mk/feed/` | **enabled** | 10 items; fields 100% (both runs) |
| Reporteri.net | XK / sq | `https://reporteri.net/feed/` | **enabled** | 21 items; fields 100% (both runs) |
| A2 CNN | AL / sq | `https://a2news.com/feed/` | **excluded** | HTTP 404 in both runs; no other feed found |
| Kosovapress | XK / sq | `https://kosovapress.com/feed/` | **excluded** | HTTP 403 to automated requests, also on the autodiscovered `feed.kosovapress.com`. Not circumvented. |
| Prishtina Insight (BIRN) | XK / en | `https://prishtinainsight.com/feed/` | held back | Feed OK (5 items), but it is in English and the zero-cost keyword rules only understand Albanian. Enable once an AI model analyses articles. |

**Live run result** (same workflow, real feeds, heuristic enrichment because no API key is configured): 91 articles stored from the 5 enabled sources, 0 rejected items, Gazeta Express's malformed XML recovered, and 2 cross-outlet near-duplicates linked by dedup L4.

The five sources added on 2026-10-05 passed the weekly scheduled validation twice ([2026-09-28](https://github.com/FlorentLatifi/Gjurm-/actions/runs/36432792910), [2026-10-05](https://github.com/FlorentLatifi/Gjurm-/actions/runs/37327377828)). They bring Albania and North Macedonia in: 6 of the 10 enabled sources are Kosovo-based, 3 Albanian, 1 North Macedonian. Two of Albania's largest broadcasters (Top Channel, A2 CNN) still have no usable feed.

### Added on 2026-10-21

Kosovo's and Albania's largest outlets that were missing, checked by [Source validation run #35](https://github.com/FlorentLatifi/Gjurm-/actions/runs/39594174784) and [#36](https://github.com/FlorentLatifi/Gjurm-/actions/runs/39594896879). Run #36 also tried the paths where publishing systems usually put a feed (`/feed/`, `/rss`, `/rss/`, `/rss.xml`, `/feed.xml`, `/feed/rss`) for every outlet whose declared feed failed.

| Source | Country | Feed | Status | Evidence |
|---|---|---|---|---|
| Zëri | XK | `https://zeri.info/rss/` | **enabled** | `/feed/` is 404; autodiscovery found `/rss/` (10 items); fields 100% |
| Dukagjini | XK | `https://dukagjini.com/feed/` | **enabled** | 10 items; fields 100% (both runs) |
| Indeksonline | XK | `https://indeksonline.net/feed/` | **disabled** (2026-12-16) | 11 items; fields 100% (both runs). HTTP 403 to GitHub's runners since 2026-12-14. Not circumvented. |
| Lajmi.net | XK | `https://lajmi.net/feed/` | **enabled** | 10 items; fields 100% (both runs) |
| Sinjali | XK | `https://sinjali.com/feed/` | **enabled** | 10 items; fields 100% (both runs) |
| Hibrid.info | XK | `https://hibrid.info/feed/` | **enabled** | 10 items; fields 100% (both runs); fact-checking |
| Ekonomia Online | XK | `https://ekonomiaonline.com/sq/rss.xml` | **enabled** | business. Was `/feed/` (10 items; fields 100% in both runs) until it answered 404 in November 2026; the site now links `/sq/rss.xml` (50 items) |
| RTSH | AL | `https://rtsh.al/feed/` | **enabled** | 10 items; fields 100% (both runs); public broadcaster |
| Faktoje.al | AL | `https://faktoje.al/feed/` | **enabled** | 9 items; fields 100% (both runs); fact-checking |
| RTK, Insajderi, Nacionale | XK | — | excluded | HTTP 403 to automated requests in both runs. Not circumvented. |
| TV Klan, Ora News, ATA, Panorama | AL | — | excluded | HTTP 403 to automated requests in both runs. Not circumvented. |
| Shqiptarja.com, Report TV, Syri.net, Lapsi.al | AL | — | excluded | HTTP 404, and no feed linked from the homepage or at the usual paths |
| Klan Kosova | XK | — | excluded | `/feed/` answers with a page that is not a feed; nothing at the usual paths |
| Monitor | AL | `https://monitor.al/feed/` | **disabled** (2026-12-10) | `robots.txt` disallowed `/feed/` on `www.monitor.al` (2026-10-21), so `/rss` was read from 2026-11-18. In December the site moved to `monitor.al` and every automated request gets a Cloudflare challenge (HTTP 403), from GitHub's runners too. Not circumvented. |

21 sources are enabled (2026-12-16): 13 Kosovo-based, 7 Albanian, 1 North Macedonian. Gazeta Express, Monitor and Indeksonline are disabled: all three answer automated requests with HTTP 403. The live pipeline of run #36 (19 sources then) stored 230 articles from them, and its largest story brought together 8 outlets. Top Channel, A2 CNN, TV Klan and Report TV still have no usable feed; if one of them publishes a feed, or allows GitHub's runners, the weekly validation shows it.

**Occasional 403s.** A source can answer 403 to one weekly check and 200 to the next: Gazeta Express did on 2026-09-28, Kallxo on 2026-10-05. That points to the publisher's protection reacting to GitHub's shared runner addresses rather than to a dead feed, so a single 403 does not disable a source. The server polls from its own address, and 20 consecutive failures there disable a source automatically. Without a server (ADR-027) the pipeline itself runs on GitHub's runners, so such a block is not occasional any more: in November 2026 Gazeta Express answered 403 for days, to the pipeline and to the validation alike, and was set to `enabled: false` (no probes every 6 hours, no `source_freshness_6h` warning); it answered again on 2026-11-18, and from 2026-12-02 did not (48 failures in a row), as Monitor did not from 2026-12-08: both `enabled: false` on 2026-12-10. When the weekly validation shows a feed `ok` again, set `enabled: true`.

## Adding or changing a source

1. Add an entry to `sources.yaml` with `enabled: false`:
   ```yaml
   - slug: example            # stable id, lower-case, used in URLs and filters
     name: Example News
     homepage_url: https://example.com/
     feed_url: https://example.com/feed/
     discovery_urls: [https://example.com/]   # scanned for <link rel="alternate"> if feed_url fails
     language: sq
     country: XK
     enabled: false
     ownership: private       # ratings: see "Ratings" below
     notes: Candidate — why this source matters.
   ```
2. Validate it from a machine with open egress (a server, a laptop, or GitHub Actions: *Actions → Source validation → Run workflow*):
   ```bash
   gjurme sources validate --slug example                          # Markdown report to stdout
   gjurme sources validate --slug example --json report.json       # also write JSON
   gjurme sources validate --strict                                # exit 1 if an enabled source fails
   ```
   The report shows the HTTP status, content type, robots.txt verdict, feed format, item count, the share of items with title / link / date / summary, the date range, and any autodiscovered feed URLs.
3. If it passes, set `enabled: true`, put the validated URL in `feed_url`, add a dated note, run `uv run python -m gjurme.site_lists` in `backend/` (it writes the list from which the web build makes the outlet's page; a test fails without it), and commit.
4. Apply it: `gjurme sources sync`. The `migrate` step of every deploy (`gjurme db upgrade`) also syncs, so merging the YAML change and deploying is enough. Syncing is idempotent: it inserts new sources and updates changed metadata. It never deletes a source or its articles; disabling is the removal mechanism.

## Ratings

Stories show how their coverage splits by the outlets' **perspective** (bias), **factuality**, **ownership** and **region**, as on Ground News. Region is the `country` field. The rest is declared per source in `sources.yaml`:

```yaml
    bias: center                  # left | lean_left | center | lean_right | right | unrated
    factuality: high              # very_high | high | mixed | low | very_low | unrated
    ownership: private            # private | media_group | public | state |
                                  # public_international | nonprofit | unknown
    owner: Example Media Group    # optional, public information
    ratings_note: "Editorial review 2026-11 by …: …"   # required once bias/factuality is set
```

Rules ([ADR-021](DECISIONS.md#adr-021-outlet-ratings-are-editorial-declared-with-their-basis-unrated-by-default)):

- **Bias and factuality are editorial judgements about the outlet**, never about an article, and are only set from a documented review: who rated it, when, on what evidence (a sample of its coverage, corrections policy, ownership, published methodology of an outside rater). The registry refuses a rating without a `ratings_note`, and the note is shown on the outlet's page.
- **Never guess.** An outlet without a review stays `unrated`; every coverage bar shows unrated outlets as a hatched segment, and perspective blindspots only count rated outlets, and need 3 followed outlets on the side that missed the story ([ADR-040](DECISIONS.md#adr-040-a-blindspot-needs-enough-outlets-on-the-side-that-missed-the-story)).
- **Ownership** comes from public information about the publisher. Today: Kallxo and Reporter.al are non-profit (BIRN), Radio Evropa e Lirë is international public media (RFE/RL), the other enabled outlets are private companies. Verify before relying on it, and add `owner` where it is known.
- **The 2026-10-25 review** rated all 19 enabled outlets; method and evidence in [RATINGS.md](RATINGS.md), the axis in [ADR-031](DECISIONS.md#adr-031-perspective-in-albanian-language-media-means-closeness-to-the-two-political-camps).
- The scale is the Ground News one (left ↔ right). If another axis describes Albanian-language media better (for example *towards / against the government*), relabel it in `frontend/src/shared/model/ratings.ts` and say so on the methodology page; the stored values stay the same.

After editing, `gjurme sources sync` (or the next deploy) applies the ratings; they affect all stories immediately.

## What the fetcher guarantees for every source

- An identifying `User-Agent` with a contact URL (`HTTP_USER_AGENT`, `CONTACT_URL`).
- `robots.txt` is checked for the feed path (RFC 9309 semantics; `RESPECT_ROBOTS_TXT=true`), and a disallow means no fetch.
- Conditional GET with `ETag` / `Last-Modified`, so an unchanged feed costs the publisher a 304.
- At most one fetch per 15 minutes per source (the scheduler interval), a 15 s timeout and a 5 MB response cap. Only when every item of a fetch is new (the outlet published more since the last fetch than its feed lists) are the feed's next pages read, `?paged=2` and `?paged=3` at most, and only until they reach items already stored. The weekly validation report's *Page 2* column shows which feeds have one, and for a feed of 10 items or fewer without one it lists the longer variants and other feeds of the site it found, with how many items each has that the declared feed lacks (*Other feeds of …*). On 2026-11-17 the four outlets that overflowed at the regular 30-minute cadence and have a page 2 were Indeksonline, Lajmi.net, BalkanWeb and Kallxo (as do most other WordPress feeds here); Zëri's `/rss/` serves page 1 again, and the validation of 2026-11-17 found no longer variant (`?limit=50`, `?count=50`, `?items_per_page=50`, `?per_page=50`) and no other feed linked from its homepage with items the declared one lacks. So a source like Zëri, whose feed overflowed one run after another in the last 24 hours with no next page to catch up, is read a second time at the end of each run (`INGEST_SECOND_READ`): the time in which items can fall out of its feed unread is the rest of the 30 minutes after the run, not all of them. That is two requests per interval for one outlet; its items reach the site with the next run. Telegrafi, KOHA, Dukagjini, Radio Evropa e Lirë and Ekonomia Online list 20–50 items and have no page 2.
- Redirects are followed manually (max 5), and every hop's host must resolve to a public address (SSRF guard). Only `http`/`https`.
- Failures are isolated per source. After 20 consecutive failures the source is auto-disabled (`is_active = false`, `verification_status = failing`) and an alert asks the operator to check it. It is fetched again every 6 hours and re-enabled automatically when the feed works again. A run in which most sources fail at once is an outage on the server's side and is not counted against any source; `source_freshness_6h` warns while a source is auto-disabled, naming its last error, and fails when no source is collected. `enabled: false` in `sources.yaml` wins over an auto-disable (no more probes, no more warning), and a new `feed_url` enables an auto-disabled source again.

The weekly schedule of the *Source validation* workflow re-checks every source, so a feed that moves or starts blocking shows up in the report even before the pipeline notices.

## News sitemaps (2026-11-18)

Outlets without a usable RSS feed were checked for a sitemap that names each article's headline and time, which GJURMË reads like a feed (`ingestion/feed_parser.py`, `parse_sitemap`). Checked from a cloud machine, then from GitHub's runners by the *Source validation* run (the pipeline's own addresses), which passed for the first five rows and Monitor's `/rss`; all six are enabled:

| Outlet | Address | Result |
|---|---|---|
| Klan Kosova | `https://klankosova.tv/sitemap/news.xml` | Google News sitemap, 327 headlines in 2 days |
| KosovaPress | `https://kosovapress.com/news-sitemap.xml` | Google News sitemap (listed in robots.txt), 231 headlines in 2 days |
| A2 CNN | `https://a2news.com/sitemaps/sitemap-{year}-{month}.xml` | PageMap sitemap, 1,353 headlines this month |
| ATA | `https://ata.gov.al/feed/` | RSS answers 200 here (403 from GitHub's runners on 2026-10-21) |
| Gazeta Express | `https://www.gazetaexpress.com/feed/` | RSS answers 200 here, 403 from GitHub's runners (it answered them again on 2026-11-18; 403 again since 2026-12-02) |
| Top Channel | sitemap without headlines; RSS 403 | not usable without fetching pages |
| TV Klan, Ora News, Panorama, Insajderi, Nacionale, RTK | 403 to every path, sitemaps included | ask the outlet |
| Shqiptarja, Report TV, Syri, Lapsi | no feed, no sitemap with headlines | ask the outlet |

Outlets that answer every automated request with 403 are not circumvented (ADR-003). The way in is to ask: an email to the outlet's web team naming the crawler (`GjurmeBot`, the User-Agent in `HTTP_USER_AGENT`), what it reads (headlines and links, every 30 minutes) and what it gives back (a link to every article). Several of these outlets use Cloudflare, whose owners can allow a crawler in a few clicks.
