"""CLUSTER stage: group articles that report the same event into stories (``core.stories``).

Single-pass clustering in publication order. Each unclustered article is compared with the
stories it can join without the story spanning more than ``STORY_WINDOW`` (first to last
article). A fixed window, not a rolling one: rolling windows chain separate occurrences of a
recurring event (two dialogue rounds in Brussels four days apart) into one story.

An article is clustered once its analysis is done, or after ``story_enrichment_wait_minutes``
without one (budget spent, kill switch): the guards below read the analysis' place and person
names. An article clustered without names takes its places from the headline words that earlier
analyses typed as places.

1. a near-verbatim copy (``duplicate_of_id``, dedup layer L4) joins its original's story;
2. otherwise it joins the most similar story whose centroid has cosine similarity ≥
   ``settings.story_similarity_threshold``, or one of whose articles has cosine similarity ≥
   ``settings.story_member_similarity_threshold`` (a large story's centroid is diluted by its
   other reports), with which its headline shares a word that is not a person's name
   (``similarity.shares_event_term``), and whose names do not conflict
   (``similarity.names_conflict``);
3. otherwise it starts a new story.

An article that passes rule 2 for a second story with similarity ≥
``settings.story_merge_similarity_threshold`` reports both: the two stories merge, if their names
do not conflict and together they still span at most ``STORY_WINDOW``. Single-pass clustering
depends on the order: a report that happens to come first can start a story of its own that
later, closer reports would have joined.

Articles never leave their story except when it merges, and a merged story's row stays,
pointing at the story that took its articles (``merged_into_id``), so story URLs stay valid.
``rebuild`` re-clusters a period from scratch after a threshold change. The IDF weights come
from all articles loaded for the batch (the batch ± the story window), i.e. the news of the
same few days, raised to ``settings.story_idf_power``. The grouping itself (:func:`group`)
reads no database: ``gjurme stories-eval`` runs it on hand-labelled live news to measure it.
See docs/DECISIONS.md (ADR-020) and docs/TESTING.md.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session

from gjurme.config import Settings
from gjurme.db.models import Article, Entity, Story
from gjurme.stories.row_cache import CHUNK_SECONDS, Chunk, LoadedRow, RowCache
from gjurme.stories.similarity import (
    BROAD_PLACES,
    EXCERPT_MAX_WORDS,
    Doc,
    Names,
    cosine,
    idf_table,
    name_stems,
    names_conflict,
    resolve_names,
    shares_event_term,
    vector,
)

log = logging.getLogger(__name__)

STORY_WINDOW = timedelta(hours=48)  # first to last article of one story
# Stories whose topic and representative may change because members were (re-)analysed.
REFRESH_RECENT = timedelta(days=3)
# A batch covers at most this much publication time. Each batch loads its articles ± the story
# window, so an outlet that arrives with weeks of back issues (a monthly sitemap) is clustered a
# day at a time, committed batch by batch, instead of one batch that loads weeks of every outlet.
BATCH_SPAN = timedelta(hours=24)
ANALYSED = ("succeeded", "skipped")  # enrichment statuses that will not change by waiting


@dataclass(slots=True)
class ClusterStats:
    considered: int = 0
    joined_existing: int = 0
    new_stories: int = 0
    via_duplicate: int = 0
    stories_merged: int = 0
    stories_refreshed: int = 0
    batches: int = 0
    time_limited: bool = False  # stopped starting batches after CLUSTER_MAX_SECONDS

    def as_dict(self) -> dict[str, Any]:
        return {
            "considered": self.considered,
            "joined_existing": self.joined_existing,
            "new_stories": self.new_stories,
            "via_duplicate": self.via_duplicate,
            "stories_merged": self.stories_merged,
            "stories_refreshed": self.stories_refreshed,
            "batches": self.batches,
            "time_limited": self.time_limited,
        }


@dataclass(frozen=True, slots=True)
class ClusterParams:
    """What can be tuned, from the settings ``STORY_*`` (docs/DECISIONS.md, ADR-020)."""

    threshold: float  # cosine to a story's centroid
    member_threshold: float  # cosine to one of its articles
    merge_threshold: float  # cosine of an article to a second story that merges the two
    idf_power: float  # IDF weights raised to this power (1 = plain TF-IDF)

    @classmethod
    def from_settings(cls, settings: Settings) -> ClusterParams:
        return cls(
            threshold=settings.story_similarity_threshold,
            member_threshold=settings.story_member_similarity_threshold,
            merge_threshold=settings.story_merge_similarity_threshold,
            idf_power=settings.story_idf_power,
        )


@dataclass(slots=True)
class _Cluster:
    key: int  # story id, or a negative placeholder until the story row is inserted
    first_at: datetime
    last_at: datetime
    centroid: dict[str, float] = field(default_factory=dict)
    names: Names = field(default_factory=Names)
    people_all: frozenset[str] = frozenset()
    members: list[int] = field(default_factory=list)
    norm: float = 0.0

    def add(self, article_id: int, vec: dict[str, float], doc: Doc) -> None:
        for term, weight in vec.items():
            self.centroid[term] = self.centroid.get(term, 0.0) + weight
        self.norm = sum(x * x for x in self.centroid.values()) ** 0.5
        self.names = self.names | doc.names
        self.people_all = self.people_all | doc.people_all
        self.members.append(article_id)

    def similarity(self, vec: dict[str, float]) -> float:
        return cosine(vec, self.centroid) / self.norm if self.norm else 0.0

    def fits(self, at: datetime) -> bool:
        """With an article published ``at``, the story still spans at most ``STORY_WINDOW``."""
        return max(self.last_at, at) - min(self.first_at, at) <= STORY_WINDOW

    def extend(self, at: datetime) -> None:
        self.first_at, self.last_at = min(self.first_at, at), max(self.last_at, at)

    def can_merge(self, other: _Cluster) -> bool:
        """The two stories together span at most ``STORY_WINDOW`` and their names agree."""
        span = max(self.last_at, other.last_at) - min(self.first_at, other.first_at)
        return span <= STORY_WINDOW and not names_conflict(self.names, other.names)

    def absorb(self, other: _Cluster) -> None:
        for term, weight in other.centroid.items():
            self.centroid[term] = self.centroid.get(term, 0.0) + weight
        self.norm = sum(x * x for x in self.centroid.values()) ** 0.5
        self.names = self.names | other.names
        self.people_all = self.people_all | other.people_all
        self.members.extend(other.members)
        self.extend(other.first_at)
        self.extend(other.last_at)

    def outranks(self, other: _Cluster) -> bool:
        """Which of two merging stories keeps its id: a stored story over one created in this
        batch (no link to it exists yet), then the larger, then the older."""
        return (self.key >= 0, len(self.members), -abs(self.key)) > (
            other.key >= 0,
            len(other.members),
            -abs(other.key),
        )


@dataclass(frozen=True, slots=True)
class _Row:
    id: int
    published_at: datetime
    story_id: int | None
    duplicate_of_id: int | None
    doc: Doc


# Only the excerpt's first words count (EXCERPT_MAX_WORDS), so only those leave the database. The
# margin covers the punctuation that splits as a word here but is not one for ``tokens``. A chunk
# whose digest is already known comes back as one row without an article (row_cache.py): the
# transfer is metered on a free tier, and every run needs the same days again.
_LOAD_SQL = text("""
    WITH docs AS MATERIALIZED (
      SELECT floor(extract(epoch FROM a.published_at) / :chunk_seconds)::bigint AS chunk,
             a.id, a.title, a.published_at, a.story_id, a.duplicate_of_id,
             array_to_string(
                 (regexp_split_to_array(a.excerpt, '\\s+'))[1:(:excerpt_words)], ' '
             ) AS excerpt,
             coalesce(array_agg(e.name ORDER BY e.name) FILTER (WHERE e.type = 'person'), '{}')
               AS people,
             coalesce(array_agg(e.name ORDER BY e.name) FILTER (WHERE e.type = 'location'), '{}')
               AS places,
             coalesce(array_agg(e.name ORDER BY e.name) FILTER (WHERE e.type = 'organization'),
                      '{}') AS orgs
      FROM core.articles a
      LEFT JOIN core.article_entities ae ON ae.article_id = a.id
      LEFT JOIN core.entities e ON e.id = ae.entity_id
      WHERE a.published_at BETWEEN :start AND :end
      GROUP BY a.id
    ), chunks AS (
      SELECT chunk, left(md5(string_agg(docs::text, E'\n' ORDER BY id)), 16) AS digest
      FROM docs GROUP BY chunk
    )
    SELECT c.chunk, c.digest, d.id, d.title, d.published_at, d.story_id, d.duplicate_of_id,
           d.excerpt, d.people, d.places, d.orgs
    FROM chunks c
    LEFT JOIN unnest(CAST(:known_chunks AS bigint[]), CAST(:known_digests AS text[]))
      AS known (chunk, digest) ON known.chunk = c.chunk AND known.digest = c.digest
    LEFT JOIN docs d ON d.chunk = c.chunk AND known.chunk IS NULL
