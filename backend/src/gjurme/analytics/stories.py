"""Story queries: the feed, one story, blindspots and source profiles.

A story's numbers are computed from its *visible* member articles at query time, so takedowns
and changed source ratings apply immediately. Coverage counts **distinct outlets** (an outlet
that ran two articles on one story counts once), split by the outlet's bias group, factuality,
ownership and country.

Blindspots (method strings below are shown on the site):

* **perspective** — at least ``BLINDSPOT_MIN_RATED`` rated outlets covered the story, one side
  (left or right) supplies ≥ ``BLINDSPOT_DOMINANT_SHARE`` of them and the other side
  ≤ ``BLINDSPOT_MISSING_SHARE``;
* **region** — the story is about a country (≥ half of its analysed articles name it), at least
  ``BLINDSPOT_MIN_SOURCES`` outlets covered it, and none of the outlets based in that country did.

Both need ``BLINDSPOT_MIN_FOLLOWED`` followed outlets on the side, or in the country, that missed
the story (ADR-040): with one or two, an outlet's choice would pass for a whole side's.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from gjurme.analytics.queries import (
    FIRST_REPORT_MARGIN_MINUTES,
    FIRST_SOURCE_SQL,
    STORY_MEMBERS_SQL,
    Range,
    _f,
    _rows,
)
from gjurme.ingestion.normalize import normalize_key
from gjurme.sources.ratings import bias_group
from gjurme.stories.related import Story, profile, related, telling_words
from gjurme.stories.similarity import name_stems
from gjurme.stories.spread import POOL, spread

BLINDSPOT_MIN_RATED = 3
BLINDSPOT_DOMINANT_SHARE = 0.6
BLINDSPOT_MISSING_SHARE = 0.15
BLINDSPOT_MIN_SOURCES = 3
BLINDSPOT_MIN_FOLLOWED = 3
# An outlet with no article for longer than this is not being followed (a dead or disabled feed).
FOLLOWED_SILENCE = timedelta(days=7)
REGION_ABOUT_SHARE = 0.5

# The only SQL spliced into a query (``_PAGE_SQL.format``): a whitelisted ORDER BY. All user input
# is passed as bound parameters.
#
# "top" is the number of outlets, halved for every half-life since the story's latest report:
# counted alone, the biggest story of the range led the front page until it left the range, two
# days after its last report. The half-life is a third of the range (8 h per day, at least 12 h):
# 24 h for the feed's three days, so yesterday's ten-outlet story ranks with today's five-outlet
# one, and a month still ranks by coverage rather than by date. Age is counted from the end of
# the range when that is in the past.
_HALF_LIFE_HOURS = "GREATEST(12, 8 * (CAST(:end AS date) - CAST(:start AS date) + 1))"
_AGE_HOURS = (
    "GREATEST(extract(epoch FROM LEAST(now(), CAST(:end AS date) + 1) - agg.last_at), 0) / 3600.0"
)
STORY_SORTS = {
    "top": (
        f"agg.source_count * power(0.5, {_AGE_HOURS} / {_HALF_LIFE_HOURS}) DESC, "
        "agg.source_count DESC, agg.article_count DESC, agg.last_at DESC, agg.story_id DESC"
    ),
    "latest": "agg.last_at DESC, agg.story_id DESC",
}

# One event may not fill the front page (stories/spread.py, ADR-041). Measured on the feed's three
# days; a longer range answers "what was covered most", where a big event's place is the answer.
SPREAD_MAX_DAYS = 7

# How many near stories a story page compares, those that share the most telling words. On 471
# real stories 60 lost 2 of 499 suggestions, 90 and more none (2026-12-24, ADR-042).
RELATED_POOL = 120

BLINDSPOT_METHOD = (
    f"Perspective blindspot: at least {BLINDSPOT_MIN_RATED} rated outlets covered the story, "
    f"≥ {BLINDSPOT_DOMINANT_SHARE:.0%} of them from one side (left or right) and "
    f"≤ {BLINDSPOT_MISSING_SHARE:.0%} from the other. Region blindspot: the story is about a "
    f"country (named in at least half of its analysed articles), {BLINDSPOT_MIN_SOURCES}+ "
    "outlets covered it, and none of the followed outlets based in that country did. Both need "
    f"at least {BLINDSPOT_MIN_FOLLOWED} followed outlets on the side, or in the country, that "
    "missed the story: with fewer, one outlet's choice would pass for a whole side's. Outlets "
    "are counted once per story; unrated outlets are not part of the perspective rule."
)
BLINDSPOT_METHOD_SQ = (
    f"Pikë e verbër sipas këndvështrimit: të paktën {BLINDSPOT_MIN_RATED} media të vlerësuara "
    f"e raportuan lajmin, ≥ {BLINDSPOT_DOMINANT_SHARE:.0%} prej tyre nga njëra anë (majtas ose "
    f"djathtas) dhe ≤ {BLINDSPOT_MISSING_SHARE:.0%} nga tjetra. Pikë e verbër sipas rajonit: "
    "lajmi ka të bëjë me një shtet (të përmendur në të paktën gjysmën e artikujve të analizuar), "
    f"{BLINDSPOT_MIN_SOURCES}+ media e raportuan, dhe asnjë nga mediat e ndjekura me seli në atë "
    f"shtet. Për të dyja duhen të paktën {BLINDSPOT_MIN_FOLLOWED} media të ndjekura në anën ose "
    "në shtetin që nuk e raportoi: me më pak, zgjedhja e një medie do të dukej si zgjedhje e "
    "gjithë anës. Secila media numërohet një herë për lajm; mediat pa vlerësim nuk hyjnë në "
    "rregullin e këndvështrimit."
)

_FACTUALITY_GROUP = {
    "very_high": "high",
    "high": "high",
    "mixed": "mixed",
    "low": "low",
    "very_low": "low",
}


# =============================================================================================
# Building blocks
# =============================================================================================
# A story spans at most 48 h from its first article (clustering.STORY_WINDOW), and its local
# date is that first article's. So the members of stories dated [start, end] were published on
# [start, end + 2]; queries bound articles by ``published_date`` to [start, end + 3] (a day of
# margin) to use its index instead of scanning every article for matching story ids.
_PAGE_SQL = """
    WITH cand AS (
      SELECT st.id FROM core.stories st
      WHERE st.published_date BETWEEN :start AND :end
        AND (CAST(:topic AS text) IS NULL
             OR st.primary_topic_id = (SELECT id FROM core.topics WHERE slug = :topic))),
    per AS (
      SELECT a.story_id, a.source_id, count(*) AS n,
             min(a.published_at) AS first_at, max(a.published_at) AS last_at
      FROM core.articles a JOIN cand ON cand.id = a.story_id
      WHERE NOT a.is_hidden AND a.published_date BETWEEN :start AND CAST(:end AS date) + 3
      GROUP BY 1, 2),
    agg AS (
      SELECT p.story_id, count(*) AS source_count, sum(p.n)::int AS article_count,
             min(p.first_at) AS first_at, max(p.last_at) AS last_at
      FROM per p JOIN core.sources s ON s.id = p.source_id
      GROUP BY 1
      HAVING count(*) >= :min_sources
         AND (:all_sources OR bool_or(s.slug = ANY(:sources)))
         AND (CAST(:country AS text) IS NULL OR bool_or(s.country = :country)))
    SELECT agg.story_id, agg.source_count, agg.article_count, agg.first_at, agg.last_at,
           count(*) OVER () AS total
    FROM agg
    WHERE CAST(:key AS text) IS NULL OR EXISTS (
          SELECT 1 FROM core.articles a WHERE a.story_id = agg.story_id AND NOT a.is_hidden
            AND a.title_normalized LIKE '%' || :key || '%')
    ORDER BY {order} LIMIT :limit OFFSET :offset
