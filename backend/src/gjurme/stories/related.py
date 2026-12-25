"""Which other stories continue the one being read (ADR-042).

Sharing two names is not a relation: Kosovo and Prishtina are in every second story. ``related``
compares what the stories *say*, in the words of their headlines and the feeds' opening lines:

* **Rarer words weigh more**, measured against ordinary days (``ordinary_words.json``), and the
  stock words of news ("arrestohet", "takim", "humb jetën") weigh half (``stock_words.txt``): two
  accidents share them and are two accidents.
* **One word is never enough.** What the stories share *beyond their strongest word* must count
  too, and the names of people count as one word together: a first name and a surname are one
  person, and a surname alone may be two.
* **A headline word** must be in both stories' headlines that is neither a stock word nor a
  person's name.

The weak spot is one telling word with stock words around it: two arrests in one small town can
still pass. Among the judged suggestions 36 of such 49 were right, so they are not ruled out.

What does not pass is not shown: a story without related stories has none, instead of six guesses.
Pure functions, no database access; measured in ``tests/unit/test_related.py`` on real stories
with hand-labelled suggestions (``tests/fixtures/related``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from functools import lru_cache
from importlib import resources
from typing import NamedTuple

from gjurme.stories.similarity import tokens
from gjurme.stories.spread import Ordinary, Report, ordinary, report_words

SHOWN = 6
SHARED_WORDS = 2
SIMILAR = 0.28
BEYOND_STRONGEST = 0.07
STOCK_WEIGHT = 0.5
EVERYDAY = 1.0  # taken off every word's weight; a word in a third of all articles weighs nothing


@lru_cache(maxsize=1)
def stock_words() -> frozenset[str]:
    """Stems of the words news is written with, whatever it is about (``stock_words.txt``)."""
    lines = resources.files("gjurme.stories").joinpath("stock_words.txt").read_text("utf-8")
    return frozenset(tokens(" ".join(x for x in lines.splitlines() if not x.startswith("#"))))


class Story(NamedTuple):
    """A story as its reports tell it."""

    reports: Sequence[Report]
    people: frozenset[str] = frozenset()  # stems of the names of the people in it (``name_stems``)


class Profile(NamedTuple):
    words: dict[str, float]  # what the story is about: length 1, rarer words weigh more
    headline: frozenset[str]  # the words of its headlines
    people: frozenset[str]


def profile(story: Story, usual: Ordinary | None = None) -> Profile:
    usual = usual or ordinary()
    words: dict[str, float] = {}
    headline: set[str] = set()
    for report in story.reports:
        headline.update(tokens(report[0]))
        for w, x in report_words(report).items():
            words[w] = words.get(w, 0.0) + x
    for w in words:
        words[w] *= max(0.0, -math.log(usual.share(w)) - EVERYDAY)
        if w in stock_words():
            words[w] *= STOCK_WEIGHT
    norm = math.sqrt(sum(x * x for x in words.values())) or 1.0
    words = {w: x / norm for w, x in words.items() if x > 0}
    return Profile(words, frozenset(headline & words.keys()), story.people)


def telling_words(story: Profile) -> dict[str, float]:
    """The headline words that can link another story to this one, and what they weigh here."""
    return {w: story.words[w] for w in story.headline - stock_words() - story.people}


def similarity(a: Profile, b: Profile) -> float | None:
    """How much two stories are about the same thing, or None when they are not related."""
    shared = {w: x * b.words[w] for w, x in a.words.items() if w in b.words}
    people = a.people | b.people
    if len(shared) < SHARED_WORDS or not (a.headline & b.headline) - stock_words() - people:
        return None
    total = sum(shared.values())
    names = [x for w, x in shared.items() if w in people]
    beyond = total - (sum(names) if names else max(shared.values()))
    return total if total > SIMILAR and beyond > BEYOND_STRONGEST else None


def related(
    story: Story, others: Sequence[Story], usual: Ordinary | None = None, limit: int = SHOWN
) -> list[int]:
    """Positions in ``others`` of the stories related to ``story``, the closest first."""
    me = profile(story, usual)
    found = [
        (score, i)
        for i, other in enumerate(others)
        if (score := similarity(me, profile(other, usual))) is not None
    ]
    return [i for _, i in sorted(found, key=lambda f: (-f[0], f[1]))[:limit]]
