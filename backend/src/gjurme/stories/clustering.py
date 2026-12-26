"""CLUSTER stage: group articles that report the same event into stories (``core.stories``).

Every pair of articles gets a score, how likely the two report one event (``pairs.py``). Then
stories grow from single articles: the two groups whose reports match best *on average* join
first, then the next best, until no two groups match well enough (average-link clustering).

* A pair of reports needs a score of ``STORY_PAIR_THRESHOLD`` to start a story. Larger groups
  need less, down to ``STORY_GROUP_THRESHOLD`` from ``MANY_PAIRS`` pairs on: an average over
  many pairs is firmer evidence than one pair.
* The average is over *all* pairs of the two groups. One report that resembles both of two
  events cannot chain them together.
* A story spans at most ``STORY_WINDOW`` from its first to its last article. A fixed window, not
  a rolling one: rolling windows chain separate occurrences of a recurring event (two dialogue
  rounds in Brussels four days apart) into one story.
* A near-verbatim copy (``duplicate_of_id``, dedup layer L4) scores 1 with its original.

An article is clustered once its analysis is done, or after ``story_enrichment_wait_minutes``
without one (budget spent, kill switch): the scores read the analysis' place and person names.
An article clustered without names takes its places from the headline words that earlier analyses
typed as places.

**Stories stay open for two days.** Each run groups the articles of the last ``STORY_WINDOW``
again, together with the new ones: what the first two reports of an event look like says little,
and a guess made on them can be corrected when the others arrive. Most articles never move. The
group that holds most of a story's articles keeps its id, so its URL stays valid; a story that is
left without articles keeps its row and points at the story that took most of them
(``merged_into_id``). A story older than the loaded days is only ever joined, never taken apart.

``rebuild`` re-clusters a period from scratch after a threshold change. The word weights come
from all articles loaded for the batch (the batch ± the story window), i.e. the news of the same
few days. The grouping itself (:func:`group`) reads no database: ``gjurme stories-eval`` runs it
on hand-labelled live news to measure it. See docs/DECISIONS.md (ADR-020, ADR-047) and
docs/TESTING.md.
"""

from __future__ import annotations

import heapq
import logging
import time
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session

from gjurme.config import Settings
from gjurme.db.models import Article, Entity, Story
from gjurme.stories.pairs import (
    DIFFERENT_EVENT,
    STORY_WINDOW,
    WEIGHTS,
    PairScorer,
    Weights,
    neighbours,
)
from gjurme.stories.row_cache import CHUNK_SECONDS, Chunk, LoadedRow, RowCache
from gjurme.stories.similarity import (
    BROAD_PLACES,
    EXCERPT_MAX_WORDS,
    Doc,
    cosine,
    name_stems,
    resolve_names,
)

log = logging.getLogger(__name__)

# Added to the score of two reports that already share a story: a borderline article stays where
# it is, instead of changing its story back and forth with every small change of word weights.
STAY = 0.05
MANY_PAIRS = 4  # from this many pairs of headlines on, STORY_GROUP_THRESHOLD decides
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
    articles_moved: int = 0  # from a story that goes on without them
    stories_merged: int = 0  # left without articles
    stories_refreshed: int = 0
    batches: int = 0
    time_limited: bool = False  # stopped starting batches after CLUSTER_MAX_SECONDS

    def as_dict(self) -> dict[str, Any]:
        return {
            "considered": self.considered,
            "joined_existing": self.joined_existing,
            "new_stories": self.new_stories,
            "articles_moved": self.articles_moved,
            "stories_merged": self.stories_merged,
            "stories_refreshed": self.stories_refreshed,
            "batches": self.batches,
            "time_limited": self.time_limited,
        }


