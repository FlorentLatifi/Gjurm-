"""Pure text-similarity functions for story clustering (no database access).

Two articles belong to the same *story* when they report the same event. ADR-008 measured that
headline trigram similarity cannot tell this apart on Albanian news (paraphrases of one event
score lower than different events that share a place name), so clustering uses:

* **TF-IDF vectors** over headline + feed excerpt + extracted entities. Words are folded
  (ë → e), stopwords and outlet labels removed, and stemmed by truncating to six letters and
  dropping one Albanian case ending, which merges inflections (Prishtinë/Prishtinës/Prishtinën,
  Kuvendi/Kuvendit, Kurti/Kurtin/Kurtit). Rare words
  (names, places) weigh more than words every headline uses.
* **The names in a headline**, by type, as the analysis found them: people, specific places and
  organisations. "Aksident në Prizren" and "Aksident në Pejë" share almost every word but are
  different events; they score *higher* than most real paraphrases, so names are compared apart
  from the words.

``pairs.py`` turns these into one score per pair of articles. See docs/DECISIONS.md (ADR-020 for
the vectors, ADR-047 for the score).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from gjurme.ingestion.normalize import normalize_key
from gjurme.ingestion.processor import NOISE_TOKENS

STEM_LENGTH = 6
TITLE_WEIGHT = 2.0
EXCERPT_WEIGHT = 1.0
ENTITY_WEIGHT = 1.0
# Only the start of the excerpt describes the event; later sentences drift into background.
EXCERPT_MAX_WORDS = 40


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Folded (no diacritics), at least three letters: shorter tokens are dropped anyway.
STOPWORDS = _words("""
    dhe per nga nje qe por kane kishte eshte jane ishte ishin tha thote pas para mbi nen deri
    edhe apo ose kete kesaj ketij kjo keto keta ata ato ajo saj tij tyre sot dje neser nese
    vetem shume tek tani pra cfare kur kush cila cili cilet mund duhet ndaj gjate prej rreth
    sipas lidhje mes midis pershkak drejt kunder perpara prapa brenda jashte sic ashtu keshtu
    atje ketu kemi jemi jeni jam nuk mos ndonje asnje gjithe cdo disa pak tjeter tjere tjera
    vete veten ate atij asaj atyre ketyre bere behet bene beri jep dha vit viti vitit vitin
    dite diten ore oren here heren lajm lajmi lajme sapo kryesore ende akoma ndersa megjithate
    prandaj sepse kurse prane
    the and for with from that this was were are has have had its into about than more
    after over says said will not but new out
""")

# Places too broad to identify an event (countries, regions, blocs), folded; compared as stems.
_BROAD_PLACE_WORDS = _words("""
    kosova kosove kosoves koseves kosoven kosovo shqiperi shqiperia shqiperise shqiperine
    shqiptar shqiptare albania serbi serbia serbise serbine serbie maqedoni maqedonia maqedonise
    macedonia evrope evropa evropes europe europa ballkan ballkani ballkanit balkan balkans
    rajon rajoni rajonit amerike amerika amerikes veri veriu veriut verior veriore