"""

_HEADS_SQL = """
    SELECT st.id, st.representative_article_id, t.slug AS topic_slug, t.name_en AS topic_name,
           st.summary_sq AS story_summary_sq, st.summary_en AS story_summary_en,
           st.summary_outlets
    FROM core.stories st LEFT JOIN core.topics t ON t.id = st.primary_topic_id
    WHERE st.id = ANY(:ids)
"""
# The keyword rules store a placeholder, not a summary (enrichment/providers.py).
_NO_SUMMARY = "[headline"

# What ``spread`` and ``related`` compare: headlines and the first words of the excerpts (internal:
# they never leave the server). They read 40 words, which 400 characters hold.
_REPORTS_SQL = """
    SELECT a.story_id, a.title, left(a.excerpt, 400) AS opening
    FROM core.articles a WHERE a.story_id = ANY(:ids) AND NOT a.is_hidden
    ORDER BY a.story_id, a.published_at, a.id
"""

_MEMBERS_SQL = """
    SELECT a.story_id, a.id, a.title, a.url, a.published_at, a.published_at_estimated,
           a.language, a.summary_en,
           a.summary_sq, CASE WHEN s.show_images THEN a.image_url END AS image_url,
           a.sentiment_label, a.countries, a.enrichment_status,
           s.slug AS source_slug, s.name AS source_name, s.country AS source_country,
           s.bias AS source_bias, s.factuality AS source_factuality,
           s.ownership AS source_ownership
    FROM core.articles a JOIN core.sources s ON s.id = a.source_id
    WHERE a.story_id = ANY(:ids) AND NOT a.is_hidden
    ORDER BY a.story_id, a.published_at, a.id