@dataclass(frozen=True, slots=True)
class ClusterParams:
    """What can be tuned, from the settings ``STORY_*`` (docs/DECISIONS.md, ADR-047)."""

    pair_threshold: float  # score one pair of reports needs to share a story
    group_threshold: float  # average score that MANY_PAIRS or more pairs need
    idf_power: float  # IDF weights raised to this power (1 = plain TF-IDF)
    weights: Weights = WEIGHTS

    @classmethod
    def from_settings(cls, settings: Settings) -> ClusterParams:
        return cls(
            pair_threshold=settings.story_pair_threshold,
            group_threshold=settings.story_group_threshold,
            idf_power=settings.story_idf_power,
        )

    def with_weights(self, weights: Weights) -> ClusterParams:
        return replace(self, weights=weights)

    def needed(self, pairs: int) -> float:
        """The average score two groups need that have ``pairs`` pairs of headlines between
        them. Copies of one headline count once: repeating it adds no evidence."""
        few = max(0.0, 1.0 - (pairs - 1) / (MANY_PAIRS - 1))
        return self.group_threshold + few * (self.pair_threshold - self.group_threshold)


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
    """Articles published in [start, end] as clustering documents (names resolved).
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
    g = group(rows, set(batch_ids), ClusterParams.from_settings(settings), spans=spans, stats=stats)

    # Insert the new stories, then point every article whose story changed at its story.
    by_id = {r.id: r for r in rows}
    real: dict[int, int] = {}
    for key, members in g.members.items():
        if key >= 0:
            real[key] = key
            continue
        times = [by_id[m].published_at for m in members]
        story = Story(
            first_published_at=min(times),
            last_published_at=max(times),
            published_date=min(times).date(),  # corrected to the local date by refresh_stories
        )
        session.add(story)
        session.flush()
        real[key] = story.id
    # A story left without articles hands over all it has (also those outside the loaded days);
    # its row stays and points at the story that took most of them, as do rows that pointed at it.
    touched: set[int] = set(g.shrunk)
    for gone, key in g.merged_into.items():
        keep = real[key]
        session.execute(update(Article).where(Article.story_id == gone).values(story_id=keep))
        session.execute(
            update(Story)
            .where(or_(Story.id == gone, Story.merged_into_id == gone))
            .values(merged_into_id=keep, representative_article_id=None)
        )
        touched.add(keep)
    assignments: dict[int, list[int]] = defaultdict(list)
    for article_id, key in g.story_of.items():
        if by_id[article_id].story_id != real[key]:
            assignments[real[key]].append(article_id)
    for story_id, article_ids in assignments.items():
        session.execute(
            update(Article).where(Article.id.in_(article_ids)).values(story_id=story_id)
        )
    touched |= set(assignments)
    if g.shrunk:  # a summary may tell what a report said that is no longer in the story
        session.execute(
            update(Story)
            .where(Story.id.in_(g.shrunk))
            .values(
                summary_sq=None,
                summary_en=None,
                summary_model=None,
                summary_at=None,
                summary_outlets=None,
            )
        )
    for key, members in g.members.items():
        if real[key] in touched:
            session.execute(
                update(Story)
                .where(Story.id == real[key])
                .values(representative_article_id=g.most_typical(members))
            )
    return touched


@dataclass(slots=True)
class Grouping:
    """The outcome of :func:`group`. Stories have their stored id as key, or a negative number
    when this grouping created them."""

    story_of: dict[int, int]  # article id -> story key, for every article that was grouped
    members: dict[int, list[int]]  # story key -> its (loaded) articles, in publication order
    merged_into: dict[int, int]  # stored story left without articles -> the story that has most
    shrunk: set[int]  # stored stories that lost articles and go on
    vectors: dict[int, dict[str, float]]  # article id -> its weighted words

    def most_typical(self, members: Sequence[int]) -> int:
        """The article whose wording is closest to all of ``members`` (the first on a tie)."""
        centroid: dict[str, float] = defaultdict(float)
        for m in members:
            for term, weight in self.vectors[m].items():
                centroid[term] += weight
        return max(members, key=lambda m: round(cosine(self.vectors[m], centroid), 6))


@dataclass(slots=True)
class _Group:
    members: list[int]  # positions in ``rows``
    first_at: datetime
    last_at: datetime
    headlines: set[frozenset[str]]  # the different wordings, as word stems
    stored: int | None = None  # the story it is, when that reaches beyond the loaded days
    links: dict[int, float] = field(default_factory=dict)  # other group -> summed pair scores
    version: int = 0  # raised when it grows: older offers to join it no longer count

    def spans_with(self, other: _Group) -> timedelta:
        return max(self.last_at, other.last_at) - min(self.first_at, other.first_at)


def group(
    rows: Sequence[_Row],
    wanted: set[int],
    params: ClusterParams,
    *,
    spans: dict[int, tuple[datetime, datetime]] | None = None,
    stats: ClusterStats | None = None,
) -> Grouping:
    """Group the ``wanted`` articles of ``rows`` (in publication order, names resolved)
    with those that already have a story. The remaining rows only count for the word weights.
    ``spans`` are the stored stories' full time spans: a story that reaches beyond the loaded
    rows stays whole. No database access: ``gjurme stories-eval`` runs exactly this."""
    stats = stats if stats is not None else ClusterStats()
    scorer = PairScorer(
        [r.doc for r in rows],
        [r.published_at for r in rows],
        idf_power=params.idf_power,
        weights=params.weights,
    )
    active = [i for i, r in enumerate(rows) if r.id in wanted or r.story_id is not None]
    groups = _starting_groups(rows, active, spans or {})
    _link(groups, rows, active, scorer)
    _join(groups, params)
    outcome = _name_stories(
        groups, rows, {r.id: v for r, v in zip(rows, scorer.vectors, strict=True)}
    )

    stats.considered += len(wanted)
    stats.joined_existing += sum(
        1 for i in active if rows[i].id in wanted and outcome.story_of[rows[i].id] >= 0
    )
    stats.new_stories += sum(1 for key in outcome.members if key < 0)
    stats.stories_merged += len(outcome.merged_into)
    stats.articles_moved += sum(
        1
        for i in active
        if (old := rows[i].story_id) in outcome.shrunk and outcome.story_of[rows[i].id] != old
    )
    return outcome


def _starting_groups(
    rows: Sequence[_Row], active: Sequence[int], spans: dict[int, tuple[datetime, datetime]]
) -> dict[int, _Group]:
    """One group per article; the articles of a story that reaches beyond the loaded rows start
    as one, with the story's whole span."""
    loaded: dict[int, list[int]] = defaultdict(list)
    for i in active:
        story_id = rows[i].story_id
        if story_id is not None:
            loaded[story_id].append(i)
    groups: dict[int, _Group] = {}
    for story_id, members in loaded.items():
        first, last = rows[members[0]].published_at, rows[members[-1]].published_at
        stored_first, stored_last = spans.get(story_id, (first, last))
        if stored_first < first or stored_last > last:
            groups[members[0]] = _Group(
                members,
                min(first, stored_first),
                max(last, stored_last),
                {rows[i].doc.headline for i in members},
                stored=story_id,
            )
    whole = {i for g in groups.values() for i in g.members}
    for i in active:
        if i not in whole:
            at = rows[i].published_at
            groups[i] = _Group([i], at, at, {rows[i].doc.headline})
    return dict(sorted(groups.items()))


