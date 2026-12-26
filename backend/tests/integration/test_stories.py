"""Stories: the CLUSTER stage, source ratings and the story / blindspot / source-profile API."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from gjurme.analytics import stories as st
from gjurme.analytics.stories import RELATED_POOL, FollowedOutlet, followed_on
from gjurme.api.app import create_app
from gjurme.api.routers import share
from gjurme.config import Settings
from gjurme.db.models import Article, ArticleTopic, Source, Story, Topic
from gjurme.enrichment.schema import EnrichmentOutput
from gjurme.enrichment.service import apply_output
from gjurme.ingestion.normalize import normalize_key, sha256_hex
from gjurme.quality.checks import check_story_backlog
from gjurme.sources.registry import Registry, SourceConfig, sync_sources
from gjurme.stories.clustering import (
    REFRESH_RECENT,
    ClusterParams,
    _load,
    _story_spans,
    cluster_pending,
    rebuild,
)
from gjurme.stories.evaluation import dumps, export_sample, load_sample, predict, score
from gjurme.stories.review import review_report
from gjurme.stories.row_cache import RowCache
from gjurme.taxonomy import TOPIC_BY_SLUG
from tests.integration.helpers import add_source

pytestmark = pytest.mark.integration
TZ = ZoneInfo("Europe/Tirane")
NOW = datetime.now(UTC).replace(microsecond=0)

# outlet -> (bias, factuality, ownership, country)
OUTLETS = {
    "majtas": ("left", "high", "private", "XK"),
    "qendra": ("center", "very_high", "public", "XK"),
    "djathtas": ("right", "mixed", "media_group", "XK"),
    "tirana": ("lean_right", "high", "private", "AL"),
    "pavleresuar": ("unrated", "unrated", "unknown", "MK"),
}


def rated_source(s: Session, slug: str) -> Source:
    bias, factuality, ownership, country = OUTLETS[slug]
    src = add_source(s, slug)
    src.bias, src.factuality, src.ownership, src.country = bias, factuality, ownership, country
    s.flush()
    return src


def article(
    s: Session,
    source: Source,
    title: str,
    at: datetime,
    *,
    excerpt: str | None = None,
    entities: list[tuple[str, str]] | None = None,
    countries: list[str] | None = None,
    topic: str = "politics",
    sentiment: str = "neutral",
    duplicate_of: int | None = None,
    estimated: bool = False,
) -> int:
    art = Article(
        source_id=source.id,
        url=f"https://{source.slug}.example.com/{sha256_hex(title, at.isoformat())[:12]}",
        canonical_url="x",
        url_hash=sha256_hex(title, at.isoformat(), source.slug),
        title=title,
        title_normalized=normalize_key(title),
        title_hash=sha256_hex(title),
        excerpt=excerpt,
        language="sq",
        published_at=at,
        published_at_estimated=estimated,
        published_date=at.astimezone(TZ).date(),
        content_hash=sha256_hex(title),
        duplicate_of_id=duplicate_of,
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
            sentiment_score={"negative": -0.5, "neutral": 0.0, "positive": 0.5}[sentiment],
            event_type="other",
            summary_en=f"Summary: {title}",
            summary_sq=f"Përmbledhje: {title}",
            entities=[{"name": n, "type": t} for n, t in (entities or [])],
            countries=countries or ["XK"],
            confidence=0.9,
        ),
    )
    return art.id


@pytest.fixture
def newsroom(db: sessionmaker[Session]) -> dict[str, Any]:
    """Three events covered by several outlets, plus look-alike headlines about other places."""
    ids: dict[str, Any] = {}
    t0 = NOW - timedelta(hours=10)
    with db() as s, s.begin():
        src = {slug: rated_source(s, slug) for slug in OUTLETS}
        # Event 1: the budget vote — four outlets, four wordings; the left did not cover it.
        budget = [
            (
                "qendra",
                "Kuvendi miraton buxhetin për vitin 2027",
                "Me 61 vota për, Kuvendi i Kosovës miratoi buxhetin e vitit 2027.",
            ),
            (
                "djathtas",
                "Miratohet buxheti i 2027-s, opozita voton kundër",
                "Kuvendi miratoi buxhetin me 61 vota; opozita kritikoi buxhetin.",
            ),
            (
                "tirana",
                "Buxheti 2027 kalon në Kuvend me 61 vota",
                "Deputetët e Kuvendit votuan buxhetin e vitit 2027.",
            ),
            (
                "pavleresuar",
                "Kuvendi i Kosovës voton buxhetin e vitit 2027",
                "Buxheti u miratua me 61 vota në Kuvend.",
            ),
        ]
        ids["budget"] = [
            article(
                s,
                src[slug],
                title,
                t0 + timedelta(minutes=30 * i),
                excerpt=excerpt,
                entities=[("Kuvendi", "organization")],
                topic="economy" if i else "politics",
                sentiment="positive" if i % 2 else "neutral",
            )
            for i, (slug, title, excerpt) in enumerate(budget)
        ]
        # Event 2: a fire in Prizren (left + right outlets) and a look-alike fire in Gjakovë.
        ids["fire_prizren"] = [
            article(
                s,
                src["majtas"],
                "Zjarr në një ndërtesë banimi në Prizren",
                t0 + timedelta(hours=1),
                excerpt="Zjarrfikësit e Prizrenit shuan zjarrin pa të lënduar.",
                entities=[("Prizren", "location")],
                topic="accidents_disasters",
                sentiment="negative",
            ),
            article(
                s,
                src["djathtas"],
                "Përfshihet nga zjarri një ndërtesë banimi në Prizren",
                t0 + timedelta(hours=2),
                excerpt="Zjarri në ndërtesën e banimit në Prizren u shua pa të lënduar.",
                entities=[("Prizren", "location")],
                topic="accidents_disasters",
                sentiment="negative",
            ),
        ]
        ids["fire_gjakove"] = article(
            s,
            src["qendra"],
            "Zjarr në një ndërtesë banimi në Gjakovë",
            t0 + timedelta(hours=3),
            excerpt="Zjarrfikësit e Gjakovës shuan zjarrin pa të lënduar.",
            entities=[("Gjakovë", "location")],
            topic="accidents_disasters",
            sentiment="negative",
        )
        # Event 3: about Albania, covered by three Kosovo outlets and no Albanian one.
        ids["tirana_story"] = [
            article(
                s,
                src[slug],
                title,
                t0 + timedelta(hours=4, minutes=10 * i),
                excerpt="Kryeministri shqiptar njoftoi reformën në Tiranë.",
                entities=[("Tiranë", "location")],
                countries=["AL"],
            )
            for i, (slug, title) in enumerate(
                [
                    ("majtas", "Tirana njofton reformën e re në arsim"),
                    ("qendra", "Reforma e re në arsim, njoftimi nga Tirana"),
                    ("djathtas", "Tirana prezanton reformën në arsim"),
                ]
            )
        ]
        # A near-verbatim copy (dedup L4) joins its original's story.
        ids["copy"] = article(
            s,
            src["majtas"],
            "VIDEO: Kuvendi miraton buxhetin për vitin 2027",
            t0 + timedelta(hours=5),
            entities=[("Kuvendi", "organization")],
            duplicate_of=ids["budget"][0],
        )
        # The same headline four days later is a different story (outside the 48 h window).
        ids["later"] = article(
            s,
            src["qendra"],
            "Kuvendi miraton buxhetin për vitin 2027",
            t0 - timedelta(days=4),
            excerpt="Me 61 vota për, Kuvendi i Kosovës miratoi buxhetin e vitit 2027.",
            entities=[("Kuvendi", "organization")],
        )
    return ids


def story_of(db: sessionmaker[Session], article_id: int) -> int | None:
    with db() as s:
        return s.scalar(select(Article.story_id).where(Article.id == article_id))


# =============================================================================================
# CLUSTER stage
# =============================================================================================
def test_clustering_groups_paraphrases_and_separates_lookalikes(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any]
) -> None:
    with db() as s:
        stats = cluster_pending(s, settings)
    assert stats.considered == 12
    budget = {story_of(db, i) for i in newsroom["budget"]}
    assert len(budget) == 1 and None not in budget
    assert story_of(db, newsroom["copy"]) in budget
    prizren = {story_of(db, i) for i in newsroom["fire_prizren"]}
    assert len(prizren) == 1
    assert story_of(db, newsroom["fire_gjakove"]) not in prizren | budget
    assert len({story_of(db, i) for i in newsroom["tirana_story"]}) == 1
    assert story_of(db, newsroom["later"]) not in budget  # outside the story window

    with db() as s:  # idempotent: nothing left to do
        assert cluster_pending(s, settings).considered == 0
        story = s.get(Story, budget.pop())
        assert story is not None
        assert story.primary_topic_id is not None
        assert story.published_date == story.first_published_at.astimezone(TZ).date()
        assert story.representative_article_id in newsroom["budget"] + [newsroom["copy"]]


LOOKALIKES = [  # (place a, place b, headline template)
    ("Prizren", "Gjakovë", "Zjarr në një ndërtesë banimi në {}"),
    ("Pejë", "Prizren", "Gjykata në {} dënon ish-zyrtarin për korrupsion"),
    ("Ferizaj", "Gjilan", "Aksident trafiku në {}, një i vdekur"),
]


def unanalysed(s: Session, source: Source, title: str, at: datetime, *, waited: bool) -> int:
    """An article whose analysis has not run (budget spent, kill switch): no entities yet."""
    art = Article(
        source_id=source.id,
        url=f"https://{source.slug}.example.com/{sha256_hex(title)[:12]}",
        canonical_url="x",
        url_hash=sha256_hex(title, source.slug),
        title=title,
        title_normalized=normalize_key(title),
        title_hash=sha256_hex(title),
        language="sq",
        published_at=at,
        published_date=at.astimezone(TZ).date(),
        content_hash=sha256_hex(title),
        ingested_at=at if waited else NOW,
    )
    s.add(art)
    s.flush()
    return art.id


def test_clustering_waits_for_the_analysis_and_keeps_lookalikes_apart_without_one(
    db: sessionmaker[Session], settings: Settings
) -> None:
    pairs: list[tuple[int, int]] = []
    with db() as s, s.begin():
        a, b, old = rated_source(s, "qendra"), rated_source(s, "djathtas"), add_source(s, "arkiv")
        # Earlier analyses typed the towns as places (the lexicon an unanalysed article uses).
        towns = sorted({p for pair in LOOKALIKES for p in pair[:2]})
        for i, town in enumerate(towns):
            title = f"Komuna e {town} hap tenderin për rrugët"
            article(s, old, title, NOW - timedelta(days=5, hours=i), entities=[(town, "location")])
        t = NOW - timedelta(hours=10)  # waited longer than STORY_ENRICHMENT_WAIT_MINUTES
        for i, (place_a, place_b, headline) in enumerate(LOOKALIKES):
            at = t + timedelta(hours=i)
            pairs.append(
                (
                    unanalysed(s, a, headline.format(place_a), at, waited=True),
                    unanalysed(
                        s, b, headline.format(place_b), at + timedelta(minutes=20), waited=True
                    ),
                )
            )
        fresh = unanalysed(s, a, "Protestë para Kuvendit për pagat", NOW, waited=False)
    with db() as s:
        stats = cluster_pending(s, settings)
    assert stats.considered == len(towns) + len(LOOKALIKES) * 2  # the fresh article waits
    for left, right in pairs:
        assert story_of(db, left) is not None
        assert story_of(db, left) != story_of(db, right)
    assert story_of(db, fresh) is None

    with db() as s, s.begin():  # its analysis arrives: the next run clusters it
        s.execute(update(Article).where(Article.id == fresh).values(enrichment_status="succeeded"))
    with db() as s:
        assert cluster_pending(s, settings).considered == 1
    assert story_of(db, fresh) is not None


def test_clustering_clears_a_backlog_a_day_at_a_time(
    db: sessionmaker[Session], settings: Settings
) -> None:
    """An outlet's back issues (days of headlines at once) are clustered in day-long batches,
    each committed; a time limit stops starting batches and the next run goes on."""
    days = 4
    ids: list[list[int]] = []
    with db() as s, s.begin():
        a, b = rated_source(s, "qendra"), rated_source(s, "djathtas")
        for d in range(days):
            at = NOW - timedelta(hours=26 * (days - d))  # a day and more apart
            title = f"Kuvendi miraton ligjin numër {d + 10} për rrugët"
            ids.append(
                [
                    article(s, a, title, at, entities=[("Kuvendi", "organization")]),
                    article(
                        s,
                        b,
                        title,
                        at + timedelta(minutes=30),
                        entities=[("Kuvendi", "organization")],
                    ),
                ]
            )
    with db() as s:  # a limit already spent: one batch (the oldest day), then stop
        stats = cluster_pending(s, settings, max_seconds=0.000001)
    assert stats.batches == 1 and stats.time_limited
    assert stats.considered == 2
    assert story_of(db, ids[0][0]) is not None and story_of(db, ids[1][0]) is None

    with db() as s:  # the next run, without a limit, clears the rest a day at a time
        stats = cluster_pending(s, settings, max_seconds=0)
    assert stats.considered == (days - 1) * 2 and stats.batches == days - 1
    assert not stats.time_limited
    for pair in ids:
        assert story_of(db, pair[0]) == story_of(db, pair[1]) is not None


def test_clustering_does_not_wait_when_analysis_is_turned_off(
    db: sessionmaker[Session], settings: Settings
) -> None:
    with db() as s, s.begin():
        fresh = unanalysed(s, add_source(s, "qendra"), "Protestë para Kuvendit", NOW, waited=False)
    with db() as s:
        cluster_pending(s, settings.model_copy(update={"enrichment_enabled": False}))
    assert story_of(db, fresh) is not None


def test_rebuild_reclusters_with_a_new_threshold(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any]
) -> None:
    with db() as s:
        cluster_pending(s, settings)
    since = (NOW - timedelta(days=2)).astimezone(TZ).date()
    strict = settings.model_copy(
        update={"story_pair_threshold": 0.99999, "story_group_threshold": 0.99999}
    )
    with db() as s:
        result = rebuild(s, strict, since)
    assert result["articles_released"] == 11  # everything but the article four days earlier
    assert result["stories_deleted"] >= 1
    # With an (absurdly) strict threshold, only the near-verbatim copy still joins a story.
    assert len({story_of(db, i) for i in newsroom["budget"]}) == 4


ARSIM = ("Ministria e Arsimit", "organization")
TIRANE = ("Tiranë", "location")
# Other news of the same days: the IDF weights come from everything loaded with the batch.
BACKGROUND = [
    ("Kuvendi miraton buxhetin për vitin 2027", "Me 61 vota për, Kuvendi miratoi buxhetin."),
    ("Mourinho tregon a do të ketë transferime te Real Madridi", "Trajneri foli për merkaton."),
    ("Sekuestrohen mbi 50 kilogramë marihuanë në Gjilan", "Policia arrestoi dy persona."),
    ("SHBA-ja pezullon sanksionet ndaj Rusisë", "Uashingtoni njoftoi pezullimin e sanksioneve."),
]


def background(s: Session, source: Source, at: datetime) -> None:
    for i, (title, excerpt) in enumerate(BACKGROUND):
        article(s, source, title, at + timedelta(minutes=i), excerpt=excerpt)


def test_later_reports_correct_an_early_guess(
    db: sessionmaker[Session], settings: Settings, client: TestClient
) -> None:
    """Two reports are first taken for one event; when more outlets have reported, the articles
    of the last two days are grouped again: the story keeps its id and its first event, the
    other event gets its own story, and a summary written from both is dropped."""
    t = NOW - timedelta(hours=6)
    buses = "Prishtina blen njëzet autobusë elektrikë për linjat e qytetit"
    crash = "Aksident i rëndë te rrethrrotullimi, plagosen katër persona"
    with db() as s, s.begin():
        background(s, add_source(s, "arkiv"), t - timedelta(hours=2))
        a, b, c = (rated_source(s, slug) for slug in ("majtas", "qendra", "djathtas"))
        first = [article(s, a, buses, t), article(s, b, f"{buses}, reagon opozita", t)]
        wrong = article(s, b, crash, t + timedelta(minutes=5))
    with db() as s:
        cluster_pending(s, settings)
    story_id = story_of(db, first[0])
    assert story_id is not None and story_of(db, first[1]) == story_id
    with db() as s, s.begin():  # the early guess: one story, already summarised
        s.execute(update(Article).where(Article.id == wrong).values(story_id=story_id))
        s.execute(
            update(Story)
            .where(Story.id == story_id)
            .values(
                summary_sq="Autobusë të rinj dhe një aksident.",
                summary_en="New buses and a crash.",
                summary_model="test",
                summary_at=NOW,
                summary_outlets=3,
            )
        )
    with db() as s, s.begin():
        later = article(s, c, f"{crash} në mesin e tyre një fëmijë", t + timedelta(minutes=30))
    with db() as s:
        stats = cluster_pending(s, settings)
    assert stats.articles_moved == 1
    assert {story_of(db, i) for i in first} == {story_id}
    assert story_of(db, wrong) == story_of(db, later) != story_id
    with db() as s:
        story = s.get(Story, story_id)
        assert story is not None
        assert story.summary_sq is None and story.summary_at is None
        assert story.representative_article_id in first
    assert client.get(f"/api/v1/stories/{story_id}").json()["article_count"] == 2

    with db() as s:  # and nothing moves again without news
        before = {r.id: r.story_id for r in s.execute(select(Article.id, Article.story_id))}
    with db() as s, s.begin():
        article(s, c, "Moti me shi gjatë gjithë fundjavës", t + timedelta(hours=1))
    with db() as s:
        assert cluster_pending(s, settings).articles_moved == 0
    with db() as s:
        after = {r.id: r.story_id for r in s.execute(select(Article.id, Article.story_id))}
    assert {i: after[i] for i in before} == before


PROTEST = [  # (outlet, headline, excerpt): a first report, a later one, two that report both
    (
        "majtas",
        "Studentët protestojnë para Ministrisë së Arsimit në Tiranë",
        "Qindra studentë u mblodhën para Ministrisë së Arsimit, duke kërkuar dorëheqjen e "
        "ministres.",
        [ARSIM, TIRANE],
    ),
    (
        "qendra",
        "Policia hedh gaz lotsjellës, protestuesit shpërndahen në Tiranë",
        "Policia hodhi gaz lotsjellës ndaj protestuesve dhe i shpërndau nga sheshi.",
        [TIRANE],
    ),
    (
        "djathtas",
        "Gaz lotsjellës ndaj studentëve që protestojnë para Ministrisë së Arsimit",
        "Policia hodhi gaz lotsjellës ndaj studentëve para Ministrisë së Arsimit në Tiranë.",
        [ARSIM, TIRANE],
    ),
    (
        "majtas",
        "Protesta e studentëve në Tiranë: policia përdor gaz lotsjellës para Ministrisë së Arsimit",
        "Studentët që kërkojnë dorëheqjen e ministres u shpërndanë me gaz lotsjellës nga policia.",
        [ARSIM, TIRANE],
    ),
]


def test_reports_of_two_stories_merge_them_and_the_old_link_follows(
    db: sessionmaker[Session], settings: Settings, client: TestClient
) -> None:
    """The first two reports share too little (0.16) and start two stories. One report that fits
    both is not enough to merge them, a second one is. The merged story's link opens the one it
    joined."""
    t = NOW - timedelta(hours=6)
    ids = []
    with db() as s, s.begin():
        background(s, add_source(s, "arkiv"), t - timedelta(hours=2))
        for i, (slug, title, excerpt, entities) in enumerate(PROTEST[:2]):
            src = rated_source(s, slug)
            at = t + timedelta(minutes=20 * i)
            ids.append(article(s, src, title, at, excerpt=excerpt, entities=entities))
    with db() as s:
        cluster_pending(s, settings)
    one, other = story_of(db, ids[0]), story_of(db, ids[1])
    assert one is not None and other is not None and one != other

    merges = []
    for i, (slug, title, excerpt, entities) in enumerate(PROTEST[2:], 2):
        with db() as s, s.begin():
            src = s.scalars(select(Source).where(Source.slug == slug)).first()
            src = src or rated_source(s, slug)
            at = t + timedelta(minutes=20 * i)
            ids.append(article(s, src, title, at, excerpt=excerpt, entities=entities))
        with db() as s:
            merges.append(cluster_pending(s, settings).stories_merged)
    assert merges == [0, 1]
    # the story with more articles keeps its id, the other one points at it
    (first,) = {story_of(db, i) for i in ids}
    assert first in (one, other)
    second = other if first == one else one
    with db() as s:
        gone = s.get(Story, second)
        assert gone is not None and gone.merged_into_id == first
        assert gone.representative_article_id is None

    merged = client.get(f"/api/v1/stories/{second}").json()
    assert merged["id"] == first and merged["article_count"] == 4
    preview = client.get(f"/api/share/stories/{second}")
    assert preview.status_code == 200
    assert f'content="http://localhost:5173/stories/{first}"' in preview.text
    feed = client.get("/api/v1/stories", params={"days": 3, "min_sources": 1}).json()
    assert second not in {item["id"] for item in feed["items"]}

    # a later merge re-points the old link too: no chains
    with db() as s, s.begin():
        s.execute(update(Story).where(Story.id == first).values(merged_into_id=None))
        third = Story(
            first_published_at=t, last_published_at=t, published_date=t.astimezone(TZ).date()
        )
        s.add(third)
        s.flush()
        s.execute(update(Article).where(Article.story_id == first).values(story_id=third.id))
        s.execute(update(Story).where(Story.id == first).values(merged_into_id=third.id))
        s.execute(
            update(Story).where(Story.merged_into_id == first).values(merged_into_id=third.id)
        )
        third_id = third.id
    assert client.get(f"/api/v1/stories/{second}").json()["id"] == third_id


def test_a_report_of_two_lookalike_stories_does_not_merge_them(
    db: sessionmaker[Session], settings: Settings
) -> None:
    """A round-up of the Prizren and Gjakovë fires matches both (0.87); the stories name
    different towns, so they stay apart and the round-up joins one of them."""
    t = NOW - timedelta(hours=6)
    with db() as s, s.begin():
        background(s, add_source(s, "arkiv"), t - timedelta(hours=2))
        fires = [
            article(
                s,
                rated_source(s, slug),
                f"Zjarr në një ndërtesë banimi në {town}",
                t + timedelta(minutes=20 * i),
                excerpt=f"Zjarrfikësit e {town} shuan zjarrin në ndërtesën e banimit.",
                entities=[(town, "location")],
            )
            for i, (slug, town) in enumerate((("majtas", "Prizren"), ("qendra", "Gjakovë")))
        ]
        roundup = article(
            s,
            rated_source(s, "djathtas"),
            "Dy zjarre në ndërtesa banimi, në Prizren dhe në Gjakovë",
            t + timedelta(minutes=40),
            excerpt="Zjarrfikësit shuan zjarret në ndërtesat e banimit në Prizren dhe Gjakovë.",
            entities=[("Prizren", "location"), ("Gjakovë", "location")],
        )
    with db() as s:
        stats = cluster_pending(s, settings)
    assert stats.stories_merged == 0
    assert story_of(db, fires[0]) != story_of(db, fires[1])
    assert story_of(db, roundup) in {story_of(db, fires[0]), story_of(db, fires[1])}


def test_clustering_reads_only_the_words_of_an_excerpt_it_uses(
    db: sessionmaker[Session],
) -> None:
    from gjurme.stories.similarity import EXCERPT_MAX_WORDS, tokens

    excerpt = " ".join(f"fjala{i} – Prishtinë," for i in range(300))  # 900 words, 1 in 3 a dash
    with db() as s:
        src = add_source(s, "gjate")
        long_id = article(s, src, "Kuvendi miraton buxhetin", NOW, excerpt=excerpt)
        none_id = article(s, src, "Qeveria takim me sindikatat", NOW)
        s.commit()
        rows = {r.id: r for r in _load(s, NOW - timedelta(hours=1), NOW + timedelta(hours=1))}
    loaded = rows[long_id].doc.excerpt
    assert loaded is not None and len(loaded) < len(excerpt) / 4
    assert tokens(loaded, max_words=EXCERPT_MAX_WORDS) == tokens(
        excerpt, max_words=EXCERPT_MAX_WORDS
    )
    assert rows[none_id].doc.excerpt is None


def reused(before: RowCache, after: RowCache) -> set[int]:
    """The chunks the second load took from the cache instead of the database."""
    return {n for n, chunk in after.chunks.items() if before.chunks.get(n) is chunk}


def test_the_row_cache_gives_a_full_loads_rows_and_downloads_only_what_changed(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any], tmp_path: Path
) -> None:
    days = (NOW - timedelta(days=6), NOW + timedelta(days=1))
    path = tmp_path / "rows.json"
    with db() as s:
        cluster_pending(s, settings)
        written = RowCache(path)
        _load(s, *days, written)
        written.save()

        first = RowCache(path)
        assert first.chunks == written.chunks and len(first.chunks) > 5
        same = RowCache(path)
        same.chunks = dict(first.chunks)
        assert _load(s, *days, same) == _load(s, *days)
        assert reused(first, same) == set(first.chunks)  # nothing changed: no article sent

        # Each value the stage reads, changed on one article; one article gone, one new.
        story, title, name, hidden = (
            newsroom[k] for k in ("later", "copy", "fire_gjakove", "tirana_story")
        )
        s.execute(update(Article).where(Article.id == story).values(story_id=None))
        s.execute(update(Article).where(Article.id == title).values(title="Titull i ndryshuar"))
        s.execute(text("DELETE FROM core.article_entities WHERE article_id = :a"), {"a": name})
        s.execute(update(Article).where(Article.id == hidden[0]).values(excerpt="Fjalë të tjera."))
        source = s.scalars(select(Source)).first()
        assert source is not None
        new = article(s, source, "Një lajm i ri", NOW - timedelta(days=2))
        changed = {story, title, name, hidden[0], new}
        s.flush()

        after = RowCache(path)
        after.chunks = dict(first.chunks)
        assert _load(s, *days, after) == _load(s, *days)
        sent = set(after.chunks) - reused(first, after)
        assert {r.id for n in sent for r in after.chunks[n].rows} >= changed
        assert sent == {n for n, c in after.chunks.items() if changed & {r.id for r in c.rows}}


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        '{"format": 1, "chunks": []}',
        '{"format": 1, "chunks": {"5": ["d", [[1]]]}}',
        '{"format": 0, "chunks": {}}',
    ],
)
def test_a_damaged_or_older_row_cache_only_costs_a_full_load(
    db: sessionmaker[Session],
    settings: Settings,
    newsroom: dict[str, Any],
    tmp_path: Path,
    content: str,
) -> None:
    path = tmp_path / "cache" / "rows.json"
    path.parent.mkdir()
    path.write_text(content, encoding="utf-8")
    cached = settings.model_copy(update={"cluster_cache_path": path})
    with db() as s:
        assert cluster_pending(s, cached).considered == 12
    assert len({story_of(db, i) for i in newsroom["budget"]}) == 1
    held = {r.id for chunk in RowCache(path).chunks.values() for r in chunk.rows}
    assert held >= set(newsroom["budget"])  # and it is whole again for the next run


def test_an_unwritable_row_cache_does_not_fail_the_run(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any], tmp_path: Path
) -> None:
    (tmp_path / "file").write_text("")
    cached = settings.model_copy(update={"cluster_cache_path": tmp_path / "file" / "rows.json"})
    with db() as s:
        assert cluster_pending(s, cached).considered == 12


def test_clustering_run_by_run_with_the_cache_gives_the_same_stories(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any], tmp_path: Path
) -> None:
    """The same arrivals twice, once with the cache: every article ends in the same group."""
    cached = settings.model_copy(update={"cluster_cache_path": tmp_path / "rows.json"})
    results = []
    for variant in (settings, cached):
        with db() as s:
            s.execute(update(Article).values(story_id=None))
            s.execute(text("DELETE FROM core.stories"))
            order = list(s.scalars(select(Article.id).order_by(Article.published_at)))
            hidden = {i: s.get_one(Article, i).published_at for i in order[6:]}
            for i in hidden:  # not there yet for the first run
                s.execute(
                    update(Article)
                    .where(Article.id == i)
                    .values(published_at=NOW - timedelta(days=300))
                )
            s.commit()
            cluster_pending(s, variant)
            for i, at in hidden.items():
                s.execute(
                    update(Article).where(Article.id == i).values(published_at=at, story_id=None)
                )
                s.commit()
                cluster_pending(s, variant)
            stories = s.execute(select(Article.story_id, Article.id)).all()
        groups: dict[int | None, set[int]] = {}
        for story, member in stories:
            groups.setdefault(story, set()).add(member)
        results.append({frozenset(g) for g in groups.values()})
    assert results[0] == results[1] and len(results[0]) > 3


def test_story_spans_are_the_stored_ones_also_beyond_the_loaded_days(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any]
) -> None:
    with db() as s:
        cluster_pending(s, settings)
        budget = s.get_one(Article, newsroom["budget"][0]).story_id
        long_ago = NOW - timedelta(days=3)  # this story began before the days loaded below
        s.execute(update(Story).where(Story.id == budget).values(first_published_at=long_ago))
        rows = _load(s, NOW - timedelta(days=2), NOW + timedelta(days=1))
        spans = _story_spans(s, rows)
        stored = {
            st.id: (st.first_published_at, st.last_published_at)
            for st in s.scalars(select(Story).where(Story.id.in_(spans)))
        }
    assert spans == stored and budget in spans and spans[budget][0] == long_ago
    assert _story_spans(s, []) == {}


def test_a_run_refreshes_recent_stories_and_leaves_old_ones(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any]
) -> None:
    with db() as s:
        cluster_pending(s, settings)
        recent = s.get_one(Article, newsroom["budget"][0]).story_id
        old = s.get_one(Article, newsroom["later"]).story_id
        s.execute(update(Story).values(representative_article_id=None))
        s.execute(
            update(Story)
            .where(Story.id == old)
            .values(last_published_at=NOW - REFRESH_RECENT - timedelta(days=1))
        )
        s.commit()
        assert cluster_pending(s, settings).considered == 0
        s.expire_all()
        assert s.get_one(Story, recent).representative_article_id is not None
        assert s.get_one(Story, old).representative_article_id is None


def test_review_report_lists_stories_weak_members_and_near_misses(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any]
) -> None:
    with db() as s:
        cluster_pending(s, settings)
    with db() as s:
        report = review_report(s, settings, hours=48)
    assert "### Multi-outlet stories" in report and "outlets" in report
    assert "`qendra` Kuvendi miraton buxhetin për vitin 2027" in report
    assert "### Weakest members" in report
    # the Gjakovë fire is the closest miss of the Prizren fire, kept apart by its town
    near = report.split("### Near misses")[1]
    assert "| town or age |" in near and "Gjakovë" in near
    assert "kritikoi" not in report  # headlines only, never excerpts


def test_story_sample_exports_derived_data_and_scores_like_the_stored_stories(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any], tmp_path: Path
) -> None:
    with db() as s:
        cluster_pending(s, settings)
    with db() as s:
        s.execute(update(Article).values(feed_categories=["Politikë"]))
        sample = export_sample(s, hours=48)
    articles = sample["articles"]
    assert all(a["categories"] == ["Politikë"] for a in articles)
    assert [a["id"] for a in articles] == list(range(1, len(articles) + 1))
    budget = [a for a in articles if a["title"] == "Buxheti 2027 kalon në Kuvend me 61 vota"]
    assert len(budget) == 1
    # the excerpt as its content words, sorted; never its text (ADR-003)
    assert budget[0]["words"] == ["2027", "buxhetin", "deputetet", "kuvendit", "votuan"]
    assert "excerpt" not in budget[0] and budget[0]["orgs"] == ["Kuvendi"]
    dumped = json.dumps(sample, ensure_ascii=False)
    assert "opozita kritikoi" not in dumped and "Me 61 vota për" not in dumped
    assert all(a["story"] is not None for a in articles)

    # Labelled with the stories the database holds, the sample scores perfectly: the evaluation
    # clusters exactly as the CLUSTER stage does, from the derived data alone.
    for a in articles:
        a["event"] = f"s{a.pop('story')}"
    path = tmp_path / "newsroom.json"
    path.write_text(dumps(sample), "utf-8")
    labelled = load_sample(path)
    scores = score(labelled.articles, predict(labelled, ClusterParams.from_settings(settings)))
    assert scores.true_pairs > 0 and scores.precision == scores.recall == 1.0


def test_story_backlog_check(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any]
) -> None:
    with db() as s, s.begin():
        s.execute(update(Article).values(ingested_at=NOW - timedelta(hours=3)))
        assert check_story_backlog(s).observed == 12
    with db() as s:
        cluster_pending(s, settings)
    with db() as s, s.begin():
        result = check_story_backlog(s)
    assert result.status == "pass" and result.observed == 0
    with db() as s, s.begin():  # waiting for its analysis is not a backlog, yet
        waiting = unanalysed(s, add_source(s, "arkiv"), "Protestë", NOW, waited=False)
        s.execute(
            update(Article)
            .where(Article.id == waiting)
            .values(ingested_at=NOW - timedelta(hours=3))
        )
        assert check_story_backlog(s).observed == 0
        s.execute(
            update(Article)
            .where(Article.id == waiting)
            .values(ingested_at=NOW - timedelta(hours=9))
        )
        assert check_story_backlog(s).observed == 1


# =============================================================================================
# Registry ratings
# =============================================================================================
def test_ratings_need_a_basis_and_valid_values() -> None:
    base = {
        "slug": "x-source",
        "name": "X",
        "homepage_url": "https://x.example.com/",
        "language": "sq",
        "country": "XK",
    }
    with pytest.raises(ValidationError, match="ratings_note"):
        SourceConfig(**base, enabled=False, bias="left")
    with pytest.raises(ValidationError, match="bias must be one of"):
        SourceConfig(**base, enabled=False, bias="far_left", ratings_note="x")
    with pytest.raises(ValidationError, match="ownership must be one of"):
        SourceConfig(**base, enabled=False, ownership="oligarch")
    ok = SourceConfig(**base, enabled=False, ownership="nonprofit", owner="BIRN")
    assert ok.bias == "unrated" and ok.factuality == "unrated"


def test_sync_writes_and_updates_ratings(session: Session) -> None:
    cfg = {
        "slug": "rated",
        "name": "Rated",
        "homepage_url": "https://rated.example.com/",
        "feed_url": "https://rated.example.com/feed/",
        "language": "sq",
        "country": "XK",
    }
    sync_sources(session, Registry(sources=[SourceConfig(**cfg)]))
    row = session.scalar(select(Source).where(Source.slug == "rated"))
    assert row is not None and (row.bias, row.ownership) == ("unrated", "unknown")
    assert row.show_images
    assert (
        sync_sources(session, Registry(sources=[SourceConfig(**cfg, images=False)]))["updated"] == 1
    )
    session.refresh(row)
    assert not row.show_images
    sync_sources(session, Registry(sources=[SourceConfig(**cfg)]))
    rated = SourceConfig(
        **cfg, bias="center", factuality="high", ownership="private", ratings_note="Review 2026"
    )
    assert sync_sources(session, Registry(sources=[rated]))["updated"] == 1
    session.refresh(row)
    assert (row.bias, row.factuality, row.ownership, row.ratings_note) == (
        "center",
        "high",
        "private",
        "Review 2026",
    )


# =============================================================================================
# API
# =============================================================================================
@pytest.fixture
def client(db: sessionmaker[Session], settings: Settings) -> TestClient:
    app_settings = settings.model_copy(
        update={
            "api_cache_ttl_seconds": 0,
            "rate_limit_per_minute": 10_000,
            "rate_limit_search_per_minute": 10_000,
        }
    )
    return TestClient(create_app(app_settings, db))


@pytest.fixture
def clustered(
    db: sessionmaker[Session], settings: Settings, newsroom: dict[str, Any]
) -> dict[str, Any]:
    with db() as s:
        cluster_pending(s, settings)
    return {**newsroom, "budget_story": story_of(db, newsroom["budget"][0])}


def test_story_feed_coverage_and_filters(client: TestClient, clustered: dict[str, Any]) -> None:
    body = client.get("/api/v1/stories", params={"days": 3, "min_sources": 2}).json()
    assert body["total"] == 3  # budget, Prizren fire, Tirana reform
    top = body["items"][0]
    assert top["id"] == clustered["budget_story"]
    # four outlets' paraphrases + the left outlet's near-verbatim copy
    assert (top["source_count"], top["article_count"]) == (5, 5)
    assert top["coverage"]["bias"] == {"left": 1, "center": 1, "right": 2, "unrated": 1}
    assert top["coverage"]["factuality"] == {"high": 3, "mixed": 1, "low": 0, "unrated": 1}
    assert top["coverage"]["region"] == {"XK": 3, "AL": 1, "MK": 1}
    assert top["coverage"]["ownership"]["media_group"] == 1
    assert top["first_source_slug"] == "qendra"
    assert sum(top["tone"].values()) == 5
    assert {s["slug"] for s in top["sources"]} == {
        "qendra",
        "djathtas",
        "tirana",
        "pavleresuar",
        "majtas",
    }

    latest = client.get("/api/v1/stories", params={"days": 3, "sort": "latest"}).json()
    times = [i["last_published_at"] for i in latest["items"]]
    assert times == sorted(times, reverse=True)
    searched = client.get("/api/v1/stories", params={"days": 3, "q": "zjarr"}).json()
    assert {i["title"] for i in searched["items"]} >= {"Zjarr në një ndërtesë banimi në Gjakovë"}
    assert all("zjarr" in normalize_key(i["title"]) for i in searched["items"])
    albania = client.get("/api/v1/stories", params={"days": 3, "country": "AL"}).json()
    assert [i["id"] for i in albania["items"]] == [clustered["budget_story"]]
    by_source = client.get("/api/v1/stories", params={"days": 3, "source": "tirana"}).json()
    assert by_source["total"] == 1
    by_topic = client.get("/api/v1/stories", params={"days": 3, "topic": "economy"}).json()
    assert [i["id"] for i in by_topic["items"]] == [clustered["budget_story"]]
    assert client.get("/api/v1/stories", params={"country": "Kosovo"}).status_code == 422


def test_hidden_articles_leave_story_counts(
    client: TestClient, db: sessionmaker[Session], clustered: dict[str, Any]
) -> None:
    with db() as s, s.begin():
        s.execute(
            update(Article)
            .where(Article.id == clustered["budget"][3])
            .values(is_hidden=True, hidden_reason="takedown")
        )
    detail = client.get(f"/api/v1/stories/{clustered['budget_story']}").json()
    assert detail["source_count"] == 4
    assert detail["coverage"]["bias"]["unrated"] == 0
    assert clustered["budget"][3] not in {a["id"] for a in detail["articles"]}


def test_story_detail(client: TestClient, clustered: dict[str, Any]) -> None:
    resp = client.get(f"/api/v1/stories/{clustered['budget_story']}")
    assert resp.status_code == 200
    body = resp.json()
    articles = body["articles"]
    assert [a["is_first"] for a in articles].count(True) == 1 and articles[0]["is_first"]
    assert articles[0]["source_slug"] == "qendra" and articles[0]["source_bias"] == "center"
    assert [a["published_at"] for a in articles] == sorted(a["published_at"] for a in articles)
    assert any(e["name"] == "Kuvendi" and e["articles"] == 5 for e in body["entities"])
    assert {t["slug"] for t in body["topics"]} == {"politics", "economy"}
    assert '"excerpt"' not in resp.text and "kritikoi" not in resp.text  # excerpts never leak
    assert client.get("/api/v1/stories/999999").status_code == 404
    assert client.get("/api/v1/stories/0").status_code == 422


def test_story_photo_is_an_outlets_own_unless_it_opted_out(
    client: TestClient, db: sessionmaker[Session], clustered: dict[str, Any]
) -> None:
    story_id = clustered["budget_story"]
    # the lead article has no photo: the first one an outlet gave stands in
    later = clustered["budget"][2]
    with db() as s, s.begin():
        s.execute(
            update(Article).where(Article.id == later).values(image_url="https://cdn.example/b.jpg")
        )
        owner = s.scalar(select(Article.source_id).where(Article.id == later))
    detail = client.get(f"/api/v1/stories/{story_id}").json()
    assert detail["image_url"] == "https://cdn.example/b.jpg"
    shown = {a["id"]: a["image_url"] for a in detail["articles"]}
    assert shown[later] == "https://cdn.example/b.jpg"
    feed = client.get("/api/v1/stories", params={"days": 3}).json()["items"]
    assert next(i for i in feed if i["id"] == story_id)["image_url"] == "https://cdn.example/b.jpg"
    # the outlet asks for its photos not to be shown: gone at once, stored rows untouched
    with db() as s, s.begin():
        s.execute(update(Source).where(Source.id == owner).values(show_images=False))
    detail = client.get(f"/api/v1/stories/{story_id}").json()
    assert detail["image_url"] is None
    assert all(a["image_url"] is None for a in detail["articles"])


def follow_another(db: sessionmaker[Session], like: str, name: str) -> None:
    """Follow one more outlet, rated and based like ``like``, that has had news for 20 days."""
    with db() as s, s.begin():
        src = add_source(s, name)
        src.bias, src.factuality, src.ownership, src.country = OUTLETS[like]
        for days in (20, 5):
            article(s, src, f"Lajm i vjetër i {name}, {days}", NOW - timedelta(days=days))


def test_blindspots(
    client: TestClient, db: sessionmaker[Session], clustered: dict[str, Any]
) -> None:
    # Two Albanian outlets are too few to speak for Albania's (ADR-040); the third makes it a claim.
    follow_another(db, "tirana", "durresi")
    before = client.get("/api/v1/stories/blindspots", params={"days": 3, "kind": "region"}).json()
    assert before["items"] == []
    follow_another(db, "tirana", "vlora")
    client.app.state.cache.clear()  # type: ignore[attr-defined]
    body = client.get("/api/v1/stories/blindspots", params={"days": 3}).json()
    assert "Perspective blindspot" in body["method"]
    assert body["min_followed"] == 3
    assert body["followed"] == {"left": 1, "center": 1, "right": 4, "unrated": 1}
    found = {i["id"]: i["blindspots"] for i in body["items"]}
    # Budget: rated outlets = 1 left (the copy), 1 center, 2 right → right 50%: no blindspot.
    assert clustered["budget_story"] not in found
    tirana_story = client.get(f"/api/v1/articles/{clustered['tirana_story'][0]}").json()
    # About Albania (every article names AL), three Kosovo outlets, no Albanian outlet covered it.
    claim = {"kind": "region", "missing": "AL", "followed": 3}
    assert claim in found[tirana_story["story_id"]]
    only_perspective = client.get(
        "/api/v1/stories/blindspots", params={"days": 3, "kind": "perspective"}
    ).json()
    assert all(
        b["kind"] == "perspective" for i in only_perspective["items"] for b in i["blindspots"]
    )


def test_perspective_blindspot(
    client: TestClient, db: sessionmaker[Session], settings: Settings, clustered: dict[str, Any]
) -> None:
    # Without the left outlet's copy, the budget story is a blindspot for the left …
    follow_another(db, "majtas", "majtas-2")
    with db() as s, s.begin():
        s.execute(
            update(Article)
            .where(Article.story_id == clustered["budget_story"])
            .where(Article.source_id.in_(select(Source.id).where(Source.slug == "majtas")))
            .values(is_hidden=True)
        )

    def claims() -> list[dict[str, Any]]:
        client.app.state.cache.clear()  # type: ignore[attr-defined]
        body = client.get("/api/v1/stories/blindspots", params={"days": 3}).json()
        found = {i["id"]: i["blindspots"] for i in body["items"]}
        return found.get(clustered["budget_story"], [])

    # … but two left outlets are too few to speak for the left (ADR-040)
    assert claims() == []
    detail = client.get(f"/api/v1/stories/{clustered['budget_story']}").json()
    assert detail["blindspots"] == [] and detail["followed"]["left"] == 2
    # rated: center 1, right 2 → right 67% ≥ 60%, left 0% ≤ 15%, of three followed
    follow_another(db, "majtas", "majtas-3")
    assert claims() == [{"kind": "perspective", "missing": "left", "followed": 3}]


def test_an_outlet_misses_only_the_stories_of_its_own_time() -> None:
    """Followed from its first article until a week after its last: an outlet added later, or
    whose feed has died, did not choose to leave a story out."""
    day = date(2026, 12, 10)
    outlets = [
        FollowedOutlet("left", "AL", since=date(2026, 11, 1), until=day),
        FollowedOutlet("lean_left", "AL", since=day, until=date(2026, 12, 20)),
        FollowedOutlet("left", "AL", since=date(2026, 12, 11), until=date(2026, 12, 20)),
        FollowedOutlet("left", "AL", since=date(2026, 11, 1), until=date(2026, 12, 3)),
        FollowedOutlet("left", "AL", since=date(2026, 11, 1), until=date(2026, 12, 2)),
    ]
    followed = followed_on(outlets, day)
    assert followed.bias == {"left": 3, "center": 0, "right": 0, "unrated": 0}
    assert followed.region == {"AL": 3}


def test_article_links_to_its_story(client: TestClient, clustered: dict[str, Any]) -> None:
    detail = client.get(f"/api/v1/articles/{clustered['budget'][1]}").json()
    assert detail["story_id"] == clustered["budget_story"]
    # "Same story elsewhere" now lists the other outlets' paraphrases, not only verbatim copies.
    assert {r["id"] for r in detail["related"]} >= set(clustered["budget"]) - {
        clustered["budget"][1]
    }
    listed = client.get("/api/v1/articles", params={"days": 3}).json()["items"]
    assert all(a["story_id"] is not None for a in listed)


def test_source_profile_and_compare(client: TestClient, clustered: dict[str, Any]) -> None:
    resp = client.get("/api/v1/sources/qendra", params={"days": 7})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["bias"], body["factuality"], body["ownership"]) == (
        "center",
        "very_high",
        "public",
    )
    assert body["first_reports"] >= 1  # it published the budget story first
    assert body["stories"] == 4  # budget, Gjakovë fire, Tirana reform, the older budget vote
    assert body["exclusives"] == 2  # the Gjakovë fire and the vote four days earlier
    assert 0 < body["coverage_share"] <= 1
    assert {o["slug"] for o in body["overlap"]} >= {"djathtas", "tirana"}
    assert all(
        "qendra" in {x["slug"] for x in story["sources"]} for story in body["recent_stories"]
    )
    assert client.get("/api/v1/sources/does-not-exist").status_code == 404

    rows = {r["slug"]: r for r in client.get("/api/v1/sources", params={"days": 7}).json()}
    assert rows["qendra"]["bias"] == "center" and rows["qendra"]["first_reports"] >= 1
    assert rows["pavleresuar"]["bias"] == "unrated"
    assert rows["djathtas"]["stories"] == 3


def test_link_preview_carries_the_story_and_escapes_it(
    client: TestClient, db: sessionmaker[Session], clustered: dict[str, Any]
) -> None:
    story_id = clustered["budget_story"]
    resp = client.get(f"/api/share/stories/{story_id}")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/html")
    assert resp.headers["cache-control"] == "public, max-age=300"
    detail = client.get(f"/api/v1/stories/{story_id}").json()
    assert (
        f'<meta property="og:url" content="http://localhost:5173/stories/{story_id}">' in resp.text
    )
    assert f"{detail['source_count']} media e raportuan këtë lajm: " in resp.text
    assert '<html lang="sq">' in resp.text
    # the Albanian summary leads; the English one never appears in an Albanian preview
    assert 'content="Përmbledhje: ' in resp.text and "Summary:" not in resp.text
    assert "kritikoi" not in resp.text  # metadata only: never excerpt text
    assert "og:title" in resp.text and escape_attr(detail["title"]) in resp.text

    # a hostile headline is text, never markup
    with db() as s, s.begin():
        s.execute(
            update(Article)
            .where(Article.story_id == story_id)
            .values(title='Buxheti "><script>alert(1)</script>')
        )
    hostile = client.get(f"/api/share/stories/{story_id}").text
    assert "<script>" not in hostile and "&lt;script&gt;" in hostile
    assert hostile.count("</script>") == 1  # the breadcrumbs' own
    assert "alert(1)" in breadcrumbs(hostile)[-1]["name"]

    missing = client.get("/api/share/stories/999999")
    assert missing.status_code == 404 and 'content="http://localhost:5173/"' in missing.text
    assert '<meta name="robots" content="noindex">' in missing.text


def breadcrumbs(page: str) -> list[dict[str, Any]]:
    [data] = re.findall(r'<script type="application/ld\+json">(.*?)</script>', page)
    steps: list[dict[str, Any]] = json.loads(data)["itemListElement"]
    return steps


def test_search_engines_read_what_the_app_shows(
    client: TestClient, db: sessionmaker[Session], clustered: dict[str, Any]
) -> None:
    """ADR-045. The same comparison against the rendered page: frontend/e2e/seo.spec.ts."""
    story_id = clustered["budget_story"]
    resp = client.get(f"/api/share/search/stories/{story_id}")
    page = resp.text
    assert resp.status_code == 200 and "User-Agent" in resp.headers["vary"]
    assert "x-robots-tag" not in resp.headers and "noindex" not in page
    # a browser taken for a crawler would come back here without end
    assert "http-equiv" not in page and "refresh" not in resp.headers

    story = client.get(f"/api/v1/stories/{story_id}").json()
    site = "http://localhost:5173"
    assert f'<link rel="canonical" href="{site}/stories/{story_id}">' in page
    assert f"<title>{escape_attr(story['title'])} · GJURMË</title>" in page
    assert len(story["articles"]) > 1
    for a in story["articles"]:
        link = f'<a href="{escape_attr(a["url"])}">{escape_attr(a["title"])}</a>'
        assert f'<a href="{site}/sources/{a["source_slug"]}">{a["source_name"]}</a>: {link}' in page
    first = next(a for a in story["articles"] if a["is_first"])
    assert f'pari nga <a href="{site}/sources/{first["source_slug"]}">' in page
    for topic in story["topics"]:
        assert f'<a href="{site}/topics/{topic["slug"]}">' in page
    for entity in story["entities"]:
        assert f'<a href="{site}/entities/{entity["id"]}">' in page
    for other in story["related"]:
        assert f'<a href="{site}/stories/{other["id"]}">' in page
    assert escape_attr(story["summary_sq"]) in page and "(përmbledhje nga AI)" in page
    steps = breadcrumbs(page)
    assert steps[0]["item"] == f"{site}/" and steps[-1]["name"] == story["title"]
    assert [s["position"] for s in steps] == list(range(1, len(steps) + 1))

    assert client.get("/api/share/search/stories/999999").status_code == 404

    # only a web address becomes a link
    with db() as s, s.begin():
        s.execute(
            update(Article).where(Article.story_id == story_id).values(url="javascript:alert(1)")
        )
    unsafe = client.get(f"/api/share/search/stories/{story_id}").text
    assert "javascript:" not in unsafe and escape_attr(story["title"]) in unsafe


def test_an_unknown_topic_is_left_out_as_in_the_app(
    client: TestClient, db: sessionmaker[Session], clustered: dict[str, Any]
) -> None:
    """The keyword rules' "other" means "not sure" (ADR-046)."""
    story_id = clustered["budget_story"]
    assert "/topics/" in client.get(f"/api/share/search/stories/{story_id}").text
    other = TOPIC_BY_SLUG["other"].id
    with db() as s, s.begin():
        s.execute(update(Story).where(Story.id == story_id).values(primary_topic_id=other))
        ids = s.scalars(select(Article.id).where(Article.story_id == story_id)).all()
        s.execute(delete(ArticleTopic).where(ArticleTopic.article_id.in_(ids)))
        s.execute(
            update(Article).where(Article.story_id == story_id).values(primary_topic_id=other)
        )
        for art in s.scalars(select(Article).where(Article.story_id == story_id)):
            s.add(
                ArticleTopic(
                    article_id=art.id,
                    topic_id=other,
                    is_primary=True,
                    published_date=art.published_date,
                )
            )
    client.app.state.cache.clear()  # type: ignore[attr-defined]
    page = client.get(f"/api/share/search/stories/{story_id}").text
    assert "Kush e raportoi" in page and "/topics/other" not in page and "Tjetër" not in page
    assert len(breadcrumbs(page)) == 2


