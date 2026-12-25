"""Apply changed topic rules to the articles the keyword rules analysed earlier (ADR-046).

New rules only reach new articles, so the topic pages would keep the old labels for weeks and the
topic trends would show a jump on the day the rules changed. This recomputes the topics, and only
the topics, of articles whose current analysis is the rules'; a model's analysis is never touched. The
stored analysis (``core.enrichments.output``) keeps the topic the article had before.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, insert, select, text
from sqlalchemy.orm import Session

from gjurme.db.models import Article, ArticleTopic, Enrichment
from gjurme.enrichment.providers import FakeProvider
from gjurme.enrichment.topic_rules import topics_of
from gjurme.stories.clustering import refresh_stories
from gjurme.taxonomy import TOPIC_BY_SLUG

BATCH = 1000
_SLUG = {t.id: slug for slug, t in TOPIC_BY_SLUG.items()}


def relabel_topics(
    session: Session, tz: ZoneInfo, *, days: int, apply: bool, examples: int = 20
) -> dict[str, Any]:
    """Recompute the rules' topics of the last ``days``; without ``apply`` only report.

    Commits after each batch, so an interrupted run keeps what it has done and can be repeated.
    """
    since = datetime.now(UTC) - timedelta(days=days)
    by_rules = select(Enrichment.article_id).where(
        Enrichment.is_current.is_(True), Enrichment.provider == FakeProvider.name
    )
    seen = changed = last_id = 0
    moves: Counter[str] = Counter()
    shown: list[str] = []
    while True:
        rows = session.execute(
            select(
                Article.id,
                Article.title,
                Article.excerpt,
                Article.url,
                Article.feed_categories,
                Article.primary_topic_id,
                Article.published_date,
                Article.story_id,
            )
            .where(Article.id > last_id, Article.published_at >= since, Article.id.in_(by_rules))
            .order_by(Article.id)
            .limit(BATCH)
        ).all()
        if not rows:
            break
        last_id = rows[-1].id
        seen += len(rows)
        new: dict[int, tuple[int, list[int]]] = {}
        dates = {r.id: r.published_date for r in rows}
        stories: set[int] = set()
        for r in rows:
            primary, others = topics_of(r.title, r.excerpt, r.url, r.feed_categories)
            slug = primary or "other"
            if TOPIC_BY_SLUG[slug].id == r.primary_topic_id:
                continue
            new[r.id] = (TOPIC_BY_SLUG[slug].id, [TOPIC_BY_SLUG[t].id for t in others])
            before = _SLUG.get(r.primary_topic_id, "none")
            moves[f"{before} → {slug}"] += 1
            if len(shown) < examples:
                shown.append(f"{before} → {slug}: {r.title[:100]}")
            if r.story_id is not None:
                stories.add(r.story_id)
        changed += len(new)
        if apply and new:
            _store(session, new, dates)
            refresh_stories(session, tz, stories)
            session.commit()
        else:
            session.rollback()  # do not hold a transaction open between batches
    return {
        "days": days,
        "applied": apply,
        "analysed_by_rules": seen,
        "topic_changed": changed,
        "moves": dict(moves.most_common(25)),
        "examples": shown,
    }


def _store(session: Session, new: dict[int, tuple[int, list[int]]], dates: dict[int, Any]) -> None:
    session.execute(
        text("""
        UPDATE core.articles a SET primary_topic_id = n.topic, updated_at = now()
        FROM unnest(CAST(:ids AS bigint[]), CAST(:topics AS int[])) AS n(id, topic)
        WHERE a.id = n.id
    """),
        {"ids": list(new), "topics": [topic for topic, _ in new.values()]},
    )
    session.execute(delete(ArticleTopic).where(ArticleTopic.article_id.in_(list(new))))
    session.execute(
        insert(ArticleTopic),
        [
            {
                "article_id": article_id,
                "topic_id": topic_id,
                "is_primary": topic_id == topic,
                "published_date": dates[article_id],
            }
            for article_id, (topic, others) in new.items()
            for topic_id in (topic, *others)
        ],
    )
