"""One event must not fill the front page (ADR-041).

A big event becomes many stories, each covered by several outlets: on 16 December 2026 ten of the
front page's top 20 came from one session of Kosovo's Assembly. They are not one story (different
people said different things), so clustering rightly keeps them apart, and ranking by coverage put
them all on top. ``spread`` keeps the ranking and makes a story *wait its turn*:

* **It acts only on a flood.** A *flood word* is in at least ``FLOOD_STORIES`` of the top
  ``FRONT`` stories, ``FLOOD_RATIO`` times as often as on ordinary days (``ordinary_words.json``).
  On most days there is none about an event, and the page stays exactly as ranked.
* **Two stories are alike** when they share a flood word, at least ``SHARED_WORDS`` words in all,
  and enough of what sets them apart from ordinary news (``ALIKE``). One shared word is never
  enough: "QKUK" links a minister's illness to a power cut at the hospital.
* **A story waits while** ``ALIKE_ABOVE`` stories like it are among the ``FRONT`` - 1 before it. The
  best-ranked of an event stay where they are, the others follow on the next pages.

Nothing is claimed to readers ("same event"), so a wrong match costs a story some places, never
a false label. Pure functions, no database access; measured in ``tests/unit/test_spread.py`` on
the real, hand-labelled front pages of ``tests/fixtures/front``.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from importlib import resources
from statistics import median_low
from typing import NamedTuple

from gjurme.stories.similarity import (
    BROAD_PLACES,
    EXCERPT_MAX_WORDS,
    EXCERPT_WEIGHT,
    TITLE_WEIGHT,
    cosine,
    tokens,
)

FRONT = 20  # the stretch of the list in which an event may show only a few stories
POOL = 60  # stories looked at; the list after them stays as ranked
FLOOD_STORIES = 4
FLOOD_RATIO = 3.0
SHARED_WORDS = 3
ALIKE = 0.035
ALIKE_ABOVE = 2

# Never a sign of an event: how feeds sign their items ("Artikulli … u shfaq më parë në Radio
# Dukagjini"), and the money and filler words of every kind of news. Numbers are left out too.
_IGNORED = BROAD_PLACES | frozenset(
    tokens(
        "artikulli dukagjini radio gazeta online reporteri lexo shfaq pare thene duke "
        "euro eurosh milion miliard mije mijera dollar cent qind perqind"
    )
)

# One report of a story: its headline and the feed's opening lines.
Report = tuple[str, str | None]


class Ordinary(NamedTuple):
    """How many articles use a word on an ordinary day, as a share of all articles."""

    words: Mapping[str, float]
    rare: float  # the share taken for a word that is not in ``words``

    def share(self, word: str) -> float:
        return self.words.get(word, self.rare)


@lru_cache(maxsize=1)
def ordinary() -> Ordinary:
    raw = json.loads(
        resources.files("gjurme.stories").joinpath("ordinary_words.json").read_text("utf-8")
    )
    return Ordinary(raw["words"], raw["rare"])


def report_words(report: Report) -> dict[str, float]:
    """The words of one report that can tell what it is about, weighted as clustering does."""
    title, opening = report
    out = dict.fromkeys(tokens(title), TITLE_WEIGHT)
    for w in set(tokens(opening, max_words=EXCERPT_MAX_WORDS)):
        out[w] = out.get(w, 0.0) + EXCERPT_WEIGHT
    return {w: x for w, x in out.items() if w not in _IGNORED and not w.isdigit()}


def ordinary_shares(periods: Iterable[Sequence[Report]]) -> Ordinary:
    """The table of ``ordinary_words.json`` from samples of several periods.

    A word's share is the *median* of the periods' (the lower one of two), so a word that filled
    the news in one of them ("rrymë" in December's power crisis) does not count as ordinary, and
    adding periods does not make every word look rarer. Words that the smallest sample is too
    small to see are left out.
    """
    shares: list[dict[str, float]] = []
    rare = 0.0
    for reports in periods:
        n = len(reports)
        df = Counter(w for r in reports for w in report_words(r))
        shares.append({w: k / n for w, k in df.items()})
        rare = max(rare, 0.5 / n)
    usual = {w: median_low([s.get(w, 0.0) for s in shares]) for w in set().union(*shares)}
    return Ordinary({w: round(x, 4) for w, x in sorted(usual.items()) if x >= 2 * rare}, rare)


def _profile(reports: Sequence[Report], usual: Ordinary) -> tuple[dict[str, float], frozenset[str]]:
    """A story's vector (rarer words weigh more; length 1), and the words that more than a third
    of its reports use."""
    vec: dict[str, float] = {}
    used: Counter[str] = Counter()
    for report in reports:
        words = report_words(report)
        used.update(words.keys())
        for w, x in words.items():
            vec[w] = vec.get(w, 0.0) - x * math.log(usual.share(w))
    norm = math.sqrt(sum(x * x for x in vec.values())) or 1.0
    return (
        {w: x / norm for w, x in vec.items()},
        frozenset(w for w, k in used.items() if 3 * k > len(reports)),
    )


def flood_words(used: Sequence[frozenset[str]], usual: Ordinary) -> frozenset[str]:
    """Words that many of the top stories use, far more often than on an ordinary day."""
    top = used[:FRONT]
    counts = Counter(w for words in top for w in words)
    return frozenset(
        w
        for w, k in counts.items()
        if k >= FLOOD_STORIES and k / len(top) >= FLOOD_RATIO * usual.share(w)
    )


def spread(stories: Sequence[Sequence[Report]], usual: Ordinary | None = None) -> list[int]:
    """The order in which to show ``stories`` (each one's reports, best-ranked story first), as
    their positions in the given order."""
    usual = usual or ordinary()
    profiles = [_profile(reports, usual) for reports in stories]
    flood = flood_words([used for _, used in profiles], usual)
    waiting = list(range(len(stories)))
    if not flood:
        return waiting

    alike: dict[tuple[int, int], bool] = {}

    def are_alike(a: int, b: int) -> bool:
        key = (a, b) if a < b else (b, a)
        if key not in alike:
            (va, ua), (vb, ub) = profiles[a], profiles[b]
            alike[key] = (
                bool(flood & ua & ub)
                and len(va.keys() & vb.keys()) >= SHARED_WORDS
                and cosine(va, vb) > ALIKE
            )
        return alike[key]

    shown: list[int] = []
    while waiting:
        above = shown[-(FRONT - 1) :]
        # When every story left would have to wait, the best-ranked one goes first.
        turn = next(
            (i for i in waiting if sum(are_alike(i, j) for j in above) < ALIKE_ABOVE), waiting[0]
        )
        waiting.remove(turn)
        shown.append(turn)
    return shown
