"""Story clustering text similarity: tokens, TF-IDF and the names in a headline."""

from __future__ import annotations

import pytest

from gjurme.sources.ratings import bias_group
from gjurme.stories.similarity import (
    Doc,
    apply_place_lexicon,
    cosine,
    idf_table,
    name_stems,
    place_lexicon,
    tokens,
    vector,
)


def test_tokens_fold_stem_and_drop_noise() -> None:
    # Inflections of one word share a stem; stopwords, outlet labels and 1-digit numbers go.
    assert tokens("Prishtinë, Prishtinës dhe Prishtinën") == ["prish", "prish", "prish"]
    # short names keep their case endings within six letters; one ending is dropped
    assert tokens("Kurti, Kurtin, Kurtit") == ["kurt", "kurt", "kurt"]
    assert tokens("Prizren Prizrenit") == ["prizr", "prizr"]
    assert tokens("presidenti presioni") == ["presid", "presio"]  # long words stay apart
    assert tokens("VIDEO: Kuvendi i Kosovës për 2 orë") == ["kuvend", "kosov"]
    assert tokens("Buxheti 2027") == tokens("buxhetin 2027") == ["buxhe", "2027"]
    assert tokens(None) == [] and tokens("") == []


def test_name_stems_match_partial_names() -> None:
    assert name_stems(["Vjosa Osmani"]) & name_stems(["Osmanit"]) == {"osman"}
    assert name_stems(["e"]) == frozenset()


def test_idf_weights_rare_terms_higher() -> None:
    docs = [Doc(i, "Kuvendi mblidhet sot") for i in range(5)] + [Doc(9, "Kuvendi dhe Prizreni")]
    idf = idf_table(docs)
    assert idf["prizr"] > idf["kuvend"]
    v = vector(docs[-1], idf)
    assert v["prizr"] > v["kuvend"]
    assert cosine(v, v) == pytest.approx(1.0)
    assert vector(Doc(1, "dhe e në"), idf) == {}  # nothing but stopwords


def test_place_lexicon_finds_places_inside_other_names() -> None:
    # Keyword rules type "Spitali i Tiranës" as an organisation; Tirana is a place elsewhere.
    a = Doc(1, "Spitali i Tiranës merr pajisje", other_entities=["Spitali i Tiranës"])
    b = Doc(2, "Spitali i Shkodrës merr pajisje", other_entities=["Spitali i Shkodrës"])
    c = Doc(3, "Protestë në Tiranë", places=["Tiranë"])
    d = Doc(4, "Shi në Shkodër", places=["Shkodrës"])
    lexicon = place_lexicon([a, b, c, d])
    na, nb = apply_place_lexicon(a.names, lexicon), apply_place_lexicon(b.names, lexicon)
    assert na.places == {"tiran"} and "tiran" not in na.orgs
    assert nb.places == name_stems(["Shkodrës"]) and not nb.orgs & nb.places


def test_bias_groups() -> None:
    assert [bias_group(b) for b in ("left", "lean_left", "center", "lean_right", "right")] == [
        "left",
        "left",
        "center",
        "right",
        "right",
    ]
    assert bias_group("unrated") == bias_group("bogus") == "unrated"