"""


@dataclass(frozen=True, slots=True)
class FollowedOutlet:
    """An outlet, and the days between which its articles arrived."""

    bias: str
    country: str
    since: date
    until: date


@dataclass(frozen=True, slots=True)
class Followed:
    """How many outlets the site followed on a day, by perspective group and by country."""

    bias: Counter[str]
    region: Counter[str]


def _followed_outlets(session: Session) -> list[FollowedOutlet]:
    # published_at, not published_date: ix_articles_source_published answers both ends
    rows = session.execute(
        text("""
        SELECT s.bias, s.country, a.since::date, a.until::date
        FROM core.sources s CROSS JOIN LATERAL (
          SELECT min(published_at) AS since, max(published_at) AS until
          FROM core.articles WHERE source_id = s.id) a
        WHERE a.since IS NOT NULL
    """)
    )
    return [FollowedOutlet(*r) for r in rows]


def followed_on(outlets: Iterable[FollowedOutlet], day: date) -> Followed:
    """The outlets followed on ``day``: their articles had begun to arrive and had not stopped.
    One added later cannot have missed the day's stories."""
    there = [o for o in outlets if o.since <= day <= o.until + FOLLOWED_SILENCE]
    bias = Counter({"left": 0, "center": 0, "right": 0, "unrated": 0})
    bias.update(bias_group(o.bias) for o in there)
    return Followed(bias, Counter(o.country for o in there))


def blindspots_of(members: list[dict[str, Any]], followed: Followed) -> list[dict[str, Any]]:
    """Blindspots of one story given its visible member rows (see module docstring)."""
    out: list[dict[str, Any]] = []
    outlets = {m["source_slug"]: m for m in members}
    groups = Counter(bias_group(m["source_bias"]) for m in outlets.values())
    rated = groups["left"] + groups["center"] + groups["right"]
    if rated >= BLINDSPOT_MIN_RATED:
        for side, other in (("left", "right"), ("right", "left")):
            if (
                groups[side] / rated >= BLINDSPOT_DOMINANT_SHARE
                and groups[other] / rated <= BLINDSPOT_MISSING_SHARE
                and followed.bias[other] >= BLINDSPOT_MIN_FOLLOWED
            ):
                out.append(
                    {"kind": "perspective", "missing": other, "followed": followed.bias[other]}
                )
    if len(outlets) >= BLINDSPOT_MIN_SOURCES:
        analysed = [m for m in members if m["enrichment_status"] == "succeeded"]
        mentioned = Counter(c for m in analysed for c in set(m["countries"] or ()))
        covering = {m["source_country"] for m in outlets.values()}
        for country, n in sorted(mentioned.items()):
            if (
                analysed
                and n / len(analysed) >= REGION_ABOUT_SHARE
                and followed.region[country] >= BLINDSPOT_MIN_FOLLOWED
                and country not in covering
            ):
                out.append(
                    {"kind": "region", "missing": country, "followed": followed.region[country]}
                )
    return out


