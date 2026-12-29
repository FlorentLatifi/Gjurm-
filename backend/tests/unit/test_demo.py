"""The synthetic data behind ``gjurme demo seed``, which the end-to-end tests run on."""

from __future__ import annotations

from datetime import UTC, datetime

from gjurme.demo import generate


def test_no_demo_article_is_dated_after_the_clock_it_was_made_with() -> None:
    # The demo is seeded at whatever hour it happens to run, so try all of them. An article from
    # the future reads "updated in 18 minutes" and fails the end-to-end tests at some hours only.
    for hour in range(24):
        now = datetime(2026, 12, 29, hour, 30, tzinfo=UTC)
        ahead = [i.link for i in generate(days=2, now=now) if i.published > now]
        assert ahead == [], f"seeded at {now:%H:%M}"
