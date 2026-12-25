"""The front page is made once per run, while the database is awake (api/front_page.py, ADR-044)."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from gjurme import demo
from gjurme.api import budget as rb
from gjurme.api import front_page
from gjurme.config import Settings
from gjurme.pipeline.runner import run_pipeline
from tests.integration import front_page_site as fp
from tests.integration.helpers import add_source
from tests.integration.test_api import make_article, today
from tests.integration.test_reader_budget import TOKEN, limited

pytest.importorskip("vercel.cache", reason="uv sync --extra vercel")
pytestmark = pytest.mark.integration
TOP = "/api/v1/stories?days=3&min_sources=2&page=1&page_size=15&sort=top"


@pytest.fixture
def site(
    monkeypatch: pytest.MonkeyPatch, db: sessionmaker[Session], settings: Settings
) -> Iterator[fp.Site]:
    with fp.on_the_clock(monkeypatch, db, limited(settings)) as made:
        yield made


def test_a_day_of_visits_never_wakes_the_database(site: fp.Site) -> None:
    """Somebody opens the site 17 minutes after each run: every time a new instance answers, and
    the database has been asleep for a while."""
    for _ in range(6):
        started = site.clock.now
        assert site.run_pipeline() is None
        site.clock.now = started + 17 * 60
        site.new_instance()
        site.open_front_page()
        site.clock.now = started + fp.EVERY
    assert site.wakes == 0
    assert site.awake_seconds < 6 * 15  # the few seconds between a run's end and the refresh


def test_without_the_refresh_every_such_visit_wakes_it(site: fp.Site) -> None:
    """What the test above protects against."""
    for _ in range(4):
        started = site.clock.now
        site.run_pipeline(then_refresh=False)
        site.clock.now = started + 17 * 60
        site.new_instance()
        site.open_front_page()
        site.clock.now = started + fp.EVERY
    assert site.wakes == 4


def test_the_shared_answers_are_the_databases(
    site: fp.Site, db: sessionmaker[Session], settings: Settings
) -> None:
    with db() as s, s.begin():
        demo.seed(s, settings, days=3)
    run_pipeline(settings, db, trigger="test", stages=["process", "enrich", "cluster"])
    site.clock.now += 60
    site.run_pipeline(then_refresh=False)
    computed = {path: site.client.get(path) for path in rb.FRONT_PAGE}
    assert all("from=database" in r.headers[front_page.COPY_HEADER] for r in computed.values())
    assert len(computed[TOP].json()["items"]) >= 5
    site.statements.clear()
    site.new_instance()
    for path, first in computed.items():
        copy = site.client.get(path)
        assert "from=shared" in copy.headers[front_page.COPY_HEADER]
        assert copy.content == first.content, path
        assert copy.headers["etag"] == first.headers["etag"]
        assert copy.headers["cdn-cache-control"] == first.headers["cdn-cache-control"]
    assert site.statements == []


def test_readers_see_a_new_run_as_soon_as_before(site: fp.Site) -> None:
    """The refresh must replace what the instance remembers from before the run."""

    def last_run() -> str:
        return str(site.open_front_page()["/api/v1/status?"]["last_success_at"])

    site.run_pipeline()
    before = last_run()
    site.clock.now += fp.EVERY - 243 - 5
    site.client.get("/api/v1/status")  # a reader, moments before the run: remembered
    site.clock.now += 5
    assert site.run_pipeline() is None
    site.clock.now += 121  # when the CDN's copies expire
    assert last_run() > before


def test_a_copy_made_during_the_run_does_not_survive_it(site: fp.Site) -> None:
    site.run_pipeline()
    site.clock.now += fp.EVERY - 243
    started = site.clock.now
    site.run_pipeline(then_refresh=False)
    site.clock.now -= 10  # ten seconds before the end, which the site cannot know
    with site.pipeline() as s, s.begin():
        s.execute(
            text("UPDATE ops.pipeline_runs SET status = 'running' WHERE started_at > :at"),
            {"at": fp.datetime.fromtimestamp(started - 1, fp.UTC)},
        )
    for path in rb.FRONT_PAGE:
        assert "from=database" in site.client.get(path).headers[front_page.COPY_HEADER]
    assert site.shared is not None
    site.clock.now += 10
    with site.pipeline() as s, s.begin():
        s.execute(
            text("UPDATE ops.pipeline_runs SET status = 'succeeded' WHERE finished_at IS NOT NULL")
        )
    assert site.refresh() is None
    assert site.clock.now < site.finished + fp.SLEEP  # before the database falls asleep


# ------------------------------------------------------------------------------------------
# The shared cache is a help, never a need
# ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("fault", ["none", "error", "slow", "gone"])
def test_the_site_works_without_the_shared_cache(site: fp.Site, fault: str) -> None:
    assert site.shared is not None
    if fault == "none":
        site.shared = None
    elif fault == "error":
        site.shared.status = 500
    elif fault == "slow":
        site.shared.answer_after = 3
    else:
        site.shared.shutdown()
        site.shared.server_close()
        site.shared = fp.RuntimeCache(site.clock)
        site.shared.server_close()
    site.new_instance()
    began = fp.real_time.monotonic()
    assert site.run_pipeline() is None
    for path in rb.FRONT_PAGE:  # the instance's own copies
        assert "from=memory" in site.client.get(path).headers[front_page.COPY_HEADER]
    assert fp.real_time.monotonic() - began < 3  # one wait for all of them, not one each
    if site.shared:
        site.shared.answer_after = 0


@pytest.mark.parametrize(
    "body",
    [
        b"null",
        b"[]",
        b'"x"',
        b"{}",
        b'{"value":{},"made":"x","until":1,"budget":"[]"}',
        b'{"value":{},"made":1,"until":null,"budget":"[]"}',
        b'{"value":{},"made":1,"until":1,"budget":"[1,2,3,4]"}',
        b"not json",
    ],
)
def test_a_copy_that_makes_no_sense_is_ignored(site: fp.Site, body: bytes) -> None:
    assert site.shared is not None
    site.shared.body = body
    answer = site.client.get(TOP)
    assert answer.status_code == 200
    assert "from=database" in answer.headers[front_page.COPY_HEADER]


def test_a_flood_does_not_use_up_the_free_reads(site: fp.Site) -> None:
    """Nobody can make the site ask the shared cache more often than now and then, neither when
    it has the answers nor when it has none and the budget is used up."""
    assert site.shared is not None
    site.run_pipeline()
    site.new_instance()
    site.shared.calls.clear()
    for i in range(60):
        assert site.client.get(f"{TOP}&nocdn={i}").status_code == 200
    assert site.shared.calls == {"read": 1}

    site.shared.items.clear()
    site.new_instance()
    with site.pipeline() as s, s.begin():
        s.execute(
            text("""
            UPDATE ops.settings SET value = value || jsonb_build_object(
              'bytes', -1, 'awake', -1, 'at', CAST(:now AS float8)) WHERE key = 'reader_budget'"""),
            {"now": site.clock.now},
        )
    site.shared.calls.clear()
    for i in range(60):
        assert site.client.get(f"{TOP}&nocdn={i}").status_code == 503
    assert site.shared.calls == {"read": 1}


def test_two_first_readers_of_a_new_instance_wait_for_one_copy(site: fp.Site) -> None:
    assert site.shared is not None
    site.run_pipeline()
    site.clock.now += 600
    client = site.new_instance()
    site.shared.calls.clear()
    site.shared.answer_after = 0.2
    came: list[str] = []
    readers = [
        threading.Thread(
            target=lambda: came.append(client.get(TOP).headers[front_page.COPY_HEADER])
        )
        for _ in range(4)
    ]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    assert len(came) == 4
    assert all("from=shared" in header for header in came)
    assert site.shared.calls == {"read": 1}
    assert site.wakes == 0


def test_a_new_instance_learns_the_budget_from_a_shared_copy(site: fp.Site) -> None:
    """The CDN's copy of the status carries it, whoever made that copy (ADR-043)."""
    site.run_pipeline()
    site.clock.now += 600
    site.statements.clear()
    site.new_instance()
    answer = site.client.get("/api/v1/status")
    assert "from=shared" in answer.headers[front_page.COPY_HEADER]
    assert rb._decode(answer.headers[rb.STATE_HEADER]) is not None
    assert site.statements == []