""")


def _load(
    session: Session, start: datetime, end: datetime, cache: RowCache | None = None
) -> list[_Row]:
    """Articles published in [start, end] as clustering documents (guard names resolved).
    ``cache`` holds this load's rows afterwards, and spares the download of those it had."""
    cache = cache if cache is not None else RowCache()
    window: dict[int, Chunk] = {}
    for r in session.execute(
        _LOAD_SQL,
        {
            "start": start,
            "end": end,
            "excerpt_words": EXCERPT_MAX_WORDS + 20,
            "chunk_seconds": CHUNK_SECONDS,
            "known_chunks": list(cache.chunks),
            "known_digests": [c.digest for c in cache.chunks.values()],
        },
    ):
        if r.id is None:
            window[r.chunk] = cache.chunks[r.chunk]
        else:
            window.setdefault(r.chunk, Chunk(r.digest, [])).rows.append(LoadedRow(*r[2:]))
    cache.chunks = window
    loaded = sorted(
        (r for c in window.values() for r in c.rows), key=lambda r: (r.published_at, r.id)
    )
    rows = [
        _Row(
            r.id,
            r.published_at,
            r.story_id,
            r.duplicate_of_id,
            Doc(r.id, r.title, r.excerpt, r.people, r.places, r.orgs),
        )
        for r in loaded
    ]
    docs = [r.doc for r in rows]
    unanalysed = any(not d.has_entities for d in docs)
    resolve_names(docs, _known_places(session) if unanalysed else frozenset())
    return rows


