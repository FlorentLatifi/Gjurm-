"""The front page's order when one event fills it (ADR-041), on real front pages.

``tests/fixtures/front`` holds the 60 best-ranked stories of five real moments: each story's
outlets, its reports' headlines and content words (metadata and derived data only, ADR-003), and
the events it belongs to, labelled by hand (``maybe``: it could be argued either way).
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from gjurme.stories import spread as rule
from gjurme.stories.spread import Ordinary, Report, ordinary, ordinary_shares, report_words, spread

FRONT = Path(__file__).parents[1] / "fixtures" / "front"


def front(day: str) -> list[dict[str, Any]]:
    stories: list[dict[str, Any]] = json.loads((FRONT / f"{day}.json").read_text("utf-8"))[
        "stories"
    ]
    return stories


def order(stories: list[dict[str, Any]]) -> list[dict[str, Any]]:
    reports: list[list[Report]] = [
        [(r[0], r[1] if len(r) > 1 else None) for r in s["reports"]] for s in stories
    ]
    return [stories[i] for i in spread(reports)]


def most_of_one_event(stories: list[dict[str, Any]], first: int = 20) -> int:
    return max(Counter(e for s in stories[:first] for e in s.get("events", [])).values())


@pytest.mark.parametrize(
    ("day", "before", "after"),
    [("2026-12-16", 10, 5), ("2026-12-11", 6, 4), ("2026-11-17", 5, 2)],
    ids=["an Assembly session", "power cuts", "the Hague judgment"],
)
def test_an_event_no_longer_fills_the_top_20(day: str, before: int, after: int) -> None:
    ranked = front(day)
    shown = order(ranked)
    assert most_of_one_event(ranked) == before
    assert most_of_one_event(shown) <= after


@pytest.mark.parametrize("day", ["2026-12-16", "2026-12-11", "2026-11-17"])
def test_only_stories_of_the_event_leave_the_top_20(day: str) -> None:
    ranked = front(day)
    shown = order(ranked)
    top = [id(s) for s in shown[:20]]
    kept = {e for s in shown[:20] for e in (*s.get("events", []), *s.get("maybe", []))}
    left = [s for s in ranked[:20] if id(s) not in top]
    wrong = [s for s in left if not kept & {*s.get("events", []), *s.get("maybe", [])}]
    assert left
    assert [s["reports"][0][0] for s in wrong] == []


@pytest.mark.parametrize("day", ["2026-12-16", "2026-12-11", "2026-11-17", "2026-12-23"])
def test_the_lead_stays_and_no_story_is_lost(day: str) -> None:
    ranked = front(day)
    shown = order(ranked)
    assert shown[0] is ranked[0]
    assert sorted(map(id, shown)) == sorted(map(id, ranked))


@pytest.mark.parametrize("day", ["2026-12-10", "2026-12-23"])
def test_an_ordinary_days_top_20_stays_as_ranked(day: str) -> None:
    ranked = front(day)
    assert [id(s) for s in order(ranked)[:20]] == [id(s) for s in ranked[:20]]


# ------------------------------------------------------------------------------------------------
# The rule, on small pages
# ------------------------------------------------------------------------------------------------
USUAL = Ordinary({"kuvend": 0.05, "polic": 0.2}, 0.002)


def page(*headlines: str) -> list[list[Report]]:
    return [[(h, None)] for h in headlines]


FLOOD = page(*(f"Reduktimet e rrymës nga termocentrali {w}" for w in ("Alfa", "Beta", "Gama")))
FILLER = page(*(f"{a}ova {a}ira {a}usha" for a in "BCDFGHJKLMNPRSTVZ"))


def test_three_stories_of_an_event_are_not_a_flood() -> None:
    stories = [*FLOOD, *FILLER]
    assert spread(stories, USUAL) == list(range(len(stories)))


def test_from_the_third_on_the_stories_of_a_flood_wait_for_their_turn() -> None:
    stories = [*FLOOD, *page("Reduktimet e rrymës nga termocentrali Delta"), *FILLER, *FILLER[:6]]
    shown = spread(stories, USUAL)
    assert shown[:2] == [0, 1]
    # 19 stories must pass before the first of the event is no longer above the third
    assert shown.index(2) == 20
    assert shown.index(3) == 21


def test_everyday_words_make_no_flood() -> None:
    """Six arrests on one page are ordinary news, though their headlines share three words."""
    arrests = page(*(f"Policia arreston të dyshuarin {a}ova {a}ira" for a in "BCDFGH"))
    everyday = Ordinary({"polic": 0.2, "arres": 0.15, "dyshu": 0.15}, 0.002)
    assert spread([*arrests, *FILLER], everyday) == list(range(6 + len(FILLER)))
    assert spread([*arrests, *FILLER], USUAL) != list(range(6 + len(FILLER)))


def test_one_shared_word_is_never_enough() -> None:
    """A hospital's name links a minister's illness to a power cut, not the two stories."""
    stories = [*page(*(f"QKUK {a}ova {a}ira" for a in "BCDFGH")), *FILLER]
    assert spread(stories, USUAL) == list(range(len(stories)))


def test_a_page_of_one_event_stays_as_ranked() -> None:
    stories = page(*(f"Reduktimet e rrymës nga termocentrali {c}ova" for c in "BCDFGHJK"))
    assert spread(stories, USUAL) == list(range(8))


def test_nothing_to_order() -> None:
    assert spread([], USUAL) == []
    assert spread([[]], USUAL) == [0]
    assert spread(page("Video", "2026"), USUAL) == [0, 1]


def test_feed_boilerplate_money_and_numbers_say_nothing() -> None:
    signed = "Artikulli Policia arreston u shfaq më parë në Radio Dukagjini"
    assert report_words((signed, "12 milionë euro")).keys() == {"polic", "arres"}


def test_a_word_that_filled_one_period_is_not_ordinary() -> None:
    crisis = [("Rryma mungon", None)] * 50 + [("Policia njofton", None)] * 50
    calm = [("Policia njofton", None)] * 50 + [("Moti sot", None)] * 50
    table = ordinary_shares([crisis, calm, calm])
    assert "rrym" not in table.words
    assert table.share("polic") == 0.5
    assert table.share("rrym") == table.rare == 0.005


def test_the_shipped_table_knows_everyday_words() -> None:
    table = ordinary()
    assert table.share("polic") > 0.03  # the police are in the news every day
    assert table.share("rrym") < 0.01  # power cuts are not, though two samples are full of them
    assert not rule._IGNORED & table.words.keys()
