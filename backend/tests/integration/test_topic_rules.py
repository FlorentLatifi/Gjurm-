"""The keyword rules' topics in the database (ADR-046): what the rules are given, how a story gets
its topic, and ``gjurme topics-relabel``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from gjurme.config import Settings
from gjurme.db.models import Article, ArticleTopic, Enrichment, Story
from gjurme.enrichment.providers import FakeProvider
from gjurme.enrichment.relabel import relabel_topics
from gjurme.enrichment.service import load_queue, run_enrichment
from gjurme.ingestion.normalize import normalize_key, sha256_hex
from gjurme.stories.clustering import refresh_stories
from gjurme.taxonomy import TOPIC_BY_SLUG
from tests.integration.helpers import add_source

pytestmark = pytest.mark.integration

TZ = ZoneInfo("Europe/Tirane")
NOW = datetime.now(UTC).replace(microsecond=0)
COURT = "Gjykata dënon ish-drejtorin për korrupsion"
VAGUE = "Emocione të mëdha në Tiranë"


def _story(s: Session) -> int:
    story = Story(
        first_published_at=NOW, last_published_at=NOW, published_date=NOW.astimezone(TZ).date()
    )
    s.add(story)
    s.flush()
    return story.id


def _article(
    s: Session,
    source_id: int,
    title: str,
    *,
    minutes_ago: int = 0,
    section: str = "lajme",
    categories: tuple[str, ...] = (),
    story_id: int | None = None,
) -> int:
    at = NOW - timedelta(minutes=minutes_ago)
    url = f"https://src.example.com/{section}/{sha256_hex(title, at.isoformat())[:12]}"
    art = Article(
        source_id=source_id,
        url=url,
        canonical_url=url,
        url_hash=sha256_hex(url),
        title=title,
        title_normalized=normalize_key(title),
        title_hash=sha256_hex(title),
        feed_categories=list(categories),
        language="sq",
        published_at=at,
        published_date=at.astimezone(TZ).date(),
        content_hash=sha256_hex(title, url),
        story_id=story_id,
    )
    s.add(art)
    s.flush()
    return art.id


def _label(s: Session, article_id: int, topic: str, provider: str = "fake") -> None:
    """Give an article the topic an earlier analysis left it with."""
    topic_id = TOPIC_BY_SLUG[topic].id
    art = s.get_one(Article, article_id)
    art.primary_topic_id = topic_id
    s.execute(delete(ArticleTopic).where(ArticleTopic.article_id == article_id))
    s.add(
        ArticleTopic(
            article_id=article_id,
            topic_id=topic_id,
            is_primary=True,
            published_date=art.published_date,
        )
    )
    s.execute(
        update(Enrichment).where(Enrichment.article_id == article_id).values(provider=provider)
    )


def _topics(db: sessionmaker[Session], article_id: int) -> tuple[int | None, list[int]]:
    with db() as s:
        main = s.scalar(
            select(ArticleTopic.topic_id).where(
                ArticleTopic.article_id == article_id, ArticleTopic.is_primary
            )
        )
        stored = s.scalar(select(Article.primary_topic_id).where(Article.id == article_id))
        assert main == stored
        return stored, sorted(
            s.scalars(select(ArticleTopic.topic_id).where(ArticleTopic.article_id == article_id))
        )


def _id(slug: str) -> int:
    return TOPIC_BY_SLUG[slug].id


def test_the_rules_read_how_the_outlet_filed_an_article_and_a_model_does_not(
    db: sessionmaker[Session], settings: Settings
) -> None:
    with db() as s, s.begin():
        src = add_source(s, "src").id
        filed = _article(s, src, VAGUE, section="sport/futboll")
        tagged = _article(s, src, VAGUE, categories=("Showbiz",), minutes_ago=1)
        neither = _article(s, src, VAGUE, minutes_ago=2)
    with db() as s:
        model: Any = [q.article for q in load_queue(s, settings, "claude-sonnet-5")]
        assert [(a.url, a.categories) for a in model] == [("", ())] * 3
        rules = load_queue(s, settings, FakeProvider.model)
        # the same headline filed elsewhere is another input, and must not reuse the answer
        assert len({q.input_hash for q in rules}) == 3
    run_enrichment(db, settings, FakeProvider())
    assert _topics(db, filed)[0] == _id("sports")
    assert _topics(db, tagged)[0] == _id("culture_entertainment")
    assert _topics(db, neither)[0] == _id("other")


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        # one article a model read outweighs any number of the rules' votes
        ([("sports", "fake"), ("sports", "fake"), ("economy", "gemini")], "economy"),
        ([("sports", "fake"), ("other", "gemini")], "other"),
        # "other" from the rules means "not sure"
        ([("other", "fake"), ("other", "fake"), ("health", "fake")], "health"),
        ([("other", "fake"), ("other", "fake")], "other"),
        # the majority, then the topic that was reported first
        ([("health", "fake"), ("sports", "fake"), ("sports", "fake")], "sports"),
        ([("sports", "fake"), ("health", "fake")], "sports"),
        ([("health", "fake"), ("sports", "fake")], "health"),
    ],
)
def test_how_a_story_gets_its_topic(
    db: sessionmaker[Session],
    settings: Settings,
    labels: list[tuple[str, str]],
    expected: str,
) -> None:
    with db() as s, s.begin():
        src = add_source(s, "src").id
        story = _story(s)
        ids = [
            _article(s, src, f"{VAGUE} {i}", minutes_ago=60 - i, story_id=story)
            for i in range(len(labels))
        ]
    run_enrichment(db, settings, FakeProvider())
    with db() as s, s.begin():
        for article_id, (topic, provider) in zip(ids, labels, strict=True):
            _label(s, article_id, topic, provider)
        s.flush()
        refresh_stories(s, TZ, {story})
    with db() as s:
        assert s.get_one(Story, story).primary_topic_id == _id(expected)


def test_relabel_reports_first_then_changes_only_the_rules_articles(
    db: sessionmaker[Session], settings: Settings
) -> None:
    with db() as s, s.begin():
        src = add_source(s, "src").id
        story = _story(s)
        wrong = _article(s, src, COURT, story_id=story)
        by_model = _article(s, src, COURT + " sot", minutes_ago=1)
        old = _article(s, src, COURT + " dje", minutes_ago=60 * 24 * 40)
        right = _article(s, src, COURT + " tani", minutes_ago=2)
    run_enrichment(db, settings, FakeProvider())
    with db() as s, s.begin():
        for article_id in (wrong, old):
            _label(s, article_id, "sports")
        _label(s, by_model, "sports", provider="gemini")
        s.flush()
        refresh_stories(s, TZ, {story})
    crime, sports = _id("crime_justice"), _id("sports")

    with db() as s:
        report = relabel_topics(s, TZ, days=35, apply=False)
    assert report["analysed_by_rules"] == 2 and report["topic_changed"] == 1
    assert report["moves"] == {"sports → crime_justice": 1}
    assert report["examples"] == [f"sports → crime_justice: {COURT}"]
    assert _topics(db, wrong) == (sports, [sports])  # a report changes nothing

    with db() as s:
        assert relabel_topics(s, TZ, days=35, apply=True)["topic_changed"] == 1
    assert _topics(db, wrong) == (crime, [crime])
    assert _topics(db, right)[0] == crime
    assert _topics(db, by_model)[0] == sports  # a model's topic is never touched
    assert _topics(db, old)[0] == sports  # outside the window
    with db() as s:
        assert s.get_one(Story, story).primary_topic_id == crime
        assert relabel_topics(s, TZ, days=35, apply=True)["topic_changed"] == 0