def _known_places(session: Session) -> frozenset[str]:
    """Stems of every name an analysis has typed as a specific place."""
    names = session.scalars(select(Entity.name).where(Entity.type == "location"))
    return name_stems(names) - BROAD_PLACES


_SPANS_SQL = text("""
    SELECT st.id, st.first_published_at, st.last_published_at
    FROM unnest(CAST(:ids AS bigint[]), CAST(:firsts AS timestamptz[]),
                CAST(:lasts AS timestamptz[])) AS loaded (id, first_at, last_at)
    JOIN core.stories st ON st.id = loaded.id
    WHERE (st.first_published_at, st.last_published_at)
          IS DISTINCT FROM (loaded.first_at, loaded.last_at)
""")


def _story_spans(session: Session, rows: Sequence[_Row]) -> dict[int, tuple[datetime, datetime]]:
    """The stored first and last publication time of the rows' stories. Nearly every story lies
    whole inside the loaded days, so the database sends only the spans that differ from what
    the rows say."""
    spans: dict[int, tuple[datetime, datetime]] = {}
    for r in rows:  # in publication order
        if r.story_id is not None:
            first, _ = spans.get(r.story_id, (r.published_at, r.published_at))
            spans[r.story_id] = (first, r.published_at)
    if spans:
        ids = list(spans)
        for st in session.execute(
            _SPANS_SQL,
            {
                "ids": ids,
                "firsts": [spans[i][0] for i in ids],
                "lasts": [spans[i][1] for i in ids],
            },
        ):
            spans[st.id] = (st.first_published_at, st.last_published_at)
    return spans


def cluster_pending(
    session: Session,
    settings: Settings,
    *,
    batch_size: int = 2000,
    max_articles: int = 100_000,
    max_seconds: float | None = None,
) -> ClusterStats:
    """Assign every unclustered article to a story, oldest first; commits after each batch.

    A batch spans at most BATCH_SPAN of publication time. No batch starts after
    ``max_seconds`` (default CLUSTER_MAX_SECONDS, 0 = no limit): the rest waits for the next run,
    so a backlog never holds the pipeline past its time limit and is cleared run by run.
    """
    stats = ClusterStats()
    cache = RowCache(settings.cluster_cache_path)
    limit_seconds = settings.cluster_max_seconds if max_seconds is None else max_seconds
    deadline = time.monotonic() + limit_seconds if limit_seconds else None
    tz = ZoneInfo(settings.timezone)
    unclustered = select(Article.id, Article.published_at).where(Article.story_id.is_(None))
    if settings.enrichment_enabled:
        waited = datetime.now(UTC) - timedelta(minutes=settings.story_enrichment_wait_minutes)
        unclustered = unclustered.where(
            or_(Article.enrichment_status.in_(ANALYSED), Article.ingested_at < waited)
        )
    while stats.considered < max_articles:
        if deadline is not None and stats.batches and time.monotonic() > deadline:
            stats.time_limited = True
            break
        pending = session.execute(
            unclustered.order_by(Article.published_at, Article.id).limit(batch_size)
        ).all()
        if not pending:
            break
        span_end = pending[0].published_at + BATCH_SPAN
        pending = [p for p in pending if p.published_at <= span_end]
        stats.batches += 1
        touched = _cluster_batch(
            session,
            settings,
            [p.id for p in pending],
            pending[0].published_at,
            pending[-1].published_at,
            stats,
            cache,
        )
        stats.stories_refreshed += refresh_stories(session, tz, touched)
        session.commit()
    stats.stories_refreshed += _refresh_recent(session, tz, datetime.now(UTC) - REFRESH_RECENT)
    session.commit()
    cache.save()
    log.info("clustering done", extra=stats.as_dict())
    return stats