def _link(
    groups: dict[int, _Group], rows: Sequence[_Row], active: Sequence[int], scorer: PairScorer
) -> None:
    """Score the article pairs and sum them up per pair of groups."""
    scores = {(i, j): scorer.score(i, j) for i, j in scorer.candidates(active)}
    for (i, j), score in scores.items():
        if score != DIFFERENT_EVENT and rows[i].story_id == rows[j].story_id is not None:
            scores[i, j] = score + STAY
    position = {rows[i].id: i for i in active}
    for i in active:
        original = position.get(rows[i].duplicate_of_id or 0)
        if original is not None and original != i:
            scores[min(i, original), max(i, original)] = 1.0
    group_of = {i: key for key, g in groups.items() for i in g.members}
    for i, near in neighbours(scores).items():
        links = groups[group_of[i]].links
        for j, score in near.items():
            if group_of[j] != group_of[i]:
                links[group_of[j]] = links.get(group_of[j], 0.0) + score


def _join(groups: dict[int, _Group], params: ClusterParams) -> None:
    """Join the two best-matching groups until none match well enough. ``groups`` is keyed by
    each group's first article and changed in place."""
    offers: list[tuple[float, int, int, int, int]] = []

    def offer(a: int, b: int) -> None:
        a, b = min(a, b), max(a, b)
        x, y = groups[a], groups[b]
        average = x.links[b] / (len(x.members) * len(y.members))
        # Rounded, so that the order in which scores were added up never decides a tie.
        margin = round(average - params.needed(len(x.headlines) * len(y.headlines)), 9)
        if margin >= 0 and x.spans_with(y) <= STORY_WINDOW:
            heapq.heappush(offers, (-margin, a, b, x.version, y.version))

    for a, g in groups.items():
        for b in g.links:
            if a < b:
                offer(a, b)
    while offers:
        _, a, b, version_a, version_b = heapq.heappop(offers)
        if a not in groups or b not in groups:
            continue
        x, y = groups[a], groups[b]
        if x.version != version_a or y.version != version_b:
            continue
        del groups[b]
        x.members = sorted([*x.members, *y.members])
        x.first_at, x.last_at = min(x.first_at, y.first_at), max(x.last_at, y.last_at)
        x.headlines |= y.headlines
        x.stored = x.stored if x.stored is not None else y.stored
        x.version += 1
        del x.links[b]
        for c, score in y.links.items():
            if c == a:
                continue
            links = groups[c].links
            del links[b]
            links[a] = x.links[c] = x.links.get(c, 0.0) + score
        for c in x.links:
            offer(a, c)