""")


# Albanian case and definiteness endings, folded (ë → e), longest first. Truncation alone misses
# short words: "Kurtin" / "Kurtit" / "Kurti" keep their endings within six letters.
SUFFIXES = ("it", "in", "is", "es", "en", "ut", "un", "us", "i", "u", "a", "e", "n", "s", "t")
MIN_ROOT = 3


def stem(token: str) -> str:
    """Truncate to six letters, then drop one ending: Kurti/Kurtin/Kurtit → kurt,
    Prizren/Prizrenit → prizr, Rama/Ramës → ram. Truncating first keeps long words apart
    (presidenti → presid, presioni → presio)."""
    if not token.isalpha():
        return token
    token = token[:STEM_LENGTH]
    for suffix in SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= MIN_ROOT:
            return token[: -len(suffix)]
    return token


def content_words(text: str | None, *, max_words: int | None = None) -> list[str]:
    """Folded words of ``text`` that carry content, before stemming: no stopwords, outlet labels,
    words under three letters or one-digit numbers. ``max_words`` cuts ``text`` first."""
    if not text:
        return []
    words = normalize_key(text).split()
    if max_words is not None:
        words = words[:max_words]
    return [
        w
        for w in words
        if (len(w) >= 2 if w.isdigit() else len(w) >= 3)
        and w not in STOPWORDS
        and w not in NOISE_TOKENS
    ]


def tokens(text: str | None, *, max_words: int | None = None) -> list[str]:
    """Folded, stopword-free, stemmed content tokens of ``text``."""
    return [stem(w) for w in content_words(text, max_words=max_words)]


BROAD_PLACES = frozenset(stem(w) for w in _BROAD_PLACE_WORDS)


def name_stems(names: Iterable[str]) -> frozenset[str]:
    """Stems of the words of entity names, for overlap tests ("Osmani" ~ "Vjosa Osmani")."""
    out: set[str] = set()
    for name in names:
        for w in normalize_key(name).split():
            if len(w) >= 4 and w not in STOPWORDS:
                out.add(stem(w))
    return frozenset(out)


@dataclass(frozen=True, slots=True)
class Names:
    """Stems of the people, specific places and organisations a headline names. ``words`` are all
    the headline's terms: a name the analysis found in one headline counts for another headline
    that contains it too."""

    people: frozenset[str] = frozenset()
    places: frozenset[str] = frozenset()
    orgs: frozenset[str] = frozenset()
    words: frozenset[str] = frozenset()

    def seen_in(self, other: Names) -> Names:
        """These names plus those of ``other`` that this headline also contains.

        Keyword rules (and models) miss names: one analysis of "Nga Maroviq te Radoiçiq" finds
        only Maroviq, another of "Nga Maroviq te Milan Radoiçiq" only Radoiçiq, and the two
        headlines would seem to name different people although both name both men.
        """
        return Names(
            self.people | (other.people & self.words),
            self.places | (other.places & self.words),
            self.orgs | (other.orgs & self.words),
            self.words,
        )


@dataclass(slots=True)
class Doc:
    """One article as the clustering stage sees it."""

    id: int
    title: str
    excerpt: str | None = None
    people: Iterable[str] = ()
    places: Iterable[str] = ()
    other_entities: Iterable[str] = ()
    terms: dict[str, float] = field(init=False)
    # Names in the headline, to compare. Excerpts name secondary people and places, and
    # keyword-rule entities pick up boilerplate ("Gazeta Online Reporteri" in every excerpt of
    # one outlet, "Shtetet e Bashkuara" as a person); on live feeds those split real stories.
    names: Names = field(init=False)
    # Every specific-place stem (headline + excerpt), for the batch's place lexicon.
    places_all: frozenset[str] = field(init=False)
    headline: frozenset[str] = field(init=False)  # the headline's terms
    has_entities: bool = field(init=False)  # False before (or without) an analysis

    def __post_init__(self) -> None:
        terms: dict[str, float] = {}
        headline = set(tokens(self.title))
        for t in headline:
            terms[t] = terms.get(t, 0.0) + TITLE_WEIGHT
        for t in set(tokens(self.excerpt, max_words=EXCERPT_MAX_WORDS)):
            terms[t] = terms.get(t, 0.0) + EXCERPT_WEIGHT
        entity_names = [*self.people, *self.places, *self.other_entities]
        self.has_entities = bool(entity_names)
        for key in {"@" + normalize_key(n) for n in entity_names if normalize_key(n)}:
            terms[key] = terms.get(key, 0.0) + ENTITY_WEIGHT
        self.terms = terms
        self.headline = frozenset(headline)
        self.places_all = name_stems(self.places) - BROAD_PLACES
        self.names = Names(
            name_stems(self.people) & headline,
            (name_stems(self.places) - BROAD_PLACES) & headline,
            (name_stems(self.other_entities) - BROAD_PLACES) & headline,
            self.headline,
        )


def place_lexicon(docs: Iterable[Doc]) -> frozenset[str]:
    """Stems typed as a specific place in any of ``docs``."""
    return frozenset().union(*(d.places_all for d in docs))


def apply_place_lexicon(names: Names, lexicon: frozenset[str]) -> Names:
    """Move stems known as places out of people and organisations.

    Keyword-rule entities swallow places into longer names ("Spitali i Tiranës" as an
    organisation, "Nxënësit e Mitrovicës" as a person). A word the analysis typed as a place
    elsewhere in the same days is treated as a place here too.
    """
    moved = (names.people | names.orgs) & lexicon
    if not moved:
        return names
    return Names(names.people - moved, names.places | moved, names.orgs - moved, names.words)


def headline_places(doc: Doc, known_places: frozenset[str]) -> Names:
    """The names of an article without an analysis: the headline words known as places.

    Without it the place rule has nothing to compare, and "Zjarr në Prizren" joins "Zjarr në
    Gjakovë".
    """
    return Names(places=doc.headline & known_places, words=doc.headline)


def resolve_names(docs: Sequence[Doc], more_places: frozenset[str] = frozenset()) -> None:
    """Set the names to compare of a batch of ``docs`` in place: the batch's place lexicon applied
    to every analysed doc; for docs without an analysis, the headline words known as places
    (the lexicon plus ``more_places``)."""
    lexicon = place_lexicon(docs)
    for d in docs:
        d.names = apply_place_lexicon(d.names, lexicon)
    known = lexicon | more_places
    for d in docs:
        if not d.has_entities:
            d.names = headline_places(d, known)


def idf_table(docs: Iterable[Doc], *, power: float = 1.0) -> dict[str, float]:
    """Smoothed inverse document frequency, ln((N + 1) / (df + 1)) + 1, raised to ``power``.

    A power below 1 narrows the gap between rare and common terms (STORY_IDF_POWER)."""
    df: Counter[str] = Counter()
    n = 0
    for d in docs:
        n += 1
        df.update(d.terms.keys())
    return {term: (math.log((n + 1) / (count + 1)) + 1.0) ** power for term, count in df.items()}


def vector(doc: Doc, idf: Mapping[str, float]) -> dict[str, float]:
    """L2-normalized TF-IDF vector. Unknown terms get the IDF of a term seen once."""
    default = max(idf.values(), default=1.0)
    v = {t: w * idf.get(t, default) for t, w in doc.terms.items()}
    norm = math.sqrt(sum(x * x for x in v.values()))
    return {t: x / norm for t, x in v.items()} if norm else {}


def cosine(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(t, 0.0) for t, x in a.items())


def weak_overlap(a: frozenset[str], b: frozenset[str]) -> bool:
    """Both non-empty and at most half of the smaller set is shared (overlap coefficient)."""
    return bool(a and b) and len(a & b) <= 0.5 * min(len(a), len(b))


def disjoint(a: frozenset[str], b: frozenset[str]) -> bool:
    return bool(a and b) and not (a & b)
