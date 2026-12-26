"""The pair score of story clustering (ADR-047): what counts for and against one event."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from gjurme.stories.clustering import STAY, ClusterParams, _Row, group
from gjurme.stories.pairs import (
    DIFFERENT_EVENT,
    WEIGHTS,
    PairScorer,
    Signals,
    capitalised,
    different_places,
    headline_ages,
    probability,
)
from gjurme.stories.similarity import Doc, Names, resolve_names

SAMPLE = Path(__file__).parents[1] / "fixtures" / "stories" / "live-2026-11-17.json"
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
PARAMS = ClusterParams(pair_threshold=0.85, group_threshold=0.5, idf_power=0.5)

BACKGROUND = [
    "Policia arreston dy persona në Ferizaj",
    "Rriten çmimet e energjisë elektrike",
    "Qeveria miraton projektligjin për arsimin",
    "Ndeshja përfundon pa gola në Mitrovicë",
    "Ministri takon ambasadorin gjerman",
    "Shkollat nisin vitin e ri mësimor",
    "Aksident trafiku në rrugën për Pejë",
    "Festivali i filmit hap dyert në Prizren",
]
# Two outlets' headlines on one event, with the organisation or town the analysis found.
SAME_EVENT = [
    (
        ("KQZ certifikon rezultatet përfundimtare të zgjedhjeve lokale", "KQZ", None),
        ("Certifikohen rezultatet e zgjedhjeve, KQZ jep dritën e gjelbër", "KQZ", None),
    ),
    (
        ("Tërmet 4.2 ballë në Durrës, banorët dalin në rrugë", None, "Durrës"),
        ("Lëkundje tërmeti 4.2 ballë në Durrës, nuk ka të lënduar", None, "Durrës"),
    ),
    (
        ("Kuvendi miraton buxhetin për vitin 2027", "Kuvendi", None),
        ("Miratohet buxheti i 2027-s, Kuvendi voton me 61 vota", "Kuvendi", None),
    ),
]
# Nearly the same words, but two events.
LOOKALIKES = [
    (
        ("Zjarr në një ndërtesë banimi në Prizren", None, "Prizren"),
        ("Zjarr në një ndërtesë banimi në Gjakovë", None, "Gjakovë"),
    ),
    (
        ("Gjykata në Prizren dënon ish-zyrtarin me 3 vjet burg", None, "Prizren"),
        ("Gjykata në Pejë dënon ish-zyrtarin me 5 vjet burg", None, "Pejë"),
    ),
    (
        ("Shqiptari 32-vjeçar arrestohet në Itali për drogë", None, "Itali"),
        ("Arrestohet 22-vjeçari shqiptar në Itali për drogë", None, "Itali"),
    ),
]


def _doc(i: int, title: str, org: str | None = None, place: str | None = None) -> Doc:
    return Doc(i, title, None, (), [place] if place else [], [org] if org else [])


def _scorer(*docs: Doc, hours: float = 0.0) -> PairScorer:
    """``docs`` in front of the background news, ``hours`` between one and the next."""
    everything = [*docs, *(Doc(100 + i, t) for i, t in enumerate(BACKGROUND))]
    resolve_names(everything)
    at = [T0 + timedelta(hours=hours * min(i, len(docs))) for i in range(len(everything))]
    return PairScorer(everything, at, idf_power=0.5)


@pytest.mark.parametrize(("a", "b"), SAME_EVENT)
def test_paraphrases_of_one_event_pass_the_threshold(
    a: tuple[str, str | None, str | None], b: tuple[str, str | None, str | None]
) -> None:
    assert _scorer(_doc(1, *a), _doc(2, *b)).score(0, 1) >= PARAMS.pair_threshold


@pytest.mark.parametrize(("a", "b"), LOOKALIKES)
def test_different_towns_and_ages_are_different_events(
    a: tuple[str, str | None, str | None], b: tuple[str, str | None, str | None]
) -> None:
    scorer = _scorer(_doc(1, *a), _doc(2, *b))
    # their words alone would pass: only the town or the age tells them apart
    assert probability(scorer.signals(0, 1), WEIGHTS) > PARAMS.pair_threshold
    assert scorer.score(0, 1) == DIFFERENT_EVENT


@pytest.mark.parametrize(
    ("a", "b", "different"),
    [
        ({"durres"}, {"durres", "tirane"}, False),
        ({"prizr"}, set(), False),  # one side names none
        ({"prizr", "prish"}, {"pej", "prish"}, True),  # accidents on two roads: half is shared
        ({"prizr"}, {"gjakov"}, True),
    ],
)
def test_places_must_mostly_agree(a: set[str], b: set[str], different: bool) -> None:
    left, right = Names(places=frozenset(a)), Names(places=frozenset(b))
    assert different_places(left, right) is different
    assert different_places(right, left) is different


def test_a_place_counts_for_every_headline_that_contains_it() -> None:
    """One analysis found Prizren, the other Gjakova; both headlines name both towns."""
    a = Doc(1, "Zjarre në Prizren dhe në Gjakovë", places=["Prizren"])
    b = Doc(2, "Dy zjarre, në Gjakovë dhe Prizren", places=["Gjakovë"])
    assert a.names.places.isdisjoint(b.names.places)
    assert not different_places(a.names, b.names)


def test_ages_in_a_headline() -> None:
    assert headline_ages("Shqiptari 32-vjeçar arrestohet") == {"32"}
    assert headline_ages("Vdes 16 vjeçarja, plagoset 40-vjeçari") == {"16", "40"}
    assert headline_ages("Dënohet me 25 vjet burg") == frozenset()  # a sentence, not an age


def test_capitals_name_people_the_analysis_missed() -> None:
    names = capitalised(
        [
            "Çitaku flet për Specialen",
            "Sipas Çitakut, procesi vazhdon",
            "Reagon ministri, flet edhe Haradinaj",
            "ARRESTOHET NJË PERSON NË PEJË",
            "Nis viti i ri, ministri uron",
        ]
    )
    # a first word is a name only when other headlines capitalise it in mid-sentence
    assert "citak" in names[0] and "citak" in names[1]
    assert names[2] == {"harad"}  # "Reagon" starts the sentence
    assert "arrest" not in names[3]
    assert names[4] == frozenset()


def test_each_signal_counts_in_the_direction_it_should() -> None:
    base = Signals(words=0.4, letters=0.4, contained=0.4, days=0.2, names=0, capitals=0)
    start = probability(base, WEIGHTS)
    for more in ("words", "letters", "contained"):
        assert probability(base._replace(**{more: 0.6}), WEIGHTS) > start
    for more in ("days", "names", "capitals"):
        assert probability(base._replace(**{more: 1.0}), WEIGHTS) < start


def test_a_week_old_or_unrelated_report_is_no_candidate() -> None:
    a, b = SAME_EVENT[2]
    assert (0, 1) in _scorer(_doc(1, *a), _doc(2, *b)).candidates(range(2))
    assert _scorer(_doc(1, *a), _doc(2, *b), hours=49).candidates(range(2)) == []
    unrelated = _scorer(_doc(1, *a), _doc(2, "Moti me diell gjatë fundjavës"))
    assert unrelated.candidates(range(2)) == []


# ------------------------------------------------------------------------------------------------
# Grouping (clustering.group), without a database
# ------------------------------------------------------------------------------------------------
def _rows(*articles: tuple[str, int, int | None]) -> list[_Row]:
    """(headline, hours after T0, stored story)."""
    rows = [
        _Row(i, T0 + timedelta(hours=h), story, None, Doc(i, title))
        for i, (title, h, story) in enumerate(articles, 1)
    ]
    return sorted(rows, key=lambda r: (r.published_at, r.id))


def test_copies_of_a_headline_are_not_more_evidence() -> None:
    assert PARAMS.needed(1) == pytest.approx(0.85)
    assert PARAMS.needed(4) == PARAMS.needed(40) == pytest.approx(0.5)
    assert PARAMS.needed(1) > PARAMS.needed(2) > PARAMS.needed(3) > PARAMS.needed(4)
    # Live, 11 December 2026: two events, copied word for word by two and by three outlets.
    theft = "Arrestohen tre shqiptarë në Itali, dyshohen për vjedhje në 25 banesa"
    gas = "Tragjedi në Itali, tre shqiptarë humbin jetën nga monoksidi i karbonit"
    rows = _rows(
        *[(theft, 0, None)] * 2, *[(gas, 1, None)] * 3, *((t, 2, None) for t in BACKGROUND)
    )
    g = group(rows, {r.id for r in rows}, PARAMS)
    assert g.story_of[1] == g.story_of[2] != g.story_of[3] == g.story_of[4] == g.story_of[5]


def test_a_story_keeps_its_id_with_most_of_its_articles() -> None:
    budget = "Kuvendi miraton buxhetin për vitin 2027"
    fire = "Zjarr i madh në magazinën e drurit, ndërhyjnë zjarrfikësit"
    # story 7 mixes two events; story 9 holds the rest of the first one
    rows = _rows(
        (budget, 0, 7), (budget + " me 61 vota", 1, 7), (fire, 1, 7), (budget + " sot", 2, 9),
        *((t, 3, None) for t in BACKGROUND),
    )  # fmt: skip
    g = group(rows, {r.id for r in rows if r.story_id is None}, PARAMS)
    assert g.story_of[1] == g.story_of[2] == g.story_of[4] == 7
    assert g.story_of[3] < 0  # the fire starts a story of its own
    assert g.merged_into == {9: 7}  # 9 has no article left and points at 7
    assert g.shrunk == {7}  # 7 lost a report: its summary is out of date


def test_a_story_that_reaches_beyond_the_loaded_days_stays_whole() -> None:
    budget = "Kuvendi miraton buxhetin për vitin 2027"
    fire = "Zjarr i madh në magazinën e drurit, ndërhyjnë zjarrfikësit"
    rows = _rows((budget, 0, 7), (fire, 1, 7), (budget, 2, None))
    earlier = {7: (T0 - timedelta(hours=10), T0 + timedelta(hours=1))}
    g = group(rows, {3}, PARAMS, spans=earlier)
    assert g.story_of[1] == g.story_of[2] == 7 and not g.shrunk
    # and nothing joins it more than 48 h after its first article
    late = group(rows, {3}, PARAMS, spans={7: (T0 - timedelta(hours=47), T0)})
    assert late.story_of[3] < 0


def _with_threshold(rows: list[_Row], pair_threshold: float) -> dict[int, int]:
    params = replace(PARAMS, pair_threshold=pair_threshold)
    return group(rows, {r.id for r in rows}, params).story_of


def test_a_borderline_article_stays_where_it_is() -> None:
    """Word weights shift a little with every run: a pair just under the threshold keeps the
    story it has, but starts none."""
    a, b = "Kuvendi miraton buxhetin për vitin 2027", "Ministri mbron buxhetin para deputetëve"
    background = [(t, 2, None) for t in BACKGROUND]
    new, together = (
        _rows((a, 0, None), (b, 1, None), *background),
        _rows((a, 0, 7), (b, 1, 7), *background),
    )
    score = PairScorer(
        [r.doc for r in new], [r.published_at for r in new], idf_power=PARAMS.idf_power
    ).score(0, 1)
    just_missed, clearly_missed = score + STAY / 2, score + STAY * 2
    assert score > 0 and clearly_missed < 1
    split = _with_threshold(new, just_missed)
    assert split[1] != split[2]
    kept = _with_threshold(together, just_missed)
    assert kept[1] == kept[2] == 7
    parted = _with_threshold(together, clearly_missed)
    assert parted[1] != parted[2]


def test_the_grouping_does_not_depend_on_how_python_orders_words() -> None:
    """Sets of words come out in another order in every process; the stories must not."""
    script = (
        "import pathlib, sys\n"
        "from gjurme.stories.clustering import ClusterParams\n"
        "from gjurme.stories.evaluation import load_samples, predict\n"
        "s = load_samples([pathlib.Path(sys.argv[1])])[0]\n"
        "print(sorted(predict(s, ClusterParams(0.85, 0.5, 0.5)).items()))\n"
    )
    runs = {
        subprocess.run(
            [sys.executable, "-c", script, str(SAMPLE)],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2", "3")
    }
    assert len(runs) == 1
