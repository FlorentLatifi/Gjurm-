"""How likely two articles report the same event (ADR-047), from words alone.

Every pair of articles published within ``STORY_WINDOW`` that shares some wording gets a score
between 0 and 1. It is a logistic regression over a few signals a person can check on two
headlines (:class:`Signals`). Its ``WEIGHTS`` were fitted on hand-labelled live news
(``gjurme stories-eval --fit``, docs/TESTING.md), so nothing here is tuned by eye. Two reports
whose headlines name different towns, or people of different ages, count *against* each other
(-1), whatever their wording: "Zjarr në Prizren" and "Zjarr në Gjakovë" are nearly the same
sentence, and so are the arrests of a "22-vjeçar" and a "32-vjeçar". Such headlines are rare in
any sample, so these two rules are set by hand, not fitted.

The CLUSTER stage (clustering.py) groups articles by the average score of their pairs.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import NamedTuple

from gjurme.ingestion.normalize import normalize_key
from gjurme.ingestion.processor import NOISE_TOKENS
from gjurme.stories.similarity import (
    BROAD_PLACES,
    EXCERPT_MAX_WORDS,
    STOPWORDS,
    Doc,
    Names,
    content_words,
    cosine,
    disjoint,
    idf_table,
    stem,
    tokens,
    vector,
    weak_overlap,
)

STORY_WINDOW = timedelta(hours=48)  # first to last article of one story
MIN_WORD_COSINE = 0.10  # below it a pair is not looked at: no two of 890 same-event pairs lose
DIFFERENT_EVENT = -1.0  # the score of two reports that name different towns or ages


class Signals(NamedTuple):
    """What two articles have in common, and what speaks against one event."""

    words: float  # cosine of their weighted words (headline, opening words, names)
    letters: float  # cosine of their word parts, 3 to 5 letters: "zgjedhjet" ~ "zgjedhore"
    contained: float  # how much of one headline the other report contains (the larger share)
    days: float  # time between them, in days
    names: float  # 1: the analyses found different people or names in the two headlines
    numbers: float  # 1: both headlines give numbers, and none in common
    capitals: float  # 1: both headlines name someone or something, and none in common


class Weights(NamedTuple):
    base: float
    signals: Signals


# `gjurme stories-eval --fit` on the labelled days in tests/fixtures/stories (ADR-047), rounded.
WEIGHTS = Weights(-6.2, Signals(7.8, 8.7, 4.6, -4.2, -0.8, -0.7, -1.2))


def probability(signals: Signals, weights: Weights) -> float:
    z = weights.base + sum(w * x for w, x in zip(weights.signals, signals, strict=True))
    return 1.0 / (1.0 + math.exp(-z))


# ------------------------------------------------------------------------------------------------
# The words of a headline that are names or numbers
# ------------------------------------------------------------------------------------------------
_TITLE_TOKEN = re.compile(r"[^\W_]+|[.!?:“”\"|/–—«»]")  # words, and marks that start a sentence
# "një" (one) is also the article "a", so it is not a number here.
_NUMBER_WORDS = {
    "dy": "2", "tre": "3", "tri": "3", "kater": "4", "pese": "5", "gjashte": "6",
    "shtate": "7", "tete": "8", "nente": "9", "dhjete": "10",
}  # fmt: skip

_AGE = re.compile(r"\b(\d{1,3}) vjec")  # in a normalized title: "32-vjeçari", "16 vjeç"


def _title_words(title: str) -> list[tuple[str, bool]]:
    """The words of ``title`` with whether each one starts a sentence (or a quote)."""
    out: list[tuple[str, bool]] = []
    start = True
    for token in _TITLE_TOKEN.findall(title):
        if token[0].isalnum():
            out.append((token, start))
            start = False
        else:
            start = True
    return out


def _name_key(word: str) -> str | None:
    """The stem of a word that could be a name, or None."""
    key = normalize_key(word)
    if len(key) < 3 or key.isdigit() or key in STOPWORDS or key in NOISE_TOKENS:
        return None
    return stem(key)


def capitalised(titles: Sequence[str]) -> list[frozenset[str]]:
    """Stems of the names in each headline, told by their capital letters.

    Unlike the analysis' entities, this misses no name an analysis overlooked. A sentence starts
    with a capital whatever its first word is, so that word counts only when the other headlines
    write it with a capital in mid-sentence, too.
    """
    split = [_title_words(t) for t in titles]
    upper: Counter[str] = Counter()
    lower: Counter[str] = Counter()
    for words in split:
        if sum(w.isupper() for w, _ in words) > 0.6 * len(words):
            continue  # a headline in capitals says nothing about its words
        for w, starts in words:
            key = None if starts else _name_key(w)
            if key is not None:
                (upper if w[0].isupper() else lower)[key] += 1
    out: list[frozenset[str]] = []
    for words in split:
        names: set[str] = set()
        for w, starts in words:
            key = _name_key(w) if w[0].isupper() else None
            if key is None or upper[key] < lower[key] or (starts and upper[key] == lower[key]):
                continue
            names.add(key)
        out.append(frozenset(names - BROAD_PLACES))
    return out


def headline_ages(title: str) -> frozenset[str]:
    """The ages of people in a headline: "Arrestohet 32-vjeçari"."""
    return frozenset(_AGE.findall(normalize_key(title)))


def headline_numbers(title: str) -> frozenset[str]:
    """The numbers of a headline as digits: "tre të vrarë", "17-vjeçari", "61 vota"."""
    out: set[str] = set()
    for w in normalize_key(title).split():
        digits = re.match(r"\d+", w)
        if digits:
            out.add(digits.group())
        elif w in _NUMBER_WORDS:
            out.add(_NUMBER_WORDS[w])
    return frozenset(out)


# ------------------------------------------------------------------------------------------------
# Pairs
# ------------------------------------------------------------------------------------------------
def _letter_parts(words: Iterable[str]) -> Counter[str]:
    parts: Counter[str] = Counter()
    for word in words:
        w = f"_{word}_"
        for n in (3, 4, 5):
            parts.update(w[i : i + n] for i in range(len(w) - n + 1))
    return parts


def _letter_vectors(docs: Sequence[Doc]) -> list[dict[str, float]]:
    """L2-normalized vectors of word parts: the headline twice, the opening words once."""
    counts: list[Counter[str]] = []
    for d in docs:
        headline = content_words(d.title)
        opening = sorted(set(content_words(d.excerpt, max_words=EXCERPT_MAX_WORDS)))
        counts.append(_letter_parts([*headline, *headline, *opening]))
    df: Counter[str] = Counter()
    for c in counts:
        df.update(c.keys())
    idf = {t: math.log((len(docs) + 1) / (n + 1)) + 1.0 for t, n in df.items()}
    out: list[dict[str, float]] = []
    for c in counts:
        v = {t: (1.0 + math.log(n)) * idf[t] for t, n in c.items()}
        norm = math.sqrt(sum(x * x for x in v.values()))
        out.append({t: x / norm for t, x in v.items()} if norm else {})
    return out


def different_places(a: Names, b: Names) -> bool:
    """The headlines name different specific places ("Prizren" / "Gjakovë")."""
    return weak_overlap(a.seen_in(b).places, b.seen_in(a).places)


def _different_names(a: Names, b: Names) -> bool:
    a, b = a.seen_in(b), b.seen_in(a)
    if disjoint(a.people, b.people):
        return True
    a_all = a.people | a.places | a.orgs
    b_all = b.people | b.places | b.orgs
    return len(a_all) >= 2 and len(b_all) >= 2 and disjoint(a_all, b_all)


class PairScorer:
    """The signals of article pairs. ``docs`` (names resolved) are the news of the same
    few days, in publication order at the times ``at``: word weights come from all of them."""

    def __init__(
        self,
        docs: Sequence[Doc],
        at: Sequence[datetime],
        *,
        idf_power: float,
        weights: Weights = WEIGHTS,
    ) -> None:
        self.docs = docs
        self.weights = weights
        self.at = at
        self.idf = idf_table(docs, power=idf_power)
        self.vectors = [vector(d, self.idf) for d in docs]
        self._letters = _letter_vectors(docs)
        self._report = [
            d.headline | frozenset(tokens(d.excerpt, max_words=EXCERPT_MAX_WORDS)) for d in docs
        ]
        self._capitals = capitalised([d.title for d in docs])
        self._numbers = [headline_numbers(d.title) for d in docs]
        self._ages = [headline_ages(d.title) for d in docs]

    def _share(self, i: int, j: int) -> float:
        """The weight of headline ``i``'s words that report ``j`` contains, as a share."""
        total = sum(self.idf[t] for t in self.docs[i].headline)
        found = sum(self.idf[t] for t in self.docs[i].headline & self._report[j])
        return found / total if total else 0.0

    def signals(self, i: int, j: int) -> Signals:
        a, b = self.docs[i], self.docs[j]
        capitals_a, capitals_b = self._capitals[i], self._capitals[j]
        numbers_a, numbers_b = self._numbers[i], self._numbers[j]
        return Signals(
            words=cosine(self.vectors[i], self.vectors[j]),
            letters=cosine(self._letters[i], self._letters[j]),
            contained=max(self._share(i, j), self._share(j, i)),
            days=abs((self.at[i] - self.at[j]).total_seconds()) / 86400,
            names=float(_different_names(a.names, b.names)),
            numbers=float(disjoint(numbers_a, numbers_b)),
            capitals=float(
                bool(capitals_a and capitals_b)
                and not capitals_a & self._report[j]
                and not capitals_b & self._report[i]
            ),
        )

    def candidates(self, active: Iterable[int]) -> list[tuple[int, int]]:
        """Pairs ``i < j`` of the ``active`` articles worth a score: within ``STORY_WINDOW``
        and with enough words in common, found through an inverted index."""
        postings: dict[str, list[int]] = defaultdict(list)
        out: list[tuple[int, int]] = []
        for j in sorted(active):
            dots: dict[int, float] = defaultdict(float)
            for term, weight in self.vectors[j].items():
                for i in postings[term]:
                    dots[i] += weight * self.vectors[i][term]
                postings[term].append(j)
            oldest = self.at[j] - STORY_WINDOW
            out.extend(
                (i, j) for i, dot in dots.items() if dot >= MIN_WORD_COSINE and self.at[i] >= oldest
            )
        return out

    def different(self, i: int, j: int) -> bool:
        """The headlines name different towns, or people of different ages."""
        return different_places(self.docs[i].names, self.docs[j].names) or disjoint(
            self._ages[i], self._ages[j]
        )

    def by_wording(self, i: int, j: int) -> float:
        """0 to 1, how likely the two report one event, before their towns and ages count."""
        return probability(self.signals(i, j), self.weights)

    def score(self, i: int, j: int) -> float:
        """0 to 1, how likely the two report one event; -1 when they are about different ones."""
        return DIFFERENT_EVENT if self.different(i, j) else self.by_wording(i, j)


def neighbours(scores: Mapping[tuple[int, int], float]) -> dict[int, dict[int, float]]:
    """Pair scores as one map per article."""
    out: dict[int, dict[int, float]] = defaultdict(dict)
    for (i, j), s in scores.items():
        out[i][j] = out[j][i] = s
    return out
