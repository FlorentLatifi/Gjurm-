"""A Markdown report for checking story clustering on real headlines (``gjurme stories-review``).

Three lists, headlines only (never excerpts, ADR-003):

* **multi-outlet stories** — every member headline, to spot two events merged into one;
* **weakest members** — the members that match the rest of their story least (false merges show
  up here first);
* **near misses** — the pairs of articles from different outlets that are most likely one event
  but ended up in *different* stories, with their score by wording and whether different towns or
  ages kept them apart (missed paraphrases show up here).

Scores are those of ``pairs.py``, 0 to 1. The report shows them on live data; whether a change to
``STORY_PAIR_THRESHOLD`` or ``STORY_GROUP_THRESHOLD`` is an improvement is measured on labelled
news (``gjurme stories-eval``, docs/TESTING.md).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from gjurme.config import Settings
from gjurme.stories.clustering import _load
from gjurme.stories.pairs import DIFFERENT_EVENT, PairScorer
from gjurme.stories.similarity import Names

MAX_ARTICLES = 2000


def _cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _names(n: Names) -> str:
    parts = [
        f"{label}: {', '.join(sorted(keys))}"
        for label, keys in (
            ("people", n.people),
            ("places", n.places),
            ("orgs", n.orgs),
        )
        if keys
    ]
    return "; ".join(parts) or "—"


def review_report(session: Session, settings: Settings, *, hours: int = 48, top: int = 25) -> str:
    end = datetime.now(UTC)
    rows = _load(session, end - timedelta(hours=hours), end)[-MAX_ARTICLES:]
    slugs: dict[int, str] = {
        r.id: r.slug
        for r in session.execute(
            text(
                "SELECT a.id, s.slug FROM core.articles a "
                "JOIN core.sources s ON s.id = a.source_id WHERE a.id = ANY(:ids)"
            ),
            {"ids": [r.id for r in rows]},
        )
    }
    scorer = PairScorer(
        [r.doc for r in rows], [r.published_at for r in rows], idf_power=settings.story_idf_power
    )
    pairs = scorer.candidates(range(len(rows)))
    scores = {(rows[i].id, rows[j].id): scorer.score(i, j) for i, j in pairs}
    by_story: dict[int, list[int]] = defaultdict(list)
    for r in rows:
        if r.story_id is not None:
            by_story[r.story_id].append(r.id)
    row = {r.id: r for r in rows}

    out = [
        f"## Story clustering review — last {hours} h",
        "",
        f"{len(rows)} articles, {len(by_story)} stories. Two reports need a score of "
        f"{settings.story_pair_threshold:g} to share a story, larger groups an average of "
        f"{settings.story_group_threshold:g}.",
        "",
        "### Multi-outlet stories",
        "",
    ]
    multi = {sid: ids for sid, ids in by_story.items() if len({slugs[i] for i in ids}) >= 2}
    for sid, ids in sorted(multi.items(), key=lambda kv: -len(kv[1])):
        out.append(f"**Story {sid}** — {len({slugs[i] for i in ids})} outlets")
        out.extend(f"- `{slugs[i]}` {_cell(row[i].doc.title)}" for i in ids)
        out.append("")
    if not multi:
        out.extend(["None.", ""])

    def between(a: int, b: int) -> float:
        return scores.get((a, b), scores.get((b, a), 0.0))

    weakest = []
    for ids in by_story.values():
        for i in ids if len(ids) > 1 else ():
            weakest.append((sum(between(i, j) for j in ids if j != i) / (len(ids) - 1), i))
    weakest.sort()
    out += ["### Weakest members (lowest average score inside their story)", ""]
    out += ["| average | outlet | headline | story |", "|---:|---|---|---:|"]
    out += [
        f"| {score:.2f} | {slugs[i]} | {_cell(row[i].doc.title)} | {row[i].story_id} |"
        for score, i in weakest[:top]
    ]
    out.append("")

    misses = [
        (scorer.by_wording(i, j), rows[i], rows[j])
        for i, j in pairs
        if rows[i].story_id != rows[j].story_id and slugs[rows[i].id] != slugs[rows[j].id]
    ]
    misses.sort(key=lambda p: -p[0])
    out += ["### Near misses (different stories, different outlets)", ""]
    out += [
        "The score is by wording alone. *Town or age*: the headlines name different ones, which",
        "keeps the reports apart whatever the score. Names are the analysis' entity stems that",
        "appear in the headline.",
        "",
        "| score | kept apart by | headline A (names) | headline B (names) |",
        "|---:|:-:|---|---|",
    ]
    out += [
        f"| {score:.2f} "
        f"| {'town or age' if scores[a.id, b.id] == DIFFERENT_EVENT else 'score'} "
        f"| `{slugs[a.id]}` {_cell(a.doc.title)} <br>*{_cell(_names(a.doc.names))}* "
        f"| `{slugs[b.id]}` {_cell(b.doc.title)} <br>*{_cell(_names(b.doc.names))}* |"
        for score, a, b in misses[:top]
    ]
    out.append("")
    return "\n".join(out)