def _cluster_batch(
    session: Session,
    settings: Settings,
    batch_ids: Sequence[int],
    lo: datetime,
    hi: datetime,
    stats: ClusterStats,
    cache: RowCache,
) -> set[int]:
    rows = _load(session, lo - STORY_WINDOW, hi + STORY_WINDOW, cache)
    spans = _story_spans(session, rows)
    wanted = set(batch_ids)
    g = group(rows, wanted, ClusterParams.from_settings(settings), spans=spans, stats=stats)
    clusters, story_of, by_id = g.clusters, g.story_of, g.by_id

    # Insert new stories, then point the batch's articles at their story.
    real: dict[int, int] = {}
    for key, c in clusters.items():
        if key >= 0:
            real[key] = key
            continue
        first = min(by_id[m].published_at for m in c.members)
        story = Story(
            first_published_at=first,
            last_published_at=max(by_id[m].published_at for m in c.members),
            published_date=first.date(),  # corrected to the local date by refresh_stories
        )
        session.add(story)
        session.flush()
        real[key] = story.id
    assignments: dict[int, list[int]] = defaultdict(list)
    for article_id in wanted:
        assignments[real[story_of[article_id]]].append(article_id)
    for story_id, article_ids in assignments.items():
        session.execute(
            update(Article).where(Article.id.in_(article_ids)).values(story_id=story_id)
        )
    # A merged stored story hands over all its articles (also those outside the loaded days);
    # its row stays and points at the story that took them, as do rows that pointed at it.
    touched = set(assignments)
    for gone in g.merged_into:
        keep = gone
        while keep in g.merged_into:
            keep = g.merged_into[keep]
        session.execute(update(Article).where(Article.story_id == gone).values(story_id=keep))
        session.execute(
            update(Story)
            .where(or_(Story.id == gone, Story.merged_into_id == gone))
            .values(merged_into_id=keep, representative_article_id=None)
        )
        touched.add(keep)
    # Representative headline: the member closest to the centroid (earliest on ties).
    for key, c in clusters.items():
        if real[key] not in touched:
            continue
        rep, rep_sim = c.members[0], -1.0
        for m in sorted(c.members, key=lambda m: (by_id[m].published_at, m)):
            sim = round(c.similarity(g.vectors[m]), 6)
            if sim > rep_sim:
                rep, rep_sim = m, sim
        session.execute(
            update(Story).where(Story.id == real[key]).values(representative_article_id=rep)
        )
    return touched


@dataclass(slots=True)
class Grouping:
    """The outcome of :func:`group`: stories by key (stored story id, or negative for a story
    created by this grouping), each article's story key, and the stored stories merged away."""

    clusters: dict[int, _Cluster]
    story_of: dict[int, int]
    merged_into: dict[int, int]
    vectors: dict[int, dict[str, float]]
    by_id: dict[int, _Row]