def first_report(members: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The story's first report (``members`` are in publication order), or None when the times
    cannot tell (see ``FIRST_REPORT_MARGIN_MINUTES``)."""
    first = members[0]
    margin = timedelta(minutes=FIRST_REPORT_MARGIN_MINUTES)
    for m in members[1:]:
        if m["published_at"] - first["published_at"] > margin:
            break
        if m["published_at_estimated"] and m["source_slug"] != first["source_slug"]:
            return None
    return first


def _summary(
    head: dict[str, Any],
    agg: dict[str, Any],
    members: list[dict[str, Any]],
    followed: Followed,
) -> dict[str, Any]:
    """One story card: representative headline, coverage split, tone, first reporter."""
    rep = next((m for m in members if m["id"] == head["representative_article_id"]), None)
    rep = rep or members[0]
    first = first_report(members)
    outlets: dict[str, dict[str, Any]] = {}
    for m in members:
        outlets.setdefault(m["source_slug"], m)
    bias: Counter[str] = Counter({"left": 0, "center": 0, "right": 0, "unrated": 0})
    factuality: Counter[str] = Counter({"high": 0, "mixed": 0, "low": 0, "unrated": 0})
    ownership: Counter[str] = Counter()
    region: Counter[str] = Counter()
    for m in outlets.values():
        bias[bias_group(m["source_bias"])] += 1
        factuality[_FACTUALITY_GROUP.get(m["source_factuality"], "unrated")] += 1
        ownership[m["source_ownership"]] += 1
        region[m["source_country"]] += 1
    tone = Counter(m["sentiment_label"] for m in members if m["sentiment_label"])
    # The story's own summary (SUMMARIZE stage) when it has one, else its lead article's.
    if head["story_summary_sq"]:
        summary = {
            "summary_en": head["story_summary_en"],
            "summary_sq": head["story_summary_sq"],
            "summary_scope": "story",
            "summary_outlets": head["summary_outlets"],
        }
    else:
        real = (rep["summary_sq"] or rep["summary_en"] or "").strip()
        summary = {
            "summary_en": rep["summary_en"],
            "summary_sq": rep["summary_sq"],
            "summary_scope": "article" if real and not real.startswith(_NO_SUMMARY) else None,
            "summary_outlets": None,
        }
    return {
        "id": head["id"],
        "title": rep["title"],
        "url": rep["url"],
        "language": rep["language"],
        **summary,
        # the lead article's photo, else the first one an outlet gave (ADR-030)
        "image_url": rep["image_url"]
        or next((m["image_url"] for m in members if m["image_url"]), None),
        "source_slug": rep["source_slug"],
        "source_name": rep["source_name"],
        "first_published_at": agg["first_at"],
        "last_published_at": agg["last_at"],
        "article_count": agg["article_count"],
        "source_count": agg["source_count"],
        "topic_slug": head["topic_slug"],
        "topic_name": head["topic_name"],
        "first_source_slug": first["source_slug"] if first else None,
        "first_source_name": first["source_name"] if first else None,
        "coverage": {
            "bias": dict(bias),
            "factuality": dict(factuality),
            "ownership": dict(ownership.most_common()),
            "region": dict(region.most_common()),
        },
        "tone": {k: tone.get(k, 0) for k in ("negative", "neutral", "positive")},
        "sources": [
            {
                "slug": m["source_slug"],
                "name": m["source_name"],
                "bias": m["source_bias"],
                "country": m["source_country"],
            }
            for m in outlets.values()
        ],
        "blindspots": blindspots_of(members, followed),
        "followed": dict(followed.bias),
    }


def _summaries(session: Session, aggs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids = [a["story_id"] for a in aggs]
    if not ids:
        return []
    heads = {h["id"]: h for h in _rows(session, _HEADS_SQL, {"ids": ids})}
    members: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
    for m in _rows(session, _MEMBERS_SQL, {"ids": ids}):
        members[m["story_id"]].append(m)
    outlets = _followed_outlets(session)
    return [
        _summary(
            heads[a["story_id"]],
            a,
            members[a["story_id"]],
            followed_on(outlets, a["first_at"].date()),
        )
        for a in aggs
        if members[a["story_id"]]
    ]


# =============================================================================================
# Public queries
# =============================================================================================
def list_stories(
    session: Session,
    rng: Range,
    *,
    topic: str | None = None,
    country: str | None = None,
    q: str | None = None,
    min_sources: int = 1,
    sort: str = "top",
    limit: int = 20,
    offset: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    """Stories that started in the range, with their coverage (newest-first or biggest-first).

    Biggest-first, one event may not fill the page (``spread``). A reader who asked for a topic or
    searched for a word wants all of it, so those lists stay as ranked.
    """
    spread_out = (
        sort == "top"
        and not topic
        and not q
        and (rng.end - rng.start).days < SPREAD_MAX_DAYS
        and offset < POOL
    )
    aggs = _rows(
        session,
        _PAGE_SQL.format(order=STORY_SORTS[sort]),
        {
            **rng.params(),
            "topic": topic,
            "country": country,
            "key": normalize_key(q) if q else None,
            "min_sources": min_sources,
            # the order depends on the whole pool, so every page of it starts from the same one
            "limit": max(POOL, offset + limit) if spread_out else limit,
            "offset": 0 if spread_out else offset,
        },
    )
    total = int(aggs[0]["total"]) if aggs else 0
    if spread_out:
        aggs = [*_spread(session, aggs[:POOL]), *aggs[POOL:]][offset : offset + limit]
    return total, _summaries(session, aggs)


def _spread(session: Session, aggs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``aggs`` in the order in which to show them (``gjurme.stories.spread``)."""
    reports: dict[int, list[tuple[str, str | None]]] = {a["story_id"]: [] for a in aggs}
    for r in _rows(session, _REPORTS_SQL, {"ids": list(reports)}):
        reports[r["story_id"]].append((r["title"], r["opening"]))
    return [aggs[i] for i in spread([reports[a["story_id"]] for a in aggs])]


# Stories that may be blindspots: the rules of ``blindspots_of`` applied in SQL, so every story
# in the range is checked (not only the biggest few thousand) and only these are summarised.
# ``blindspots_of`` still decides; this only has to keep every story it would accept.
_BLINDSPOT_SQL = f"""
    WITH cand AS (
      SELECT st.id FROM core.stories st WHERE st.published_date BETWEEN :start AND :end),
    mem AS MATERIALIZED (
      SELECT a.story_id, a.id, a.source_id, a.published_at, a.enrichment_status, a.countries,
             s.bias, s.country
      FROM core.articles a JOIN cand ON cand.id = a.story_id
      JOIN core.sources s ON s.id = a.source_id
      WHERE NOT a.is_hidden AND a.published_date BETWEEN :start AND CAST(:end AS date) + 3),
    agg AS MATERIALIZED (
      SELECT story_id, count(DISTINCT source_id) AS source_count, count(*)::int AS article_count,
             min(published_at) AS first_at, max(published_at) AS last_at,
             count(DISTINCT source_id) FILTER (WHERE bias IN ('left', 'lean_left')) AS l,
             count(DISTINCT source_id) FILTER (WHERE bias = 'center') AS c,
             count(DISTINCT source_id) FILTER (WHERE bias IN ('lean_right', 'right')) AS r,
             array_agg(DISTINCT country) AS covering,
             count(*) FILTER (WHERE enrichment_status = 'succeeded') AS analysed
      FROM mem GROUP BY 1 HAVING count(DISTINCT source_id) >= :min_sources),
    followed AS (
      SELECT DISTINCT s.country FROM core.sources s
      WHERE s.is_active OR EXISTS (SELECT 1 FROM core.articles a WHERE a.source_id = s.id)),
    named AS MATERIALIZED (  -- per story and country: analysed articles that name it
      SELECT m.story_id, c.country, count(*) AS n
      FROM mem m CROSS JOIN LATERAL (SELECT DISTINCT unnest(m.countries) AS country) c
      WHERE m.enrichment_status = 'succeeded'
      GROUP BY 1, 2),
    region AS MATERIALIZED (  -- about a followed country whose outlets did not cover it
      SELECT DISTINCT nm.story_id FROM named nm
      JOIN agg ON agg.story_id = nm.story_id
      JOIN followed f ON f.country = nm.country
      WHERE nm.n >= {REGION_ABOUT_SHARE} * agg.analysed AND NOT nm.country = ANY(agg.covering))
    SELECT agg.story_id, agg.source_count, agg.article_count, agg.first_at, agg.last_at
    FROM agg LEFT JOIN region ON region.story_id = agg.story_id
    WHERE (l + c + r >= {BLINDSPOT_MIN_RATED}
           AND ((l >= {BLINDSPOT_DOMINANT_SHARE} * (l + c + r)
                 AND r <= {BLINDSPOT_MISSING_SHARE} * (l + c + r))
             OR (r >= {BLINDSPOT_DOMINANT_SHARE} * (l + c + r)
                 AND l <= {BLINDSPOT_MISSING_SHARE} * (l + c + r))))
       OR region.story_id IS NOT NULL
    ORDER BY {STORY_SORTS["top"]}
"""  # noqa: S608 - module constants only, no request input


def blindspots(
    session: Session, rng: Range, *, kind: str | None = None, limit: int = 30
) -> dict[str, Any]:
    """Stories one side of the spectrum (or one country's outlets) barely covered."""
    candidates = _rows(
        session, _BLINDSPOT_SQL, {**rng.params(), "min_sources": BLINDSPOT_MIN_SOURCES}
    )
    items = [
        s
        for s in _summaries(session, candidates)
        if any(kind is None or b["kind"] == kind for b in s["blindspots"])
    ]
    for s in items:
        if kind is not None:
            s["blindspots"] = [b for b in s["blindspots"] if b["kind"] == kind]
    return {
        "method": BLINDSPOT_METHOD,
        "method_sq": BLINDSPOT_METHOD_SQ,
        "min_followed": BLINDSPOT_MIN_FOLLOWED,
        "followed": dict(followed_on(_followed_outlets(session), rng.end).bias),
        "items": items[:limit],
    }


def story_detail(session: Session, story_id: int) -> dict[str, Any] | None:
    """One story with its articles; a merged story's id gives the story it was merged into
    (its ``id`` then differs from the one asked for)."""
    target = session.execute(
        text("SELECT merged_into_id FROM core.stories WHERE id = :id"), {"id": story_id}
    ).scalar()
    if target is not None:  # rows that pointed at a merged story are re-pointed: one hop
        story_id = target
    agg_rows = _rows(session, _AGGS_SQL, {"ids": [story_id]})
    if not agg_rows:
        return None
    story = _summaries(session, agg_rows)[0]
    members = _rows(session, _MEMBERS_SQL, {"ids": [story_id]})
    first = first_report(members)
    first_id = first["id"] if first else None
    story["articles"] = [
        {
            "id": m["id"],
            "title": m["title"],
            "url": m["url"],
            "published_at": m["published_at"],
            "language": m["language"],
            "summary_en": m["summary_en"],
            "summary_sq": m["summary_sq"],
            "image_url": m["image_url"],
            "sentiment_label": m["sentiment_label"],
            "source_slug": m["source_slug"],
            "source_name": m["source_name"],
            "source_country": m["source_country"],
            "source_bias": m["source_bias"],
            "source_factuality": m["source_factuality"],
            "source_ownership": m["source_ownership"],
            "is_first": m["id"] == first_id,
        }
        for m in members
    ]
    params = {"id": story_id}
    story["entities"] = _rows(
        session,
        """
        SELECT e.id, e.name, e.type, count(DISTINCT a.id) AS articles
        FROM core.articles a JOIN core.article_entities ae ON ae.article_id = a.id
        JOIN core.entities e ON e.id = ae.entity_id
        WHERE a.story_id = :id AND NOT a.is_hidden
        GROUP BY e.id, e.name, e.type ORDER BY articles DESC, e.name, e.id LIMIT 12
        """,
        params,
    )
    story["topics"] = _rows(
        session,
        """
        SELECT t.slug, t.name_en, count(DISTINCT a.id) AS articles
        FROM core.articles a JOIN core.article_topics at ON at.article_id = a.id
        JOIN core.topics t ON t.id = at.topic_id
        WHERE a.story_id = :id AND NOT a.is_hidden
        GROUP BY t.slug, t.name_en, t.sort_order ORDER BY articles DESC, t.sort_order
        """,
        params,
    )
    story["related"] = _related(session, story_id)
    return story


# Stories that may be related: near in time, with a telling word of this story's headlines in a
# headline of theirs. A stem is the start of a folded word, so a word is looked up by its start;
# that lets a few others in ("ram" finds Ramadan) and leaves none out. ``related`` decides.
# ``heads`` repeats the condition loosely, in the form the trigram index of the headlines answers:
# without it every headline of eleven days is read for every story page.
_NEAR_SQL = """
    WITH heads AS MATERIALIZED (
      SELECT a.story_id, ' ' || a.title_normalized AS words FROM core.articles a
      WHERE a.title_normalized LIKE ANY(CAST(:patterns AS text[]))
        AND a.published_date BETWEEN CAST(:day AS date) - 4 AND CAST(:day AS date) + 6
        AND NOT a.is_hidden AND a.story_id <> :id),
    hits AS (
      SELECT DISTINCT h.story_id, w.stem, w.weight FROM heads h
      JOIN unnest(CAST(:stems AS text[]), CAST(:weights AS float8[])) AS w(stem, weight)
        ON strpos(h.words, ' ' || w.stem) > 0)
    SELECT h.story_id FROM hits h JOIN core.stories st ON st.id = h.story_id
    WHERE st.first_published_at BETWEEN CAST(:at AS timestamptz) - interval '3 days'
                                    AND CAST(:at AS timestamptz) + interval '3 days'
    GROUP BY 1 ORDER BY sum(h.weight) DESC, h.story_id DESC LIMIT :limit
"""
_AGGS_SQL = """
    SELECT a.story_id, count(DISTINCT a.source_id) AS source_count,
           count(*)::int AS article_count,
           min(a.published_at) AS first_at, max(a.published_at) AS last_at
    FROM core.articles a WHERE a.story_id = ANY(:ids) AND NOT a.is_hidden GROUP BY 1
"""


def _told(session: Session, ids: list[int]) -> dict[int, Story]:
    """The stories ``ids`` as their reports tell them, for ``gjurme.stories.related``."""
    reports: dict[int, list[tuple[str, str | None]]] = {i: [] for i in ids}
    for r in _rows(session, _REPORTS_SQL, {"ids": ids}):
        reports[r["story_id"]].append((r["title"], r["opening"]))
    people = _rows(
        session,
        """
        SELECT a.story_id, array_agg(DISTINCT e.name) AS names
        FROM core.articles a JOIN core.article_entities ae ON ae.article_id = a.id
        JOIN core.entities e ON e.id = ae.entity_id AND e.type = 'person'
        WHERE a.story_id = ANY(:ids) AND NOT a.is_hidden GROUP BY 1
        """,
        {"ids": ids},
    )
    named = {p["story_id"]: name_stems(p["names"]) for p in people}
    return {i: Story(reports[i], named.get(i, frozenset())) for i in ids}


def _related(session: Session, story_id: int) -> list[dict[str, Any]]:
    """Other stories within three days about the same thing, the closest first
    (``gjurme.stories.related``)."""
    story = _told(session, [story_id])[story_id]
    words = telling_words(profile(story))
    if not words:
        return []
    when = _rows(
        session,
        "SELECT first_published_at AS at, published_date AS day FROM core.stories WHERE id = :id",
        {"id": story_id},
    )[0]
    near = _rows(
        session,
        _NEAR_SQL,
        {
            "id": story_id,
            **when,
            "patterns": [f"%{w}%" for w in words],  # stems hold letters and digits only
            "stems": list(words),
            "weights": list(words.values()),
            "limit": RELATED_POOL,
        },
    )
    ids = [r["story_id"] for r in near]
    told = _told(session, ids) if ids else {}
    found = [ids[i] for i in related(story, [told[i] for i in ids])]
    if not found:
        return []
    aggs = {a["story_id"]: a for a in _rows(session, _AGGS_SQL, {"ids": found})}
    return _summaries(session, [aggs[i] for i in found if i in aggs])


def source_profile(session: Session, slug: str, rng: Range) -> dict[str, Any] | None:
    """One outlet: ratings, how much of the news it covers, what it reports first, its focus."""
    src = _rows(
        session,
        """
        SELECT id, slug, name, homepage_url, language, country, is_active, verification_status,
               last_success_at, bias, factuality, ownership, owner, ratings_note
        FROM core.sources WHERE slug = :slug
        """,
        {"slug": slug},
    )
    if not src:
        return None
    profile = src[0]
    sid = profile.pop("id")
    p = {"start": rng.start, "end": rng.end, "sid": sid}
    head = _rows(
        session,
        f"""
        WITH st AS (
          SELECT a.story_id, count(DISTINCT a.source_id) AS outlets,
                 bool_or(a.source_id = :sid) AS covered,
                 {FIRST_SOURCE_SQL} AS first_source
          FROM {STORY_MEMBERS_SQL}
          GROUP BY 1)
        SELECT
          (SELECT count(*) FROM core.articles a WHERE a.source_id = :sid AND NOT a.is_hidden
             AND a.published_date BETWEEN :start AND :end) AS articles,
          (SELECT avg(a.sentiment_score) FROM core.articles a WHERE a.source_id = :sid
             AND NOT a.is_hidden AND a.published_date BETWEEN :start AND :end) AS avg_sentiment,
          count(*) FILTER (WHERE covered) AS stories,
          count(*) FILTER (WHERE outlets >= 2) AS multi_source_stories,
          count(*) FILTER (WHERE covered AND outlets >= 2) AS covered_multi_source,
          count(*) FILTER (WHERE outlets >= 2 AND first_source = :sid) AS first_reports,
          count(*) FILTER (WHERE covered AND outlets = 1) AS exclusives
        FROM st
        """,  # noqa: S608 - module constants only, no request input
        p,
    )[0]
    multi = head.pop("multi_source_stories")
    profile.update(
        {
            "range": {"start": rng.start, "end": rng.end, "days": rng.days},
            **head,
            "avg_sentiment": _f(head["avg_sentiment"]),
            "coverage_share": _f(head["covered_multi_source"] / multi) if multi else None,
        }
    )
    profile.pop("covered_multi_source")
    profile["top_topics"] = _rows(
        session,
        """
        SELECT t.slug, t.name_en, count(*) AS articles
        FROM core.articles a JOIN core.topics t ON t.id = a.primary_topic_id
        WHERE a.source_id = :sid AND NOT a.is_hidden AND a.published_date BETWEEN :start AND :end
        GROUP BY t.slug, t.name_en ORDER BY articles DESC, t.slug LIMIT 6
        """,
        p,
    )
    profile["top_entities"] = _rows(
        session,
        """
        SELECT e.id, e.name, e.type, count(*) AS mentions
        FROM core.articles a
        JOIN core.article_entities ae ON ae.article_id = a.id
             AND ae.published_date BETWEEN :start AND :end
        JOIN core.entities e ON e.id = ae.entity_id
        WHERE a.source_id = :sid AND NOT a.is_hidden AND a.published_date BETWEEN :start AND :end
        GROUP BY e.id, e.name, e.type ORDER BY mentions DESC, e.name, e.id LIMIT 10
        """,
        p,
    )
    profile["overlap"] = _rows(
        session,
        """
        WITH mine AS (
          SELECT DISTINCT a.story_id FROM core.articles a JOIN core.stories s ON s.id = a.story_id
          WHERE a.source_id = :sid AND NOT a.is_hidden
            AND s.published_date BETWEEN :start AND :end
            AND a.published_date BETWEEN :start AND CAST(:end AS date) + 3)
        SELECT src.slug, src.name, src.bias, count(DISTINCT a.story_id) AS shared
        FROM core.articles a JOIN mine USING (story_id)
        JOIN core.sources src ON src.id = a.source_id
        WHERE a.source_id <> :sid AND NOT a.is_hidden
          AND a.published_date BETWEEN :start AND CAST(:end AS date) + 3
        GROUP BY src.slug, src.name, src.bias ORDER BY shared DESC, src.slug LIMIT 8
        """,
        p,
    )
    _, profile["recent_stories"] = list_stories(
        session, Range(rng.start, rng.end, (slug,)), sort="latest", limit=8
    )
    return profile
