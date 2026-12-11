"""``gjurme enrich-record`` and ``enrich-eval``: a recorded run from the database, then scored."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from gjurme.cli import app
from gjurme.config import get_settings
from gjurme.db.models import Article, Source
from gjurme.db.session import get_engine, get_sessionmaker
from gjurme.enrichment.evaluation import from_logs
from gjurme.ingestion.normalize import normalize_key, sha256_hex
from tests.conftest import TEST_DATABASE_URL

pytestmark = pytest.mark.integration

EXCERPTS = [
    "Kuvendi i Kosovës miratoi sot buxhetin e vitit të ardhshëm me votat e shumicës.",
    "Një aksident trafiku në autostradën Prishtinë–Ferizaj la dy të lënduar rëndë.",
]
TITLES = ["Kuvendi miraton buxhetin", "Aksident në autostradë, dy të lënduar"]


def _articles(s: Session) -> list[int]:
    src = Source(
        slug="koha",
        name="KOHA",
        homepage_url="https://koha.example.com/",
        feed_url="https://koha.example.com/feed/",
        language="sq",
        country="XK",
    )
    s.add(src)
    s.flush()
    ids = []
    for n, (title, excerpt) in enumerate(zip(TITLES, EXCERPTS, strict=True)):
        art = Article(
            source_id=src.id,
            url=f"https://koha.example.com/{n}",
            canonical_url=f"https://koha.example.com/{n}",
            url_hash=sha256_hex("koha", str(n)),
            title=title,
            title_normalized=normalize_key(title),
            title_hash=sha256_hex(title),
            excerpt=excerpt,
            language="sq",
            published_at=datetime(2026, 12, 8, 10, n, tzinfo=UTC),
            published_date=date(2026, 12, 8),
            content_hash=sha256_hex(title, str(n)),
        )
        s.add(art)
        s.flush()
        ids.append(art.id)
    s.commit()
    return ids


def _gold(path: Path, ids: list[int], labelled: bool) -> None:
    labels = [
        ("politics", "neutral", [{"name": "Kuvendi i Kosovës", "type": "organization"}]),
        ("accidents_disasters", "negative", [{"name": "Prishtina", "type": "location"}]),
    ]
    arts = []
    for i, (aid, title) in enumerate(zip(ids, TITLES, strict=True), 1):
        topic, sentiment, ents = labels[i - 1]
        arts.append(
            {
                "id": i,
                "article_id": aid,
                "outlet": "koha",
                "source_name": "KOHA",
                "published_at": "2026-12-08T10:00:00Z",
                "title": title,
                "url": f"https://koha.example.com/{i}",
                "candidates": [],
                "topic": topic if labelled else None,
                "sentiment": sentiment if labelled else None,
                "entities": ents if labelled else None,
            }
        )
    path.write_text(json.dumps({"format": 1, "articles": arts}, ensure_ascii=False))


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("GJURME_ENV", "test")
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("LOG_FORMAT", "text")
    for cached in (get_settings, get_engine, get_sessionmaker):
        cached.cache_clear()
    yield
    for cached in (get_settings, get_engine, get_sessionmaker):
        cached.cache_clear()


def test_record_then_score(db, cli_env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    with db() as s:
        ids = _articles(s)
    gold = tmp_path / "gold.json"
    _gold(gold, ids, labelled=False)  # a run can be recorded before the labels
    out = tmp_path / "recorded-raw.json"
    runner = CliRunner()
    result = runner.invoke(
        app,
        ["enrich-record", "--gold", str(gold), "--out", str(out), "--name", "fake model",
         "--rules", "--print-tag", "test"],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    stored = out.read_text("utf-8")
    for excerpt in EXCERPTS:  # never the publisher's text: not in the file, not in the log
        assert excerpt not in stored and excerpt not in result.output
        assert excerpt[:30] not in stored and excerpt[:30] not in result.output
    data = json.loads(stored)
    assert data["missing_excerpt"] == []
    assert set(data["providers"]) == {"fake model", "keyword rules, full text"}
    assert "kuvendi" in data["tokens"]["1"] and "ferizaj" in data["tokens"]["2"]
    assert from_logs([result.output]) == [data]  # the log alone rebuilds the run

    merged = tmp_path / "recorded-2026-12-11.json"
    log = _log(tmp_path, result.output)
    result = runner.invoke(
        app, ["enrich-eval", "--gold", str(gold), "--merge", str(merged), "--from-log", str(log)]
    )
    assert result.exit_code == 0, result.output

    _gold(gold, ids, labelled=True)
    baseline = tmp_path / "baseline.json"
    args = ["enrich-eval", "--gold", str(gold), "--recorded", str(merged)]
    result = runner.invoke(app, [*args, "--write-baseline", str(baseline)])
    assert result.exit_code == 0, result.output
    assert "| fake model |" in result.output and "| keyword rules (headline" in result.output
    result = runner.invoke(app, [*args, "--baseline", str(baseline)])
    assert result.exit_code == 0, result.output

    worse = json.loads(baseline.read_text())
    worse["fake model"]["topic_accuracy"] = 1.01  # a baseline no run can reach: a regression
    baseline.write_text(json.dumps(worse))
    result = runner.invoke(app, [*args, "--baseline", str(baseline)])
    assert result.exit_code == 1
    assert "REGRESSION fake model: topic_accuracy" in result.output


def _log(tmp: Path, text: str) -> Path:
    path = tmp / "job.log"
    path.write_text("\n".join(f"2026-12-11T10:00:00.000Z {line}" for line in text.splitlines()))
    return path