def group(
    rows: Sequence[_Row],
    wanted: set[int],
    params: ClusterParams,
    *,
    spans: dict[int, tuple[datetime, datetime]] | None = None,
    stats: ClusterStats | None = None,
) -> Grouping:
    """Assign the ``wanted`` articles of ``rows`` (in publication order, guard names resolved)
    to stories; the other rows are context: their stories (``story_id``) can be joined, and
    every row counts for the IDF weights. ``spans`` are the stored stories' full time spans.
    No database access: ``gjurme stories-eval`` runs exactly this on the labelled sample."""
    stats = stats if stats is not None else ClusterStats()
    spans = spans or {}
    idf = idf_table((r.doc for r in rows), power=params.idf_power)
    vectors = {r.id: vector(r.doc, idf) for r in rows}

    clusters: dict[int, _Cluster] = {}
    story_of: dict[int, int] = {}  # article id -> cluster key
    index: dict[str, set[int]] = defaultdict(set)  # term -> cluster keys
    member_index: dict[str, set[int]] = defaultdict(set)  # term -> clustered article ids
    for r in rows:
        if r.story_id is None:
            continue
        c = clusters.get(r.story_id)
        if c is None:
            first, last = spans.get(r.story_id, (r.published_at, r.published_at))
            c = clusters[r.story_id] = _Cluster(r.story_id, first, last)
        c.add(r.id, vectors[r.id], r.doc)
        story_of[r.id] = r.story_id
        _index_terms(index, r.story_id, vectors[r.id])
        _index_terms(member_index, r.id, vectors[r.id])

    by_id = {r.id: r for r in rows}
    merged_into: dict[int, int] = {}  # stored story id -> the stored story that took its articles
    next_key = -1
    for r in rows:
        if r.id not in wanted:
            continue
        stats.considered += 1
        vec = vectors[r.id]
        key: int | None = None
        original = story_of.get(r.duplicate_of_id) if r.duplicate_of_id is not None else None
        if original is not None and clusters[original].fits(r.published_at):
            key = original
            stats.via_duplicate += 1
        else:
            found = _candidates(
                r, vec, clusters, index, member_index, story_of, by_id, vectors, params
            )
            if found:
                key = found[0][1]
                stats.joined_existing += 1
            # An article that closely matches a second story reports both: merge them.
            for sim, other in found[1:]:
                assert key is not None
                if sim < params.merge_threshold:
                    break
                if clusters[key].can_merge(clusters[other]):
                    key = _merge(clusters, key, other, story_of, index, merged_into)
                    stats.stories_merged += 1
        if key is None:
            key = next_key
            next_key -= 1
            clusters[key] = _Cluster(key, r.published_at, r.published_at)
            stats.new_stories += 1
        cluster = clusters[key]
        cluster.add(r.id, vec, r.doc)
        cluster.extend(r.published_at)
        story_of[r.id] = key
        _index_terms(index, key, vec)
        _index_terms(member_index, r.id, vec)
    return Grouping(clusters, story_of, merged_into, vectors, by_id)


def _index_terms(index: dict[str, set[int]], key: int, vec: dict[str, float]) -> None:
    for term in vec:
        index[term].add(key)


def _candidates(
    row: _Row,
    vec: dict[str, float],
    clusters: dict[int, _Cluster],
    index: dict[str, set[int]],
    member_index: dict[str, set[int]],
    story_of: dict[int, int],
    by_id: dict[int, _Row],
    vectors: dict[int, dict[str, float]],
    params: ClusterParams,
) -> list[tuple[float, int]]:
    """The stories the article may join, most similar first: (similarity, cluster key).

    The similarity is the cosine to the story's centroid when it reaches the threshold, or to
    the story's closest member when that reaches the member threshold and is higher.
    """
    threshold = params.threshold
    member_threshold = params.member_threshold
    # Sparse dot products through the inverted indexes: cost ~ postings, not stories × terms.
    dots: dict[int, float] = defaultdict(float)
    member_dots: dict[int, float] = defaultdict(float)
    for term, weight in vec.items():
        for key in index.get(term, ()):
            dots[key] += weight * clusters[key].centroid[term]
        for m in member_index.get(term, ()):
            member_dots[m] += weight * vectors[m][term]
    closest: dict[int, float] = {}  # cluster key -> similarity of its closest matching member
    for m, sim in member_dots.items():
        key = story_of[m]
        if sim < member_threshold or sim <= closest.get(key, 0.0):
            continue
        doc = by_id[m].doc
        if names_conflict(row.doc.names, doc.names) or not shares_event_term(
            row.doc.headline, vectors[m], row.doc.people_all | doc.people_all
        ):
            continue
        closest[key] = sim
    found: list[tuple[float, int]] = []
    for key, dot in dots.items():
        c = clusters[key]
        sim = dot / c.norm if c.norm else 0.0
        sim = max(sim if sim >= threshold else 0.0, closest.get(key, 0.0))
        if not sim:
            continue
        if not c.fits(row.published_at) or names_conflict(row.doc.names, c.names):
            continue
        if not shares_event_term(row.doc.headline, c.centroid, row.doc.people_all | c.people_all):
            continue  # only a person in common: not the same event
        found.append((sim, key))
    found.sort(key=lambda f: (-f[0], f[1]))
    return found