def _name_stories(
    groups: dict[int, _Group], rows: Sequence[_Row], vectors: dict[int, dict[str, float]]
) -> Grouping:
    """Give each group the stored story it continues, or a new key. A story goes on as the group
    that holds most of its articles (the earliest on a tie); a group that continues several takes
    the one that reaches beyond the loaded days, then the one it has most articles of, then the
    oldest."""
    claims: list[tuple[bool, int, int, int]] = []
    taken_by: dict[int, Counter[int]] = defaultdict(Counter)  # story -> articles per group
    for key, g in groups.items():
        for i in g.members:
            story_id = rows[i].story_id
            if story_id is not None:
                taken_by[story_id][key] += 1
    for story_id, shares in taken_by.items():
        claims += [(groups[k].stored != story_id, -n, story_id, k) for k, n in shares.items()]
    name: dict[int, int] = {}
    continued: set[int] = set()
    for _, _, story_id, key in sorted(claims):
        if key not in name and story_id not in continued:
            name[key] = story_id
            continued.add(story_id)
    for n, key in enumerate((k for k in groups if k not in name), 1):
        name[key] = -n

    members = {name[key]: [rows[i].id for i in g.members] for key, g in groups.items()}
    merged_into = {
        story_id: name[max(shares, key=lambda k: (shares[k], -k))]
        for story_id, shares in taken_by.items()
        if story_id not in continued
    }
    return Grouping(
        story_of={m: key for key, ms in members.items() for m in ms},
        members=members,
        merged_into=merged_into,
        shrunk={s for s, shares in taken_by.items() if s in continued and len(shares) > 1},
        vectors=vectors,
    )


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

    Use after changing ``STORY_PAIR_THRESHOLD`` or ``STORY_GROUP_THRESHOLD``.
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