def test_an_article_taken_down_leaves_the_shared_copies_too(
    site: fp.Site, db: sessionmaker[Session]
) -> None:
    assert site.shared is not None
    with db() as s, s.begin():
        article = make_article(s, add_source(s, "alfa").id, "Lajm", today())
    site.run_pipeline()
    assert len(site.shared.items) == len(rb.FRONT_PAGE)
    done = site.client.post(
        f"/api/v1/admin/articles/{article}/hide",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"reason": "takedown request"},
    )
    assert done.status_code == 200, done.text
    assert site.shared.items == {}


@pytest.mark.parametrize("name", ["v2", ""])
def test_another_deployment_does_not_get_these_copies(site: fp.Site, name: str) -> None:
    """Its code may shape the answers differently; without a name nothing is shared."""
    assert site.shared is not None
    site.run_pipeline()
    site.new_instance()
    site.app.state.front_page._shared = front_page.SharedCopies(name)
    assert "from=database" in site.client.get(TOP).headers[front_page.COPY_HEADER]
    assert len(site.shared.items) == len(rb.FRONT_PAGE) + (name == "v2")


def test_only_the_front_page_is_shared(site: fp.Site) -> None:
    assert site.shared is not None
    site.run_pipeline()
    for path in ("/api/v1/stories?days=9", "/api/v1/articles?q=nga&page=2", "/health/ready"):
        assert site.client.get(path).status_code == 200
    assert len(site.shared.items) == len(rb.FRONT_PAGE)