def _merge(
    clusters: dict[int, _Cluster],
    a: int,
    b: int,
    story_of: dict[int, int],
    index: dict[str, set[int]],
    merged_into: dict[int, int],
) -> int:
    """Merge stories ``a`` and ``b``; returns the key of the one that keeps its id."""
    keep, gone = (a, b) if clusters[a].outranks(clusters[b]) else (b, a)
    absorbed = clusters.pop(gone)
    clusters[keep].absorb(absorbed)
    for m in absorbed.members:
        story_of[m] = keep
    for term in absorbed.centroid:
        index[term].discard(gone)
        index[term].add(keep)
    if gone >= 0:  # a stored story (it only ever merges into another stored story)
        merged_into[gone] = keep
    return keep


# A story's topic: what the AI-analysed articles say, else the keyword rules' majority. The rules'
# "other" means "not sure" (ADR-046) and counts only when nothing else is known. A tie goes to the
# topic that was reported first.
_REFRESH = """
    WITH member AS (
      SELECT a.id, a.story_id, a.published_at, a.primary_topic_id AS topic_id,
             CASE WHEN e.provider <> 'fake' THEN 2 WHEN t.slug <> 'other' THEN 1 ELSE 0 END AS rank
      FROM core.articles a
      LEFT JOIN core.topics t ON t.id = a.primary_topic_id
      LEFT JOIN core.enrichments e ON e.article_id = a.id AND e.is_current
      WHERE a.story_id {which}),
    topic AS (
      SELECT DISTINCT ON (story_id) story_id, topic_id
      FROM (SELECT story_id, rank, topic_id, count(*) AS n, min(published_at) AS first_at
            FROM member WHERE topic_id IS NOT NULL GROUP BY story_id, rank, topic_id) counted
      ORDER BY story_id, rank DESC, n DESC, first_at, topic_id)
    UPDATE core.stories st SET
      first_published_at = agg.first_at,
      last_published_at = agg.last_at,
      published_date = (agg.first_at AT TIME ZONE :tz)::date,
      primary_topic_id = (SELECT topic_id FROM topic WHERE topic.story_id = st.id),
      representative_article_id = CASE
        WHEN st.representative_article_id = ANY(agg.members) THEN st.representative_article_id
        ELSE agg.members[1] END,
      updated_at = now()
    FROM (
      SELECT story_id, min(published_at) AS first_at, max(published_at) AS last_at,
             array_agg(id ORDER BY published_at, id) AS members
      FROM member GROUP BY story_id
    ) agg
    WHERE st.id = agg.story_id
"""
_REFRESH_SQL = text(_REFRESH.format(which="= ANY(:ids)"))
_REFRESH_RECENT_SQL = text(
    _REFRESH.format(which="IN (SELECT id FROM core.stories WHERE last_published_at >= :since)")
)


def refresh_stories(session: Session, tz: ZoneInfo, story_ids: set[int]) -> int:
    """Recompute time span, local date and majority topic of the given stories."""
    if not story_ids:
        return 0
    session.execute(_REFRESH_SQL, {"ids": sorted(story_ids), "tz": tz.key})
    return len(story_ids)


def _refresh_recent(session: Session, tz: ZoneInfo, since: datetime) -> int:
    """:func:`refresh_stories` for every story with news since then, chosen by the database: a
    run used to download thousands of ids only to send them back."""
    result = session.execute(_REFRESH_RECENT_SQL, {"since": since, "tz": tz.key})
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def rebuild(session: Session, settings: Settings, since: date) -> dict[str, Any]:
    """Re-cluster every article published on or after ``since`` (local date) from scratch.

    Use after changing ``STORY_SIMILARITY_THRESHOLD`` or ``STORY_MEMBER_SIMILARITY_THRESHOLD``.
    Story ids in the period change.
    """
    released = session.execute(
        update(Article).where(Article.published_date >= since).values(story_id=None)
    ).rowcount  # type: ignore[attr-defined]
    deleted = session.execute(
        text("""
        DELETE FROM core.stories st
        WHERE NOT EXISTS (SELECT 1 FROM core.articles a WHERE a.story_id = st.id)
    """)
    ).rowcount  # type: ignore[attr-defined]
    session.commit()
    stats = cluster_pending(session, settings)
    return {"articles_released": released, "stories_deleted": deleted, **stats.as_dict()}