def test_the_crawlers_page_labels_a_summary_as_the_app_does() -> None:
    def line(**story: Any) -> str:
        return share._summary_line({"summary_en": None, "summary_sq": None, **story})

    whole = {"summary_scope": "story", "summary_outlets": 3}
    of_three = "(përmbledhje nga AI e raportimeve të 3 mediave; mund të ketë gabime, lexoni"
    assert of_three in line(summary_sq="Kuvendi miratoi.", **whole)
    assert "raportimit të 1 medias;" in line(summary_sq="K.", **whole | {"summary_outlets": 1})
    assert "(përmbledhje nga AI)" in line(summary_sq="Kuvendi.", summary_en="Parliament.")
    english = line(summary_en="Parliament <b>.")
    assert '<span lang="en">Parliament &lt;b&gt;.</span>' in english
    assert "(përmbledhje nga AI, në anglisht)" in english
    # the keyword rules' placeholder is no summary
    assert line(summary_sq="[headline, no AI summary] X", summary_en="[headline] X") == ""
    assert line() == ""


def test_one_computation_serves_readers_and_crawlers(
    db: sessionmaker[Session],
    settings: Settings,
    clustered: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(create_app(settings.model_copy(update={"api_cache_ttl_seconds": 60}), db))
    computed: list[int] = []
    detail = st.story_detail
    monkeypatch.setattr(st, "story_detail", lambda s, i: computed.append(i) or detail(s, i))
    story = clustered["budget_story"]
    for prefix in ("/api/v1", "/api/share", "/api/share/search", "/api/v1"):
        assert client.get(f"{prefix}/stories/{story}").status_code == 200
    assert computed == [story]


def test_story_previews_never_reach_a_cdn_cache(
    db: sessionmaker[Session], settings: Settings, clustered: dict[str, Any]
) -> None:
    """Behind a CDN (free hosting, ADR-027) a crawler's preview and a reader's app share one URL,
    /stories/{id}: an edge cache keyed by URL must never hold the preview."""
    app_settings = settings.model_copy(
        update={
            "cdn_cache_seconds": 300,
            "api_cache_ttl_seconds": 0,
            "rate_limit_per_minute": 10_000,
        }
    )
    client = TestClient(create_app(app_settings, db))
    story = clustered["budget_story"]
    for path in (f"/api/share/stories/{story}", f"/api/share/search/stories/{story}"):
        page = client.get(path)
        assert page.status_code == 200 and "cdn-cache-control" not in page.headers
    assert "cdn-cache-control" in client.get(f"/api/v1/stories/{story}").headers


def test_sitemap_lists_pages_outlets_topics_and_multi_outlet_stories(
    client: TestClient, db: sessionmaker[Session], clustered: dict[str, Any]
) -> None:
    resp = client.get("/api/share/sitemap.xml")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/xml")
    assert resp.headers["cache-control"] == "public, max-age=3600"
    xml = resp.text
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert "<loc>http://localhost:5173/</loc>" in xml and "/blindspot</loc>" in xml
    assert "/who-we-are</loc>" in xml and "/privacy</loc>" in xml
    budget = clustered["budget_story"]
    assert f"<loc>http://localhost:5173/stories/{budget}</loc><lastmod>" in xml
    single = story_of(db, clustered["fire_gjakove"])
    assert f"/stories/{single}<" not in xml  # one outlet: no comparison to offer
    assert "/sources/qendra</loc>" in xml and "/topics/politics</loc>" in xml


def escape_attr(value: str) -> str:
    from html import escape

    return escape(value, quote=True)


def test_top_stories_weigh_coverage_against_age(
    db: sessionmaker[Session], settings: Settings, client: TestClient
) -> None:
    """Counted by outlets alone, the biggest story of the range led the front page for days."""
    with db() as s, s.begin():
        src = {slug: rated_source(s, slug) for slug in OUTLETS}
        old, fresh = NOW - timedelta(hours=50), NOW - timedelta(hours=1)
        for i, slug in enumerate(("majtas", "qendra", "djathtas")):
            article(s, src[slug], "Kuvendi miraton buxhetin e shtetit", old + timedelta(minutes=i))
        for i, slug in enumerate(("tirana", "pavleresuar")):
            article(
                s, src[slug], "Zjarr i madh në qendër të Prizrenit", fresh + timedelta(minutes=i)
            )
    with db() as s:
        cluster_pending(s, settings)
    # four days: a half-life of 32 h, so 3 outlets 50 h ago weigh 1.0 and 2 outlets now 2.0
    top = client.get("/api/v1/stories", params={"days": 4, "min_sources": 2}).json()["items"]
    assert [(i["source_count"], i["title"][:5]) for i in top] == [(2, "Zjarr"), (3, "Kuven")]
    # a month: a half-life of 10 days, and the count of outlets decides again
    month = client.get("/api/v1/stories", params={"days": 30, "min_sources": 2}).json()["items"]
    assert [i["source_count"] for i in month] == [3, 2]


def test_no_first_reporter_when_the_times_cannot_tell(
    db: sessionmaker[Session], settings: Settings, client: TestClient
) -> None:
    """A feed without usable dates gives the time an article was first *seen*, up to a fetch
    interval after it was published: within 30 minutes of the earliest report, either outlet
    may have been first."""
    t0 = NOW - timedelta(hours=5)
    with db() as s, s.begin():
        src = {slug: rated_source(s, slug) for slug in OUTLETS}
        # the real time is first, but another outlet's report was only *seen* 20 minutes later
        article(s, src["majtas"], "Kuvendi miraton buxhetin e shtetit", t0)
        article(
            s,
            src["qendra"],
            "Kuvendi miraton buxhetin e shtetit",
            t0 + timedelta(minutes=20),
            estimated=True,
        )
        # here the seen-time is the earliest: published even earlier, so it was first
        fire = "Zjarr i madh në qendër të Prizrenit"
        article(s, src["tirana"], fire, t0, estimated=True)
        article(s, src["djathtas"], fire, t0 + timedelta(minutes=20))
        # and an estimate well after the first report changes nothing
        article(s, src["pavleresuar"], fire, t0 + timedelta(minutes=50), estimated=True)
    with db() as s:
        cluster_pending(s, settings)
    items = client.get("/api/v1/stories", params={"days": 3, "min_sources": 2}).json()["items"]
    firsts = {i["title"][:5]: i["first_source_slug"] for i in items}
    assert firsts == {"Kuven": None, "Zjarr": "tirana"}
    unknown = next(i for i in items if i["first_source_slug"] is None)
    detail = client.get(f"/api/v1/stories/{unknown['id']}").json()
    assert detail["first_source_name"] is None
    assert not any(a["is_first"] for a in detail["articles"])
    # the outlets' counts follow the same rule
    listed = {x["slug"]: x for x in client.get("/api/v1/sources", params={"days": 3}).json()}
    assert {k: v["first_reports"] for k, v in listed.items() if v["first_reports"]} == {"tirana": 1}
    for slug, expected in (("majtas", 0), ("qendra", 0), ("tirana", 1)):
        profile = client.get(f"/api/v1/sources/{slug}", params={"days": 3}).json()
        assert profile["first_reports"] == expected, slug


# ------------------------------------------------------------------------------------------------
# One event may not fill the front page (ADR-041)
# ------------------------------------------------------------------------------------------------
POWER = [  # one event: eight stories that share its words, from the most to the least covered
    "Reduktimet e rrymës, operatori fik dy njësi të termocentralit",
    "Reduktimet e rrymës godasin bizneset, termocentrali jashtë pune",
    "Termocentrali ndalet, reduktimet e rrymës zgjasin edhe sonte",
    "Opozita për reduktimet e rrymës: termocentrali u la pas dore",
    "Kryetari i komunës: reduktimet e rrymës lanë shkollat ftohtë, termocentrali fajtor",
    "Ministrja viziton termocentralin, premton fund të reduktimeve të rrymës",
    "Spitali punon me gjeneratorë gjatë reduktimeve të rrymës nga termocentrali",
    "Ekspertët: termocentrali i vjetër, reduktimet e rrymës do të kthehen",
]
OTHERS = [
    "Zjarr në një banesë në Prizren, dy të lënduar",
    "Futbollisti Muriqi shënon dy gola ndaj Barcelonës",
    "Prokuroria ngre aktakuzë për kontrabandë cigaresh",
    "Festivali i filmit hapet me një dokumentar për Shkodrën",
    "Dy makina përplasen në autostradë, rruga e bllokuar",
    "Universiteti hap konkursin për bursat e studentëve",
    "Moti me borë, meteorologët japin parashikimin për fundjavën",
    "Gjykata liron ish-drejtorin e doganës me kusht",
    "Arkeologët zbulojnë një mozaik antik pranë Ulpianës",
    "Çmimi i naftës bie, kompanitë njoftojnë tarifat",
    "Boksierja fiton medaljen e artë në kampionat",
    "Biblioteka Kombëtare dixhitalizon dorëshkrimet e vjetra",
    "Fermerët protestojnë para ministrisë për subvencionet",
    "Aeroporti shton linja të reja për verën",
    "Mjekët paralajmërojnë për shpërthim të gripit te fëmijët",
    "Trupa e baletit niset në turne nëpër Evropë",
]


@pytest.fixture
def flooded(db: sessionmaker[Session], settings: Settings) -> dict[str, list[int]]:
    """Eight stories of one event, each covered by more outlets than sixteen unrelated ones."""
    out: dict[str, list[int]] = {"power": [], "others": []}
    with db() as s, s.begin():
        src = [rated_source(s, slug) for slug in OUTLETS]
        politics = s.scalar(select(Topic.id).where(Topic.slug == "politics"))
        for kind, titles, outlets in (("power", POWER, 5), ("others", OTHERS, 2)):
            for i, title in enumerate(titles):
                at = NOW - timedelta(minutes=60 + i)
                story = Story(
                    first_published_at=at,
                    last_published_at=at,
                    published_date=at.astimezone(TZ).date(),
                    primary_topic_id=politics,
                )
                s.add(story)
                s.flush()
                out[kind].append(story.id)
                for source in src[:outlets]:
                    art = article(s, source, title, at)
                    s.execute(update(Article).where(Article.id == art).values(story_id=story.id))
    return out


def feed(client: TestClient, **params: Any) -> list[int]:
    query = {"days": 3, "min_sources": 2, "page_size": 50, **params}
    return [i["id"] for i in client.get("/api/v1/stories", params=query).json()["items"]]


def test_one_event_does_not_fill_the_front_page(
    client: TestClient, flooded: dict[str, list[int]]
) -> None:
    order = feed(client)
    power = set(flooded["power"])
    # its two best-covered stories lead, as ranked; the others wait until 20 stories have passed
    assert order[:2] == flooded["power"][:2]
    assert sum(i in power for i in order[:18]) == 2
    # nothing is lost or shown twice, and the unrelated stories keep their own order
    assert sorted(order) == sorted(flooded["power"] + flooded["others"])
    assert [i for i in order if i not in power] == flooded["others"]


def test_pages_of_the_front_page_neither_repeat_nor_skip_a_story(
    client: TestClient, flooded: dict[str, list[int]]
) -> None:
    whole = feed(client)
    for size in (5, 7, 15):
        pages = [feed(client, page_size=size, page=p) for p in range(1, 25 // size + 2)]
        assert [i for page in pages for i in page] == whole, size


def test_stories_beyond_the_ones_looked_at_follow_as_ranked(
    client: TestClient, flooded: dict[str, list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("gjurme.analytics.stories.POOL", 12)
    whole = feed(client)
    assert set(whole[:12]) == {*flooded["power"], *flooded["others"][:4]}
    assert whole[12:] == flooded["others"][4:]
    pages = [feed(client, page_size=7, page=p) for p in range(1, 5)]
    assert [i for page in pages for i in page] == whole


@pytest.mark.parametrize(
    "asked",
    [{"topic": "politics"}, {"q": "të"}, {"days": 30}],
    ids=["a topic", "a search", "a month"],
)
def test_a_reader_who_asks_for_the_event_gets_all_of_it(
    client: TestClient, flooded: dict[str, list[int]], asked: dict[str, Any]
) -> None:
    order = feed(client, **asked)
    assert order[: len(POWER)] == flooded["power"]
    assert len(order) > len(POWER) + 2  # other stories were there to be put between them


def test_latest_is_never_reordered(client: TestClient, flooded: dict[str, list[int]]) -> None:
    body = client.get(
        "/api/v1/stories", params={"days": 3, "min_sources": 2, "sort": "latest", "page_size": 50}
    ).json()
    times = [i["last_published_at"] for i in body["items"]]
    assert times == sorted(times, reverse=True)
    assert body["total"] == len(POWER) + len(OTHERS)


def test_the_api_never_shows_the_words_the_order_was_made_from(
    db: sessionmaker[Session], client: TestClient, flooded: dict[str, list[int]]
) -> None:
    with db() as s, s.begin():
        s.execute(update(Article).values(excerpt="Fjali e brendshme e botuesit"))
    text_ = client.get("/api/v1/stories", params={"days": 3, "min_sources": 2}).text
    assert "Fjali e brendshme" not in text_


# ------------------------------------------------------------------------------------------------
# Related stories are about the same thing (ADR-042)
# ------------------------------------------------------------------------------------------------
def one_story(
    s: Session,
    title: str,
    *,
    at: datetime = NOW,
    outlets: tuple[str, ...] = ("qendra",),
    excerpt: str | None = None,
    entities: list[tuple[str, str]] | None = None,
) -> int:
    story = Story(
        first_published_at=at, last_published_at=at, published_date=at.astimezone(TZ).date()
    )
    s.add(story)
    s.flush()
    for slug in outlets:
        src = s.scalar(select(Source).where(Source.slug == slug)) or rated_source(s, slug)
        art = article(s, src, title, at, excerpt=excerpt, entities=entities)
        s.execute(update(Article).where(Article.id == art).values(story_id=story.id))
    return story.id


def related_to(client: TestClient, story_id: int) -> list[int]:
    client.app.state.cache.clear()  # type: ignore[attr-defined]
    return [r["id"] for r in client.get(f"/api/v1/stories/{story_id}").json()["related"]]


WASTE = "Inceneratori i Mitrovicës, kompania austriake fiton tenderin"


def test_related_stories_are_about_the_same_thing(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    kosovo: list[tuple[str, str]] = [("Kosovës", "location"), ("Prishtinë", "location")]
    with db() as s, s.begin():
        far = one_story(s, "Mitrovicë, banorët nuk e duan inceneratorin")
        me = one_story(s, WASTE, entities=kosovo)
        # shares both names, nothing else: it was the first suggestion before
        fines = one_story(s, "Gjobat e parkimit në Prishtinë rriten", entities=kosovo)
        # other word forms, no name in common; the closer one leads although it is the older story
        close = one_story(
            s,
            "Kompania austriake e fitoi tenderin për inceneratorin e Mitrovicës",
            at=NOW - timedelta(hours=30),
            outlets=("majtas", "tirana"),
        )
    assert related_to(client, me) == [close, far]
    assert me in related_to(client, far)
    assert related_to(client, fines) == []
    detail = client.get(f"/api/v1/stories/{me}").json()
    assert [(r["source_count"], r["article_count"]) for r in detail["related"]] == [(2, 2), (1, 1)]


def test_related_stories_are_near_in_time_and_visible(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    def at(hours: int) -> datetime:
        return NOW - timedelta(days=5) + timedelta(hours=hours)

    title = "Banorët kundër inceneratorit të Mitrovicës"
    with db() as s, s.begin():
        me = one_story(s, WASTE, at=at(0))
        before, after = one_story(s, title, at=at(-71)), one_story(s, title + " sot", at=at(71))
        one_story(s, title + " dje", at=at(-73))
        one_story(s, title + " nesër", at=at(73))
        hidden = one_story(s, title + " tani", at=at(1))
        s.execute(update(Article).where(Article.story_id == hidden).values(is_hidden=True))
    assert set(related_to(client, me)) == {before, after}


def test_a_person_in_common_is_not_a_relation(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    person: list[tuple[str, str]] = [("Blerim Gurësi", "person"), ("Gurësi", "person")]
    with db() as s, s.begin():
        me = one_story(s, "Blerim Gurësi zgjidhet në krye të doganave", entities=person)
        one_story(s, "Blerim Gurësi e viziton panairin e librit", entities=person)
        same = one_story(s, "Doganat me drejtor të ri, zgjidhet Blerim Gurësi", entities=person)
    assert related_to(client, me) == [same]


def test_the_opening_lines_count_and_stay_on_the_server(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    opening = "Fabrika austriake e djegies së mbeturinave ngrihet pranë lumit Ibër"
    with db() as s, s.begin():
        me = one_story(s, "Inceneratori nis nga puna", excerpt=opening)
        told = one_story(s, "Ankesa e parë për inceneratorin", excerpt=opening)
        one_story(s, "Një incenerator hapet në Danimarkë")  # one word in common
    assert related_to(client, me) == [told]
    assert "djegies" not in client.get(f"/api/v1/stories/{me}").text


def test_six_related_stories_at_most_and_none_without_telling_words(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    with db() as s, s.begin():
        me = one_story(s, WASTE)
        for i in range(8):
            one_story(
                s, f"Inceneratori i Mitrovicës, tenderi numër {i}", at=NOW - timedelta(hours=i)
            )
        dull = one_story(s, "Policia arreston tre persona")
        one_story(s, "Policia arreston tre persona sot", at=NOW - timedelta(hours=1))
    assert len(related_to(client, me)) == 6
    assert related_to(client, dull) == []


def test_a_common_word_does_not_crowd_out_the_closest_story(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    """Only ``RELATED_POOL`` stories are compared: those that share the most telling words."""
    with db() as s, s.begin():
        me = one_story(s, "Energjia nga era: Selaci merr licencën")
        close = one_story(s, "Licenca për Selacin, energjia nga era", at=NOW - timedelta(hours=60))
        for i in range(RELATED_POOL + 5):
            one_story(s, f"Energjia dhe tema numër {i}", at=NOW - timedelta(minutes=i))
    assert related_to(client, me)[0] == close
