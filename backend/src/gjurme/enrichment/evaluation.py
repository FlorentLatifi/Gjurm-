"""Measure the quality of the article analysis on hand-labelled real news (``gjurme enrich-eval``).

The gold set is a sample of live articles (``gjurme enrich-sample``) that the operator labels by
hand: the primary topic, the tone and the named entities of each. Only metadata and derived data
are kept (ADR-003): headline, outlet, time, URL, labels and, once a model run has recorded them,
the *tokens* of headline and excerpt — the distinct folded words, sorted, which is all the
grounding check reads of the text and cannot be read back as it. Never the excerpt.

A **recorded run** (``gjurme enrich-eval record``, the *Enrichment evaluation* workflow) reads
each article's excerpt from the database, asks every provider for its analysis exactly as the
ENRICH stage does (same prompt, same batching), and keeps each answer's raw text, status and
latency. Scoring then sends every recorded answer through the pipeline's own parse, repair,
validation and grounding (``service._finish``) against the stored tokens, so a change in that code
shows in the scores without calling a model again. The keyword rules are run anew every time.

**Scores**, per provider: primary-topic accuracy and macro-F1 over the topics, tone accuracy,
entity precision and recall (one name in another case — "Kosova", "Kosovës", "Kosovën" — is one
entity, as in the pipeline: ``entities.same_entity``), names the model invented (dropped by the
grounding check because the text does not contain them), the share of answers that were valid
JSON, and the latency per article. Gold entities the input does not contain (a labeller who read
the whole article) are left out of recall: no model could have found them.
"""

from __future__ import annotations

import json
import math
import random
import re
import statistics
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from gjurme.enrichment.entities import same_entity
from gjurme.enrichment.grounding import _tokens, ground_entities
from gjurme.enrichment.prompt import ArticleInput
from gjurme.enrichment.providers import LLMProvider
from gjurme.enrichment.schema import EntityOut
from gjurme.ingestion.normalize import normalize_key
from gjurme.taxonomy import TOPIC_SLUGS

SENTIMENTS = ("negative", "neutral", "positive")
RULES_CI = "keyword rules (headline + input words, rerun in CI)"
ENTITY_TYPES = ("person", "organization", "location")
FORMAT = 1  # of the gold and recorded files


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# ------------------------------------------------------------------------------------------------
# Sample: articles of the last days from the public API (no database, nothing woken but the CDN)
# ------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Candidate:
    article_id: int
    outlet: str
    source_name: str
    published_at: str
    title: str
    url: str
    topic: str | None  # the live analysis' topic: only to spread the sample over topics
    story_id: int | None


def _get(client: httpx.Client, url: str, params: dict[str, Any]) -> Any:
    for attempt in range(4):
        resp = client.get(url, params=params)
        if resp.status_code < 500 and resp.status_code != 429:
            resp.raise_for_status()
            return resp.json()
        time.sleep(2 * (attempt + 1))
    resp.raise_for_status()
    return resp.json()


def fetch_candidates(
    client: httpx.Client, api: str, *, days: int, until: date, per_outlet: int
) -> list[Candidate]:
    """The newest articles of every outlet in the window, without the hidden copies."""
    sources = _get(client, f"{api}/api/v1/sources", {})
    slugs = sorted(s["slug"] for s in (sources["items"] if isinstance(sources, dict) else sources))
    out: list[Candidate] = []
    for slug in slugs:
        page, seen = 1, 0
        while seen < per_outlet:
            data = _get(
                client,
                f"{api}/api/v1/articles",
                {
                    "source": slug,
                    "days": days,
                    "to": until.isoformat(),
                    "page_size": 100,
                    "page": page,
                },
            )
            for a in data["items"]:
                seen += 1
                if a.get("duplicate_of_id") or a.get("enrichment_status") != "succeeded":
                    continue
                out.append(
                    Candidate(
                        article_id=a["id"],
                        outlet=a["source_slug"],
                        source_name=a["source_name"],
                        published_at=a["published_at"],
                        title=a["title"],
                        url=a["url"],
                        topic=a.get("topic_slug"),
                        story_id=a.get("story_id"),
                    )
                )
            if page >= data["pages"]:
                break
            page += 1
    return out


