"""Analysis evaluation (``gjurme enrich-eval``): sample, gold set, scoring, recorded runs."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from gjurme.enrichment.evaluation import (
    RULES_CI,
    Candidate,
    GoldArticle,
    GoldError,
    Prediction,
    _match_entities,
    choose,
    evaluate,
    from_logs,
    load_gold,
    log_chunks,
    macro_f1,
    merge_recorded,
    predict_recorded,
    predict_rules,
    reachable_entities,
    record_run,
    recorded_file,
    regressions,
    score,
    text_tokens,
)
from gjurme.enrichment.providers import FakeProvider
from gjurme.enrichment.schema import EntityOut

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
FIXTURES = Path(__file__).parents[1] / "fixtures" / "enrich"


def _gold(
    i: int,
    title: str,
    topic: str | None = "politics",
    sentiment: str | None = "neutral",
    entities: tuple[tuple[str, str], ...] = (),
    tokens: tuple[str, ...] = (),
) -> GoldArticle:
    return GoldArticle(
        id=i,
        article_id=1000 + i,
        outlet="koha",
        source_name="KOHA",
        published_at=T0,
        title=title,
        topic=topic,
        sentiment=sentiment,
        entities=tuple(EntityOut(name=n, type=t) for n, t in entities),  # type: ignore[arg-type]
        tokens=tokens,
    )


def _answer(**over: Any) -> str:
    base = {
        "language": "sq",
        "primary_topic": "politics",
        "secondary_topics": [],
        "sentiment": "neutral",
        "sentiment_score": 0.0,
        "event_type": "statement",
        "summary_en": "The government met in Pristina to discuss the budget.",
        "summary_sq": "Qeveria u mblodh në Prishtinë për të diskutuar buxhetin.",
        "entities": [{"name": "Kosova", "type": "location"}],
        "countries": ["XK"],
        "confidence": 0.8,
    }
    base.update(over)
    return json.dumps(base, ensure_ascii=False)


# ------------------------------------------------------------------------------------------------
# Sample
# ------------------------------------------------------------------------------------------------
def _cand(i: int, outlet: str, topic: str, story: int | None = None) -> Candidate:
    return Candidate(
        i, outlet, outlet.upper(), f"2026-12-0{1 + i % 9}T10:00:00Z", f"T{i}", "", topic, story
    )


def test_choose_spreads_topics_and_outlets_one_per_story() -> None:
    pool = [_cand(i, f"o{i % 5}", "politics", story=i % 40) for i in range(200)]
    pool += [_cand(1000 + i, f"o{i % 5}", "health") for i in range(4)]
    pool += [_cand(2000 + i, f"o{(i + 2) % 5}", "sports") for i in range(3)]
    picked = choose(pool, 30, seed=1)
    assert len(picked) == 30
    topics = [c.topic for c in picked]
    assert topics.count("health") >= 2 and topics.count("sports") >= 2  # rare topics kept
    stories = [c.story_id for c in picked if c.story_id is not None]
    assert len(stories) == len(set(stories))  # one article per story
    per_outlet = Counter(c.outlet for c in picked)
    assert max(per_outlet.values()) - min(per_outlet.values()) <= 2  # outlets take turns
    assert choose(pool, 30, seed=1) == picked  # same seed, same sample


# ------------------------------------------------------------------------------------------------
# Gold set
# ------------------------------------------------------------------------------------------------
def test_load_gold_keeps_labelled_and_checks_labels(tmp_path: Path) -> None:
    arts = [
        {"id": 1, "article_id": 11, "outlet": "koha", "source_name": "KOHA",
         "published_at": "2026-12-08T09:00:00Z", "title": "A", "topic": "politics",
         "sentiment": "negative", "entities": [{"name": "Kosova", "type": "location"}]},
        {"id": 2, "article_id": 12, "outlet": "koha", "source_name": "KOHA",
         "published_at": "2026-12-08T09:00:00Z", "title": "B", "topic": None},
        {"id": 3, "article_id": 13, "outlet": "koha", "source_name": "KOHA",
         "published_at": "2026-12-08T09:00:00Z", "title": "C", "skip": True},
    ]  # fmt: skip
    path = tmp_path / "gold.json"
    path.write_text(json.dumps({"articles": arts}))
    gold = load_gold(path)
    assert [g.id for g in gold] == [1] and gold[0].entities[0].name == "Kosova"
    assert [g.id for g in load_gold(path, labelled_only=False)] == [1, 2]
    arts[0]["topic"] = "weather"
    path.write_text(json.dumps({"articles": arts}))
    with pytest.raises(GoldError, match="unknown topic"):
        load_gold(path)


def test_the_committed_gold_set_has_no_article_text() -> None:
    data = json.loads((FIXTURES / "gold.json").read_text("utf-8"))
    allowed = {
        "id", "article_id", "outlet", "source_name", "published_at", "title", "url",
        "candidates", "topic", "sentiment", "entities", "skip", "tokens",
    }  # fmt: skip
    assert len(data["articles"]) >= 100
    for a in data["articles"]:
        assert set(a) <= allowed, set(a) - allowed
        assert a["url"].startswith("https://")


# ------------------------------------------------------------------------------------------------
# Scoring
# ------------------------------------------------------------------------------------------------
def test_entities_match_in_any_case_form_and_need_the_type() -> None:
    gold = [EntityOut(name="Kosova", type="location"), EntityOut(name="Albin Kurti", type="person")]
    pred = [EntityOut(name="Kosovës", type="location"), EntityOut(name="Kurti", type="person")]
    assert _match_entities(gold, pred, typed=True) == 1  # a surname is not the full name
    wrong_type = [EntityOut(name="Kosova", type="organization")]
    assert _match_entities(gold, wrong_type, typed=True) == 0
    assert _match_entities(gold, wrong_type, typed=False) == 1
    twice = [EntityOut(name="Kosova", type="location"), EntityOut(name="Kosovën", type="location")]
    assert _match_entities(gold, twice, typed=True) == 1  # each gold entity counts once


def test_macro_f1() -> None:
    assert macro_f1([("a", "a"), ("b", "b")]) == 1.0
    # a: P 1/2 R 1 → 2/3; b: P 0 R 0 → 0; mean 1/3
    assert macro_f1([("a", "a"), ("b", "a")]) == pytest.approx(1 / 3)


def test_gold_names_the_input_lacks_are_left_out_of_recall() -> None:
    g = _gold(
        1,
        "Kurti takon Rutten",
        entities=(("Kurti", "person"), ("Rutte", "person"), ("Brukseli", "location")),
        tokens=tuple(text_tokens("Kurti takon Rutten", "Takimi u mbajt sot.")),
    )
    assert [e.name for e in reachable_entities(g)] == ["Kurti", "Rutte"]


def test_score_counts_a_missing_or_invalid_answer_as_wrong() -> None:
    gold = [_gold(1, "A", "politics", "negative"), _gold(2, "B", "sports", "positive")]
    preds = [
        Prediction(id=1, valid=True, topic="politics", sentiment="negative", latency_ms=100),
        Prediction(id=2, valid=False, latency_ms=300),
    ]
    s = score("m", gold, preds)
    assert s.topic_accuracy == 0.5 and s.sentiment_accuracy == 0.5
    assert s.valid == 1 and s.answered == 2 and s.valid_share == 0.5
    assert s.latency_median_ms == 200


def test_recorded_answers_go_through_the_pipelines_parsing_and_grounding() -> None:
    excerpt = "Qeveria e Kosovës miratoi buxhetin për vitin e ardhshëm."
    title = "Buxheti miratohet në Prishtinë"
    g = _gold(1, title, entities=(("Kosova", "location"),),
              tokens=tuple(text_tokens(title, excerpt)))  # fmt: skip
    raw = _answer(
        entities=[
            {"name": "Kosova", "type": "location"},
            {"name": "Edi Rama", "type": "person"},  # not in the text: invented
        ]
    )
    records = [
        {"id": 1, "status": "succeeded", "raw": raw, "latency_ms": 900},
        {"id": 2, "status": "failed", "raw": None, "latency_ms": None},
    ]
    p = predict_recorded([g, _gold(2, "X")], records)
    assert p[0].valid and [e.name for e in p[0].entities] == ["Kosova"]
    assert p[0].invented == ("Edi Rama",)
    assert p[1].failed and not p[1].valid
    bad = predict_recorded(
        [g], [{"id": 1, "status": "succeeded", "raw": "{not json", "latency_ms": 1}]
    )
    assert not bad[0].valid and not bad[0].failed


def test_grounding_on_the_tokens_matches_grounding_on_the_text() -> None:
    """The committed tokens give the grounding check the same answer as the excerpt did."""
    from gjurme.enrichment.grounding import ground_entities

    excerpt = (
        "Ministri Hekuran Murati tha në Kuvendin e Kosovës se BE-ja do të ndihmojë Prishtinën."
    )
    title = "Murati: BE do të ndihmojë"
    names = [
        EntityOut(name="Hekuran Murati", type="person"),
        EntityOut(name="Kuvendi i Kosovës", type="organization"),
        EntityOut(name="BE", type="organization"),
        EntityOut(name="Prishtina", type="location"),
        EntityOut(name="Albin Kurti", type="person"),
        EntityOut(name="Tirana", type="location"),
    ]
    tokens = " ".join(text_tokens(title, excerpt))
    assert ground_entities(names, f"{title}\n{excerpt}") == ground_entities(
        names, f"{title}\n{tokens}"
    )


def test_keyword_rules_are_scored_anew() -> None:
    gold = [
        _gold(1, "Aksident trafiku në Prishtinë, një i vdekur", "accidents_disasters", "negative")
    ]
    preds = predict_rules(gold)
    assert preds[0].valid and preds[0].topic is not None


# ------------------------------------------------------------------------------------------------
# Recorded files, logs, baseline
# ------------------------------------------------------------------------------------------------
def test_recorded_file_keeps_tokens_never_the_excerpt() -> None:
    excerpt = "Një fjali e plotë nga botuesi që nuk duhet ruajtur kurrë si tekst."
    g = _gold(1, "Titulli")
    rec = record_run([g], {g.article_id: excerpt}, FakeProvider())
    data = recorded_file(
        [g], {g.article_id: excerpt}, {"fake": {"records": [r.as_dict() for r in rec]}}
    )
    text = json.dumps(data, ensure_ascii=False)
    assert excerpt not in text and "botuesi që nuk" not in text
    assert data["tokens"]["1"] == sorted(data["tokens"]["1"])
    assert data["missing_excerpt"] == []


def test_log_chunks_round_trip_with_timestamps_and_merge_shards() -> None:
    parts = []
    for k in range(2):
        g = _gold(k + 1, f"Titulli {k}")
        rec = record_run([g], {g.article_id: "tekst"}, FakeProvider())
        provider = {"fake": {"model": "fake", "records": [r.as_dict() for r in rec]}}
        parts.append(recorded_file([g], {g.article_id: "tekst"}, provider))
    log = "\n".join(
        f"2026-12-11T10:00:0{i}.1234567Z {line}"
        for i, p in enumerate(parts)
        for line in log_chunks(p, f"local-fake-{i}")
    )
    back = from_logs([log])
    assert back == parts
    merged = merge_recorded(back)
    assert [r["id"] for r in merged["providers"]["fake"]["records"]] == [1, 2]
    assert set(merged["tokens"]) == {"1", "2"}


def test_regressions_against_a_baseline() -> None:
    gold = [_gold(1, "A", "politics", "negative")]
    s = score("m", gold, [Prediction(id=1, valid=True, topic="politics", sentiment="neutral")])
    base = {"m": {"topic_accuracy": 1.0, "sentiment_accuracy": 0.5, "invented_per_100": 0.0}}
    problems = regressions([s], base, tolerance=0.02)
    assert problems == ["m: sentiment_accuracy 0.000 < baseline 0.500"]
    assert regressions([s], {"gone": {"topic_accuracy": 0.1}}, 0.02) == [
        "gone: not evaluated (missing recorded run?)"
    ]


def test_evaluate_end_to_end(tmp_path: Path) -> None:
    gold_path = tmp_path / "gold.json"
    gold_path.write_text(
        json.dumps(
            {
                "articles": [
                    {"id": 1, "article_id": 11, "outlet": "koha", "source_name": "KOHA",
                     "published_at": "2026-12-08T09:00:00Z", "title": "Qeveria e Kosovës",
                     "topic": "politics", "sentiment": "neutral",
                     "entities": [{"name": "Kosova", "type": "location"}]}
                ]
            }
        )
    )  # fmt: skip
    rec = {
        "format": 1,
        "tokens": {"1": text_tokens("Qeveria e Kosovës", "Kosova ka qeveri të re.")},
        "providers": {
            "model-x": {
                "records": [{"id": 1, "status": "succeeded", "raw": _answer(), "latency_ms": 5}]
            }
        },
    }
    rec_path = tmp_path / "recorded-x.json"
    rec_path.write_text(json.dumps(rec))
    results = evaluate(gold_path, [rec_path])
    assert [r.name for r in results] == [RULES_CI, "model-x"]
    m = results[1]
    assert m.topic_accuracy == 1.0 and m.entity_precision == 1.0 and m.entity_recall == 1.0


def test_sample_from_the_public_api() -> None:
    import httpx

    from gjurme.enrichment.evaluation import dumps, sample_from_api

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/sources":
            return httpx.Response(200, json=[{"slug": "koha"}, {"slug": "zeri"}])
        if path == "/api/v1/articles":
            slug = request.url.params["source"]
            page = int(request.url.params["page"])
            items = [
                {
                    "id": (1 if slug == "koha" else 2) * 100 + page * 10 + i,
                    "source_slug": slug,
                    "source_name": slug.upper(),
                    "published_at": f"2026-12-0{page + 1}T1{i}:00:00Z",
                    "title": f"{slug} {page} {i}",
                    "url": f"https://{slug}.example.com/{page}/{i}",
                    "topic_slug": "politics" if i % 2 else "sports",
                    "story_id": None,
                    "duplicate_of_id": 7 if i == 3 else None,  # a hidden copy: left out
                    "enrichment_status": "succeeded",
                }
                for i in range(4)
            ]
            return httpx.Response(200, json={"items": items, "pages": 2})
        if path.startswith("/api/v1/articles/"):
            return httpx.Response(
                200, json={"entities": [{"name": "Kosova", "type": "location", "id": 1}]}
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    data = sample_from_api(
        "https://site.example", size=8, days=7, until=T0.date(), seed=3, client=client
    )
    arts = data["articles"]
    assert len(arts) == 8 and [a["id"] for a in arts] == list(range(1, 9))
    assert {a["outlet"] for a in arts} == {"koha", "zeri"}
    assert all(a["candidates"] == [{"name": "Kosova", "type": "location"}] for a in arts)
    assert all(a["topic"] is None and a["entities"] is None for a in arts)
    assert json.loads(dumps(data)) == data


def test_wilson_interval() -> None:
    from gjurme.enrichment.evaluation import wilson

    lo, hi = wilson(12, 20)
    assert 0.38 < lo < 0.40 and 0.77 < hi < 0.79
    assert wilson(0, 0) == (0.0, 0.0)


def test_label_free_scores_cover_every_recorded_article(tmp_path: Path) -> None:
    from gjurme.enrichment.evaluation import label_free, report_label_free

    arts = [
        {"id": i, "article_id": 10 + i, "outlet": "koha", "source_name": "KOHA",
         "published_at": "2026-12-08T09:00:00Z", "title": "Qeveria e Kosovës", "topic": None}
        for i in (1, 2)
    ]  # fmt: skip
    gold_path = tmp_path / "gold.json"
    gold_path.write_text(json.dumps({"articles": arts}))
    invented = _answer(entities=[{"name": "Edi Rama", "type": "person"}])
    rec = {
        "format": 1,
        "tokens": {"1": text_tokens("Qeveria e Kosovës", None), "2": []},
        "providers": {
            "m": {
                "records": [
                    {"id": 1, "status": "succeeded", "raw": invented, "latency_ms": 10},
                    {"id": 2, "status": "failed", "raw": None, "latency_ms": None},
                ]
            }
        },
    }
    rec_path = tmp_path / "recorded-x.json"
    rec_path.write_text(json.dumps(rec))
    [row] = label_free(gold_path, [rec_path])
    assert (row.articles, row.answered, row.valid) == (2, 1, 1)
    assert row.invented_per_100 == 100.0 and row.latency_median_ms == 10
    assert "| m | 1/2 |" in report_label_free([row])
