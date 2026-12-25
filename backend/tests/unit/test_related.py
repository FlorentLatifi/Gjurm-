"""Which stories are offered as related (ADR-042), on real stories with judged suggestions.

``tests/fixtures/related`` holds 70 stories of three stretches of December 2026 with every story
that the rule before ADR-042 (two names in common) or this one offered for them, judged by hand
without knowing which of the two had offered it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from gjurme.stories.related import (
    SHOWN,
    Story,
    profile,
    related,
    similarity,
    stock_words,
    telling_words,
)
from gjurme.stories.similarity import BROAD_PLACES, name_stems, tokens
from gjurme.stories.spread import Ordinary

FIXTURES = Path(__file__).parents[1] / "fixtures" / "related"


class Page(NamedTuple):
    offered: list[int]  # by the old rule or this one
    shown: list[int]
    good: set[int]


def pages() -> list[Page]:
    out: list[Page] = []
    for path in sorted(FIXTURES.glob("*.json")):
        data: dict[str, Any] = json.loads(path.read_text("utf-8"))
        stories = {
            s["id"]: Story(
                [(r[0], r[1] if len(r) > 1 else None) for r in s["reports"]],
                name_stems(s.get("people", [])),
            )
            for s in data["stories"]
        }
        for p in data["pages"]:
            others = p["offered"]
            shown = related(stories[p["story"]], [stories[i] for i in others])
            out.append(Page(others, [others[i] for i in shown], set(p["related"])))
    return out


def test_at_least_four_of_five_suggestions_are_related() -> None:
    """83 % in the blind test, where two names in common gave 29 %."""
    judged = pages()
    shown = sum(len(p.shown) for p in judged)
    good = sum(len(p.good & set(p.shown)) for p in judged)
    assert len(judged) == 70
    assert good / shown >= 0.8
    # stories with a related one to go on with: 17 before
    assert sum(bool(p.good & set(p.shown)) for p in judged) >= 26
    # Any change of the rule moves these two. They cover only the stories judged here: judge what
    # the new rule offers (docs/TESTING.md) before writing new numbers down.
    assert (good, shown) == (53, 64)


def story(*headlines: str, people: tuple[str, ...] = (), opening: str | None = None) -> Story:
    return Story([(h, opening) for h in headlines], name_stems(people))


def is_related(a: Story, b: Story) -> bool:
    forward, back = related(a, [b]) == [0], related(b, [a]) == [0]
    assert forward == back  # neither story is more related to the other
    return forward


def test_word_forms_of_one_affair_are_the_same_words() -> None:
    assert is_related(
        story("Ukraina dhe Rusia nisin armëpushimin për Krishtlindje"),
        story("Armëpushimi mes Ukrainës dhe Rusisë, akuza për shkelje"),
    )


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (
            "Aksident i rëndë në Elbasan, humb jetën një 25-vjeçar",
            "Aksident në Cërrik, humb jetën një 36-vjeçar",
        ),
        (
            "Hapet ura e re në Prizren",
            "Prizren, arsimtarët kërkojnë paga më të larta",
        ),
        (
            "Presidentja takon ambasadorin, diskutojnë për bashkëpunimin",
            "Kryeministri takon ambasadorin, flasin për bashkëpunimin",
        ),
    ],
    ids=["two accidents", "one town", "two meetings"],
)
def test_the_same_kind_of_news_is_not_the_same_news(a: str, b: str) -> None:
    assert not is_related(story(a), story(b))


def test_sharing_only_a_person_is_not_a_relation() -> None:
    who = ("Blerim Gurësi", "Gurësi", "Drita Gurësi")
    a = "Blerim Gurësi zgjidhet në krye të doganave"
    b = "Gurësi: Buxheti i arsimit është i pamjaftueshëm"
    assert not is_related(story(a, people=who), story(b, people=who))
    # also when their first name and surname are both there, and the analysis knows them from
    # one of the two stories only
    c = "Blerim Gurësi e viziton panairin e librit"
    assert not is_related(story(a, people=who), story(c))
    # nor when the opening lines share more words: the headlines still have only the name
    opening = "Inceneratori i Mitrovicës dhe tenderi i kompanisë austriake"
    assert not is_related(
        story(a, people=who, opening=opening), story(b, people=who, opening=opening)
    )


def test_one_strong_word_is_not_enough() -> None:
    assert not is_related(
        story("Inceneratori i ri hapet në Mitrovicë"),
        story("Banorët e Lipjanit nuk e duan inceneratorin"),
    )
    assert is_related(
        story("Inceneratori i ri hapet në Mitrovicë"),
        story("Mitrovicë, banorët nuk e duan inceneratorin"),
    )


def test_a_match_in_the_opening_lines_alone_is_not_enough() -> None:
    opening = "Inceneratori i Mitrovicës, tenderi i kontestuar dhe kompania austriake"
    assert not is_related(
        story("Gjykata shpall vendimin", opening=opening),
        story("Banorët dalin në rrugë", opening=opening),
    )


def test_the_closest_story_comes_first_and_six_at_most() -> None:
    me = story("Inceneratori i Mitrovicës, kompania austriake fiton tenderin")
    near = story("Kompania austriake e fitoi tenderin për inceneratorin e Mitrovicës")
    far = story("Mitrovicë, banorët nuk e duan inceneratorin")
    other = story("Muriqi shënon dy gola ndaj Barcelonës")
    assert related(me, [far, other, near]) == [2, 0]
    assert related(me, [far] * 10) == list(range(SHOWN))
    assert related(me, [far, near], limit=1) == [1]
    assert related(me, []) == []


def test_a_story_without_telling_words_has_no_related_stories() -> None:
    dull = story("Policia arreston tre persona", people=("Tre Persona",))
    assert telling_words(profile(dull)) == {}
    assert similarity(profile(dull), profile(dull)) is None
    assert similarity(profile(story("")), profile(story(""))) is None


def test_words_of_everyday_news_weigh_less_than_rare_ones() -> None:
    usual = Ordinary({"energj": 0.1, "ngroht": 0.5}, 0.001)
    p = profile(story("Energji, ngrohtore, inceneratori"), usual)
    rare = tokens("inceneratori")[0]
    assert p.words[rare] > p.words["energj"] > 0
    assert "ngroht" not in p.words and "ngroht" not in p.headline  # in every other article


def test_the_stock_words_are_words_of_every_kind_of_news() -> None:
    stock = stock_words()
    assert len(stock) > 450
    kinds = "arrestohen aksidenti takimi kritikoi ndeshjen dhjetorit paktën"
    assert set(tokens(kinds)) <= stock
    # what tells one story from another stays out: countries, towns, subjects, institutions
    subjects = "Kosovë Ukrainë Prizren Prishtinë energji zgjedhje pension protestë Speciale KFOR"
    assert not stock & set(tokens(subjects))
    assert not stock & BROAD_PLACES