def choose(candidates: Sequence[Candidate], size: int, seed: int) -> list[Candidate]:
    """``size`` articles spread over topics and outlets, one per story.

    Every topic the window has gets up to ``floor`` articles first (rare topics are what a
    sample of the newest headlines misses), the rest follows the topics' share of the window.
    Within a topic the outlet with the fewest articles chosen so far goes first.
    """
    rng = random.Random(seed)  # noqa: S311 - a reproducible sample, not a secret
    pool = list(candidates)
    rng.shuffle(pool)
    by_topic: dict[str, list[Candidate]] = defaultdict(list)
    for c in pool:
        by_topic[c.topic or "other"].append(c)
    topics = sorted(by_topic)
    floor = max(1, size // (2 * max(1, len(topics))))
    quota = {t: min(floor, len(by_topic[t])) for t in topics}
    rest = size - sum(quota.values())
    total = sum(len(v) for v in by_topic.values())
    for t in topics:
        quota[t] = min(len(by_topic[t]), quota[t] + math.floor(rest * len(by_topic[t]) / total))
    # rounding leaves a few places: the largest topics take them
    for t in sorted(topics, key=lambda t: -len(by_topic[t])):
        if sum(quota.values()) >= size:
            break
        if quota[t] < len(by_topic[t]):
            quota[t] += 1
    per_outlet: Counter[str] = Counter()
    stories: set[int] = set()
    chosen: list[Candidate] = []
    for t in topics:
        left = list(by_topic[t])
        taken = 0
        while taken < quota[t] and left:
            left.sort(key=lambda c: per_outlet[c.outlet])
            c = left.pop(0)
            if c.story_id is not None and c.story_id in stories:
                continue
            chosen.append(c)
            per_outlet[c.outlet] += 1
            if c.story_id is not None:
                stories.add(c.story_id)
            taken += 1
    chosen.sort(key=lambda c: (c.published_at, c.article_id))
    return chosen[:size]


def entity_candidates(client: httpx.Client, api: str, article_id: int) -> list[dict[str, str]]:
    """The live analysis' entities of one article: a starting point for the labeller."""
    data = _get(client, f"{api}/api/v1/articles/{article_id}", {})
    return [
        {"name": e["name"], "type": e["type"]}
        for e in data.get("entities") or []
        if e.get("type") in ENTITY_TYPES
    ]


def sample_from_api(
    api: str,
    *,
    size: int = 150,
    days: int = 7,
    until: date,
    seed: int = 2026,
    per_outlet: int = 200,
    user_agent: str = "GjurmeBot/1.0 (enrich-eval sample)",
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    own = client is None
    http = client or httpx.Client(timeout=60, headers={"User-Agent": user_agent})
    try:
        chosen = choose(
            fetch_candidates(http, api, days=days, until=until, per_outlet=per_outlet),
            size,
            seed,
        )
        articles = [
            {
                "id": i,
                "article_id": c.article_id,
                "outlet": c.outlet,
                "source_name": c.source_name,
                "published_at": c.published_at,
                "title": c.title,
                "url": c.url,
                "candidates": entity_candidates(http, api, c.article_id),
                "topic": None,
                "sentiment": None,
                "entities": None,
            }
            for i, c in enumerate(chosen, 1)
        ]
    finally:
        if own:
            http.close()
    return {
        "format": FORMAT,
        "about": (
            "Gold set for gjurme enrich-eval: live articles labelled by hand (topic, sentiment, "
            "entities). Derived data only (ADR-003): no article text. `candidates` are the live "
            "analysis' entities when the sample was drawn, a starting point for the labels."
        ),
        "collected_at": _iso(datetime.now(UTC)),
        "window": {"days": days, "until": until.isoformat()},
        "seed": seed,
        "articles": articles,
    }


def dumps(data: dict[str, Any], key: str = "articles") -> str:
    """JSON with one item per line (readable diffs)."""
    head = {k: v for k, v in data.items() if k != key}
    lines = [json.dumps(a, ensure_ascii=False, sort_keys=False) for a in data[key]]
    body = ",\n    ".join(lines)
    inner = json.dumps(head, ensure_ascii=False, indent=2)[:-2]
    return f'{inner},\n  "{key}": [\n    {body}\n  ]\n}}\n'


# ------------------------------------------------------------------------------------------------
# Gold set
# ------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class GoldArticle:
    id: int
    article_id: int
    outlet: str
    source_name: str
    published_at: datetime
    title: str
    topic: str | None  # None: not labelled yet (a run can be recorded before the labels)
    sentiment: str | None
    entities: tuple[EntityOut, ...]
    tokens: tuple[str, ...] = ()  # folded words of headline + excerpt, once recorded
    url: str = ""  # only the keyword rules read it (the outlet's section)

    def article_input(self, excerpt: str | None = None) -> ArticleInput:
        """The input as the ENRICH stage builds it: the real excerpt when recording, else the
        tokens, which give the grounding check the same answer (it reads only folded words)."""
        return ArticleInput(
            source_name=self.source_name,
            published=self.published_at.date(),
            title=self.title,
            excerpt=excerpt if excerpt is not None else (" ".join(self.tokens) or None),
            url=self.url,
        )


class GoldError(ValueError):
    pass


def load_gold(
    path: Path, tokens: dict[int, list[str]] | None = None, *, labelled_only: bool = True
) -> list[GoldArticle]:
    """The articles of a gold file: the labelled ones (skipped ones never), or all of them."""
    data = json.loads(path.read_text("utf-8"))
    out: list[GoldArticle] = []
    for a in data["articles"]:
        labelled = a.get("topic") is not None
        if a.get("skip") or (labelled_only and not labelled):
            continue
        if labelled and a["topic"] not in TOPIC_SLUGS:
            raise GoldError(f"article {a['id']}: unknown topic {a['topic']!r}")
        if labelled and a.get("sentiment") not in SENTIMENTS:
            raise GoldError(f"article {a['id']}: sentiment must be one of {SENTIMENTS}")
        ents = []
        for e in (a.get("entities") or []) if labelled else []:
            if e.get("type") not in ENTITY_TYPES or len(str(e.get("name", "")).strip()) < 2:
                raise GoldError(f"article {a['id']}: bad entity {e!r}")
            ents.append(EntityOut(name=e["name"].strip(), type=e["type"]))
        toks = (tokens or {}).get(a["id"]) or a.get("tokens") or []
        out.append(
            GoldArticle(
                id=a["id"],
                article_id=a["article_id"],
                outlet=a["outlet"],
                source_name=a["source_name"],
                published_at=_parse_time(a["published_at"]),
                title=a["title"],
                topic=a.get("topic"),
                sentiment=a.get("sentiment"),
                entities=tuple(ents),
                tokens=tuple(toks),
                url=a.get("url") or "",
            )
        )
    return out


def text_tokens(title: str, excerpt: str | None) -> list[str]:
    """The distinct folded words of headline and excerpt, sorted: what grounding reads."""
    return sorted(set(_tokens(f"{title}\n{excerpt or ''}")))


# ------------------------------------------------------------------------------------------------
# Recording a run (needs the excerpts: the database, inside the workflow; nothing of them is kept)
# ------------------------------------------------------------------------------------------------
@dataclass(slots=True)
class Record:
    id: int
    status: str  # succeeded | invalid | failed | refused (the provider's answer, before scoring)
    raw: str | None
    latency_ms: int | None  # per article: a request for several articles is divided by them
    batched: bool = False
    error_kind: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "raw": self.raw,
            "latency_ms": self.latency_ms,
            "batched": self.batched,
            "error_kind": self.error_kind,
        }


MAX_RAW = 6000  # an answer longer than any valid analysis is cut (it is invalid anyway)


def record_run(
    gold: Sequence[GoldArticle],
    excerpts: dict[int, str | None],
    provider: LLMProvider,
    *,
    batch_size: int = 1,
    max_output_tokens: int = 1500,
    pause_seconds: float = 0.0,
    progress: Callable[[int, int], None] | None = None,
) -> list[Record]:
    """Every article through ``provider`` as the ENRICH stage sends it (``call_llm_batch``)."""
    from gjurme.enrichment.prompt import input_hash
    from gjurme.enrichment.service import QueueItem, call_llm_batch

    items = []
    for g in gold:
        art = g.article_input(excerpts.get(g.article_id) or "")
        items.append((QueueItem(g.article_id, 0, art, input_hash(art, provider.model)), g.id))
    records: list[Record] = []
    for start in range(0, len(items), max(1, batch_size)):
        chunk = items[start : start + max(1, batch_size)]
        outcomes = call_llm_batch(
            provider, [(item, Decimal(0)) for item, _ in chunk], max_output_tokens * len(chunk)
        )
        for (_, gid), o in zip(chunk, outcomes, strict=True):
            per_article = None
            if o.latency_ms is not None:
                per_article = round(o.latency_ms / (1 if o.batch_fallback else len(chunk)))
            raw = o.raw_text[:MAX_RAW] if o.raw_text else None
            status = o.status if o.status in ("failed", "refused") else "succeeded"
            if o.status == "invalid":
                status = "succeeded"  # the answer arrived; scoring decides whether it is valid
            records.append(
                Record(
                    id=gid,
                    status=status,
                    raw=raw if status == "succeeded" else None,
                    latency_ms=per_article,
                    batched=len(chunk) > 1 and not o.batch_fallback,
                    error_kind=o.error_kind if status != "succeeded" else None,
                )
            )
        if progress:
            progress(len(records), len(items))
        if pause_seconds:
            time.sleep(pause_seconds)
    return records


def excerpts_from_db(session: Any, article_ids: Sequence[int]) -> dict[int, str | None]:
    """The stored excerpts (purged after 90 days: record a gold set while it is fresh)."""
    from sqlalchemy import text

    rows = session.execute(
        text("SELECT id, excerpt FROM core.articles WHERE id = ANY(:ids)"),
        {"ids": list(article_ids)},
    )
    return {int(r.id): r.excerpt for r in rows}


def recorded_file(
    gold: Sequence[GoldArticle],
    excerpts: dict[int, str | None],
    providers: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """A recorded run as stored: the tokens of each input (never the excerpt) and the answers."""
    from gjurme.enrichment.prompt import PROMPT_VERSION
    from gjurme.enrichment.schema import SCHEMA_VERSION

    return {
        "format": FORMAT,
        "recorded_at": _iso(datetime.now(UTC)),
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "missing_excerpt": sorted(g.id for g in gold if not excerpts.get(g.article_id)),
        "tokens": {str(g.id): text_tokens(g.title, excerpts.get(g.article_id)) for g in gold},
        "providers": providers,
    }


def merge_recorded(parts: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Shards of one run (``--shard``) as one file: tokens and records joined, by article id."""
    if not parts:
        raise GoldError("nothing to merge")
    out = {k: v for k, v in parts[0].items() if k not in ("tokens", "providers", "missing_excerpt")}
    tokens: dict[str, list[str]] = {}
    missing: set[int] = set()
    providers: dict[str, dict[str, Any]] = {}
    for part in parts:
        tokens.update(part["tokens"])
        missing.update(part.get("missing_excerpt", []))
        for name, prov in part["providers"].items():
            slot = providers.setdefault(name, {**prov, "records": []})
            slot["records"].extend(prov["records"])
    for prov in providers.values():
        prov["records"].sort(key=lambda r: r["id"])
    out["tokens"] = dict(sorted(tokens.items(), key=lambda kv: int(kv[0])))
    out["missing_excerpt"] = sorted(missing)
    out["providers"] = providers
    return out


CHUNK = 3000
_LOG_LINE = re.compile(r"RECORDED (\S+) (\d+)/(\d+) (.*)$")


def log_chunks(data: dict[str, Any], tag: str) -> list[str]:
    """A recorded run as log lines (``RECORDED <tag> i/n <chunk>``): job logs are what this
    environment can read back, and long lines may be cut."""
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    parts = [text[i : i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
    return [f"RECORDED {tag} {i}/{len(parts)} {p}" for i, p in enumerate(parts, 1)]


def from_logs(logs: Iterable[str]) -> list[dict[str, Any]]:
    """The recorded runs printed by ``log_chunks`` in job logs (timestamps and all)."""
    chunks: dict[str, dict[int, str]] = defaultdict(dict)
    totals: dict[str, int] = {}
    for log in logs:
        for line in log.splitlines():
            m = _LOG_LINE.search(line.rstrip("\r"))
            if m:
                tag, i, n, part = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4)
                chunks[tag][i] = part
                totals[tag] = n
    out = []
    for tag, parts in sorted(chunks.items()):
        if len(parts) != totals[tag]:
            raise GoldError(f"{tag}: {len(parts)} of {totals[tag]} chunks in the logs")
        out.append(json.loads("".join(parts[i] for i in range(1, totals[tag] + 1))))
    return out


# ------------------------------------------------------------------------------------------------
# Scoring
# ------------------------------------------------------------------------------------------------
@dataclass(slots=True)
class Prediction:
    id: int
    valid: bool  # the answer parsed into the schema (after the pipeline's repairs)
    repaired: bool = False
    failed: bool = False  # no answer at all (API error, refusal)
    topic: str | None = None
    sentiment: str | None = None
    entities: tuple[EntityOut, ...] = ()
    invented: tuple[str, ...] = ()  # names the grounding check dropped
    latency_ms: int | None = None


# What ``schema._repair`` fixed in an answer that then validated (the grounding's own flags, set
# by ``service._finish``, are not repairs: they are how names are checked against the text).
_REPAIR_FLAGS = frozenset(
    {
        "secondary_topics_repaired",
        "entities_deduplicated",
        "entities_truncated",
        "countries_repaired",
        "summary_truncated",
        "sentiment_inconsistent",
    }
)


def predict_recorded(
    gold: Sequence[GoldArticle], records: Iterable[dict[str, Any]]
) -> list[Prediction]:
    """Each recorded answer through the pipeline's parse, repair, validation and grounding."""
    from gjurme.enrichment.service import CallOutcome, QueueItem, _finish

    by_id = {g.id: g for g in gold}
    out: list[Prediction] = []
    for r in records:
        g = by_id.get(r["id"])
        if g is None:
            continue
        if r["status"] != "succeeded" or r.get("raw") is None:
            out.append(
                Prediction(id=g.id, valid=False, failed=True, latency_ms=r.get("latency_ms"))
            )
            continue
        item = QueueItem(g.article_id, 0, g.article_input(), "")
        o = _finish(CallOutcome(item=item, estimate=Decimal(0), status="succeeded"), r["raw"])
        out.append(_prediction(g.id, o, r.get("latency_ms")))
    return out


def _prediction(gid: int, o: Any, latency_ms: int | None) -> Prediction:
    if o.status != "succeeded" or o.output is None:
        return Prediction(id=gid, valid=False, latency_ms=latency_ms)
    flags = o.flags or {}
    repaired = any(k in _REPAIR_FLAGS or k.endswith("_clamped") for k in flags)
    return Prediction(
        id=gid,
        valid=True,
        repaired=repaired,
        topic=o.output.primary_topic,
        sentiment=o.output.sentiment,
        entities=tuple(o.output.entities),
        invented=tuple(flags.get("entities_ungrounded") or ()),
        latency_ms=latency_ms,
    )


def predict_rules(gold: Sequence[GoldArticle]) -> list[Prediction]:
    """The keyword rules (``FakeProvider``) on headline + tokens, anew: deterministic, $0."""
    from gjurme.enrichment.providers import FakeProvider
    from gjurme.enrichment.service import QueueItem, call_llm

    provider = FakeProvider()
    out = []
    for g in gold:
        item = QueueItem(g.article_id, 0, g.article_input(), "")
        started = time.perf_counter()
        o = call_llm(provider, item, Decimal(0))
        ms = round((time.perf_counter() - started) * 1000)
        out.append(_prediction(g.id, o, ms))
    return out


def _match_entities(gold: Sequence[EntityOut], pred: Sequence[EntityOut], *, typed: bool) -> int:
    """How many predicted entities are one of the gold ones, each gold entity used once."""
    used: set[int] = set()
    hits = 0
    for p in pred:
        pk = normalize_key(p.name)
        for i, g in enumerate(gold):
            if i in used:
                continue
            gk = normalize_key(g.name)
            if typed and p.type != g.type:
                continue
            # untyped: a name counts under either type's case endings
            if same_entity(pk, gk, g.type) or (not typed and same_entity(pk, gk, p.type)):
                used.add(i)
                hits += 1
                break
    return hits


def reachable_entities(g: GoldArticle) -> tuple[EntityOut, ...]:
    """The gold entities the input contains (the grounding check's own test)."""
    if not g.tokens:
        return g.entities
    kept, _ = ground_entities(list(g.entities), " ".join(g.tokens) + "\n" + g.title)
    return tuple(kept)


def _f1(p: float, r: float) -> float:
    return 0.0 if p + r == 0 else 2 * p * r / (p + r)


def macro_f1(pairs: Sequence[tuple[str, str | None]]) -> float:
    """Macro-F1 over the labels that occur in gold or predictions."""
    labels = {g for g, _ in pairs} | {p for _, p in pairs if p is not None}
    scores = []
    for lab in sorted(labels):
        tp = sum(1 for g, p in pairs if g == lab and p == lab)
        fp = sum(1 for g, p in pairs if g != lab and p == lab)
        fn = sum(1 for g, p in pairs if g == lab and p != lab)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        scores.append(_f1(prec, rec))
    return sum(scores) / len(scores) if scores else 0.0


@dataclass(slots=True)
class Scores:
    name: str
    articles: int
    answered: int
    valid: int
    repaired: int
    topic_accuracy: float
    topic_macro_f1: float
    sentiment_accuracy: float
    entity_precision: float
    entity_recall: float
    entity_f1: float
    entity_precision_untyped: float
    entity_recall_untyped: float
    invented_per_100: float
    articles_with_invented: float
    latency_median_ms: float | None
    latency_p90_ms: float | None
    topic_hits: int = 0
    sentiment_hits: int = 0
    confusion: dict[str, Counter[str]] = field(default_factory=dict)

    @property
    def valid_share(self) -> float:
        return self.valid / self.answered if self.answered else 0.0

    def as_dict(self) -> dict[str, Any]:
        keys = [
            "articles",
            "answered",
            "valid",
            "repaired",
            "topic_accuracy",
            "topic_macro_f1",
            "sentiment_accuracy",
            "entity_precision",
            "entity_recall",
            "entity_f1",
            "entity_precision_untyped",
            "entity_recall_untyped",
            "invented_per_100",
            "articles_with_invented",
            "latency_median_ms",
            "latency_p90_ms",
        ]
        out: dict[str, Any] = {"name": self.name}
        for k in keys:
            v = getattr(self, k)
            out[k] = round(v, 4) if isinstance(v, float) else v
        out["valid_share"] = round(self.valid_share, 4)
        return out


def score(name: str, gold: Sequence[GoldArticle], preds: Sequence[Prediction]) -> Scores:
    """Scores over the articles the analysis answered; an answer that is not valid JSON counts
    as wrong. No answer at all (an HTTP error, a used-up quota) is the provider's availability,
    not the analysis' quality: it is counted in ``answered``, not in the scores."""
    by_id = {p.id: p for p in preds}
    topic_pairs: list[tuple[str, str | None]] = []
    sent_hits = 0
    tp = tp_untyped = n_pred = n_gold = 0
    invented = 0
    with_invented = 0
    confusion: dict[str, Counter[str]] = defaultdict(Counter)
    answered: list[Prediction] = []
    for g in gold:
        if g.topic is None:
            raise GoldError(f"article {g.id} is not labelled")
        p = by_id.get(g.id) or Prediction(id=g.id, valid=False, failed=True)
        if p.failed:
            continue
        answered.append(p)
        topic_pairs.append((g.topic, p.topic if p.valid else None))
        confusion[g.topic][p.topic if p.valid and p.topic else "(invalid)"] += 1
        sent_hits += int(p.valid and p.sentiment == g.sentiment)
        gold_ents = reachable_entities(g)
        n_gold += len(gold_ents)
        if p.valid:
            n_pred += len(p.entities)
            tp += _match_entities(gold_ents, p.entities, typed=True)
            tp_untyped += _match_entities(gold_ents, p.entities, typed=False)
            invented += len(p.invented)
            with_invented += int(bool(p.invented))
    n = len(answered)
    prec = tp / n_pred if n_pred else 0.0
    rec = tp / n_gold if n_gold else 0.0
    lat = sorted(p.latency_ms for p in answered if p.latency_ms is not None)
    return Scores(
        name=name,
        articles=len(gold),
        answered=n,
        valid=sum(1 for p in answered if p.valid),
        repaired=sum(1 for p in answered if p.valid and p.repaired),
        topic_accuracy=sum(1 for gt, pt in topic_pairs if gt == pt) / n if n else 0.0,
        topic_macro_f1=macro_f1(topic_pairs),
        sentiment_accuracy=sent_hits / n if n else 0.0,
        entity_precision=prec,
        entity_recall=rec,
        entity_f1=_f1(prec, rec),
        entity_precision_untyped=tp_untyped / n_pred if n_pred else 0.0,
        entity_recall_untyped=tp_untyped / n_gold if n_gold else 0.0,
        invented_per_100=100 * invented / n if n else 0.0,
        articles_with_invented=with_invented / n if n else 0.0,
        latency_median_ms=statistics.median(lat) if lat else None,
        latency_p90_ms=lat[min(len(lat) - 1, math.ceil(0.9 * len(lat)) - 1)] if lat else None,
        topic_hits=sum(1 for gt, pt in topic_pairs if gt == pt),
        sentiment_hits=sent_hits,
        confusion=dict(confusion),
    )


# ------------------------------------------------------------------------------------------------
# Files: recorded runs, the baseline, the report
# ------------------------------------------------------------------------------------------------
def load_recorded(path: Path) -> dict[str, Any]:
    """A recorded run: ``{"tokens": {id: [...]}, "providers": {name: {meta, records}}}``."""
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    if data.get("format") != FORMAT:
        raise GoldError(f"{path}: unknown format {data.get('format')!r}")
    return data


def evaluate(gold_path: Path, recorded_paths: Sequence[Path]) -> list[Scores]:
    """The keyword rules, then every provider of every recorded run."""
    tokens: dict[int, list[str]] = {}
    runs = [load_recorded(p) for p in recorded_paths]
    for run in runs:
        tokens.update({int(k): v for k, v in run.get("tokens", {}).items()})
    gold = load_gold(gold_path, tokens)
    if not gold:
        raise GoldError(f"{gold_path}: no labelled article")
    results = [score(RULES_CI, gold, predict_rules(gold))]
    for run in runs:
        for name, prov in run["providers"].items():
            results.append(score(name, gold, predict_recorded(gold, prov["records"])))
    return results


@dataclass(slots=True)
class Answers:
    """What needs no label: over every recorded article of the gold set."""

    name: str
    articles: int
    answered: int
    valid: int
    repaired: int
    invented_per_100: float
    articles_with_invented: float
    latency_median_ms: float | None
    latency_p90_ms: float | None


def label_free(gold_path: Path, recorded_paths: Sequence[Path]) -> list[Answers]:
    """Valid JSON, invented names and latency of every recorded answer, labelled or not."""
    runs = [load_recorded(p) for p in recorded_paths]
    tokens: dict[int, list[str]] = {}
    for run in runs:
        tokens.update({int(k): v for k, v in run.get("tokens", {}).items()})
    gold = load_gold(gold_path, tokens, labelled_only=False)
    out = []
    for run in runs:
        for name, prov in run["providers"].items():
            preds = [p for p in predict_recorded(gold, prov["records"]) if not p.failed]
            valid = [p for p in preds if p.valid]
            lat = sorted(p.latency_ms for p in preds if p.latency_ms is not None)
            n = len(preds)
            out.append(
                Answers(
                    name=name,
                    articles=len(gold),
                    answered=n,
                    valid=len(valid),
                    repaired=sum(1 for p in valid if p.repaired),
                    invented_per_100=100 * sum(len(p.invented) for p in valid) / n if n else 0.0,
                    articles_with_invented=sum(1 for p in valid if p.invented) / n if n else 0.0,
                    latency_median_ms=statistics.median(lat) if lat else None,
                    latency_p90_ms=(
                        lat[min(len(lat) - 1, math.ceil(0.9 * len(lat)) - 1)] if lat else None
                    ),
                )
            )
    return out


def report_label_free(rows: Sequence[Answers]) -> str:
    head = (
        "| Analysis | Answered | Valid JSON | Invented names / 100 articles | "
        "Articles with an invented name | Latency / article (median, p90) |\n"
        "|---|---|---|---|---|---|"
    )
    body = [
        f"| {r.name} | {r.answered}/{r.articles} | {_pct_ci(r.valid, r.answered)}"
        f"{f', {r.repaired} repaired' if r.repaired else ''} | {r.invented_per_100:.1f} | "
        f"{_pct(r.articles_with_invented)} | {_ms(r.latency_median_ms)}, {_ms(r.latency_p90_ms)} |"
        for r in rows
    ]
    n = rows[0].articles if rows else 0
    return (
        "\n".join([head, *body])
        + f"\n\nEvery recorded article of the gold set ({n}), labelled or not: "
        "these need no label.\n"
    )


BASELINE_KEYS = (
    "topic_accuracy",
    "topic_macro_f1",
    "sentiment_accuracy",
    "entity_precision",
    "entity_recall",
    "valid_share",
)
LOWER_IS_BETTER = ("invented_per_100",)


def regressions(
    results: Sequence[Scores], baseline: dict[str, dict[str, float]], tolerance: float
) -> list[str]:
    """Every score that fell more than ``tolerance`` below its baseline (or a provider that went
    missing). ``invented_per_100`` may rise by ``100 * tolerance`` at most."""
    now = {r.name: r.as_dict() for r in results}
    problems = []
    for name, base in baseline.items():
        cur = now.get(name)
        if cur is None:
            problems.append(f"{name}: not evaluated (missing recorded run?)")
            continue
        for key, value in base.items():
            if key in LOWER_IS_BETTER:
                if cur[key] > value + 100 * tolerance:
                    problems.append(f"{name}: {key} {cur[key]:.2f} > baseline {value:.2f}")
            elif cur[key] < value - tolerance:
                problems.append(f"{name}: {key} {cur[key]:.3f} < baseline {value:.3f}")
    return problems


def baseline_of(results: Sequence[Scores]) -> dict[str, dict[str, float]]:
    return {
        r.name: {k: r.as_dict()[k] for k in (*BASELINE_KEYS, *LOWER_IS_BETTER)} for r in results
    }


def _pct(v: float) -> str:
    return f"{100 * v:.1f} %"


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """The 95 % Wilson interval of a share: how far a score from a small sample can be off."""
    if n == 0:
        return (0.0, 0.0)
    p = hits / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


def _pct_ci(hits: int, n: int) -> str:
    lo, hi = wilson(hits, n)
    return f"{100 * hits / n:.0f} % ({100 * lo:.0f}–{100 * hi:.0f})" if n else "—"


def _ms(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v / 1000:.1f} s" if v >= 1000 else f"{v:.0f} ms"


def report(results: Sequence[Scores]) -> str:
    """A Markdown table, one provider a row."""
    head = (
        "| Analysis | Answered | Topic accuracy | Topic macro-F1 | Tone accuracy | "
        "Entity precision | Entity recall | Invented names / 100 articles | Valid JSON | "
        "Latency / article (median, p90) |\n|---|---|---|---|---|---|---|---|---|---|"
    )
    rows = [
        f"| {r.name} | {r.answered}/{r.articles} | {_pct_ci(r.topic_hits, r.answered)} | "
        f"{r.topic_macro_f1:.3f} | "
        f"{_pct_ci(r.sentiment_hits, r.answered)} | {_pct(r.entity_precision)} | "
        f"{_pct(r.entity_recall)} | "
        f"{r.invented_per_100:.1f} | {r.valid}/{r.answered}"
        f"{f' ({r.repaired} repaired)' if r.repaired else ''} | "
        f"{_ms(r.latency_median_ms)}, {_ms(r.latency_p90_ms)} |"
        for r in results
    ]
    n = results[0].articles if results else 0
    note = (
        f"\n{n} hand-labelled articles; in brackets the 95 % interval (Wilson) of an accuracy. "
        "The scores are over the articles each analysis answered (an "
        "answer that is not valid JSON counts as wrong). Entities match in any case form "
        "(Kosova = Kosovës) and need the right type; gold names the input does not contain are "
        "left out of recall."
    )
    return "\n".join([head, *rows]) + "\n" + note + "\n"
