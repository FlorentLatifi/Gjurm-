"""The MCP server's tools against a stand-in for the public API (no SDK, no network)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from gjurme.mcp_server import (
    GjurmeError,
    PublicAPI,
    get_blindspots,
    get_outlet_profile,
    get_story,
    search_stories,
)

STORY = {
    "id": 7,
    "title": "Kuvendi miraton buxhetin",
    "summary_en": "The Assembly passed the budget.",
    "summary_scope": "story",
    "summary_outlets": 3,
    "topic_name": "Politics & Government",
    "source_count": 3,
    "article_count": 3,
    "first_published_at": "2026-12-15T09:00:00Z",
    "last_published_at": "2026-12-15T11:00:00Z",
    "first_source_name": "KOHA",
    "coverage": {"region": {"XK": 2, "AL": 1}, "bias": {"left": 0, "center": 3, "right": 0}},
    "tone": {"negative": 0, "neutral": 3, "positive": 0},
    "blindspots": [{"kind": "region", "missing": "MK", "followed": 4}],
    "articles": [
        {"title": "Buxheti kalon", "source_name": "Top Albania", "source_country": "AL",
         "source_bias": "lean_left", "published_at": "2026-12-15T11:00:00Z", "url": "https://a.al/1",
         "sentiment_label": "neutral", "is_first": False},
        {"title": "Kuvendi miraton buxhetin", "source_name": "KOHA", "source_country": "XK",
         "source_bias": "center", "published_at": "2026-12-15T09:00:00Z", "url": "https://koha.net/1",
         "sentiment_label": "neutral", "is_first": True},
        {"title": "Buxheti 2027 u votua", "source_name": "Zëri", "source_country": "XK",
         "source_bias": "center", "published_at": "2026-12-15T10:00:00Z", "url": "https://zeri.info/1",
         "sentiment_label": "neutral", "is_first": False},
    ],
    "entities": [{"name": "Kuvendi i Kosovës"}],
    "related": [{"id": 9, "title": "Opozita kundër buxhetit"}],
}  # fmt: skip


def _api(routes: dict[str, Any], seen: list[httpx.Request] | None = None) -> PublicAPI:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        body = routes.get(request.url.path)
        if body is None:
            return httpx.Response(404, json={"detail": {"code": "not_found"}})
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, json=body)

    return PublicAPI("https://site.example", httpx.Client(transport=httpx.MockTransport(handler)))


def test_search_sends_the_query_and_shapes_each_story() -> None:
    seen: list[httpx.Request] = []
    api = _api({"/api/v1/stories": {"items": [STORY], "total": 1}}, seen)
    out = search_stories(api, " buxheti ", days=7, country="XK", min_outlets=2, limit=5)
    params = dict(seen[0].url.params)
    assert params == {
        "q": "buxheti", "days": "7", "country": "XK", "min_sources": "2", "sort": "top",
        "page_size": "5",
    }  # fmt: skip
    assert "topic" not in params  # unset filters are not sent: the CDN keeps one copy
    [s] = out["stories"]
    assert s["story_id"] == 7 and s["outlets_by_country"] == {"XK": 2, "AL": 1}
    assert s["story_page"] == "https://site.example/stories/7"
    assert s["summary"].endswith("(machine summary of 3 outlets' reports)")
    assert s["blindspots"] == ["none of the 4 followed outlets in North Macedonia covered it"]
    assert seen[0].headers["user-agent"].startswith("gjurme-mcp/")


def test_search_needs_a_query() -> None:
    with pytest.raises(GjurmeError, match="2 characters"):
        search_stories(_api({}), " x ")


def test_a_headline_only_story_has_no_summary() -> None:
    story = {**STORY, "summary_en": "[headline, no AI summary] Kuvendi miraton buxhetin"}
    out = search_stories(_api({"/api/v1/stories": {"items": [story]}}), "buxheti")
    assert out["stories"][0]["summary"] is None


def test_story_headlines_grouped_by_country_in_time_order() -> None:
    out = get_story(_api({"/api/v1/stories/7": STORY}), 7)
    by = out["headlines_by_country"]
    assert list(by) == ["Kosovo", "Albania"]
    assert [h["outlet"] for h in by["Kosovo"]] == ["KOHA", "Zëri"]
    assert by["Kosovo"][0]["reported_first"] is True and by["Kosovo"][0]["url"].startswith("https")
    assert by["Albania"][0]["perspective"] == "lean_left"
    assert out["related_stories"] == [{"story_id": 9, "headline": "Opozita kundër buxhetit"}]


def test_unknown_story() -> None:
    with pytest.raises(GjurmeError, match="no story 99"):
        get_story(_api({}), 99)


def test_blindspots_pass_the_kind_and_the_method() -> None:
    seen: list[httpx.Request] = []
    api = _api(
        {"/api/v1/stories/blindspots": {"method": "Region blindspot: ...", "items": [STORY]}}, seen
    )
    out = get_blindspots(api, kind="region", days=14, limit=3)
    assert dict(seen[0].url.params) == {"kind": "region", "days": "14", "limit": "3"}
    assert out["method"].startswith("Region") and out["stories"][0]["story_id"] == 7


def test_outlet_profile_and_an_unknown_slug() -> None:
    profile = {
        "slug": "koha", "name": "KOHA", "country": "XK", "bias": "center", "factuality": "high",
        "ownership": "media_group", "owner": "Koha Group", "ratings_note": "Editorial review",
        "is_active": True, "top_topics": [{"name_en": "Sports"}], "overlap": [{"name": "Zëri"}],
    }  # fmt: skip
    api = _api(
        {"/api/v1/sources/koha": profile, "/api/v1/sources": [{"slug": "koha"}, {"slug": "zeri"}]}
    )
    out = get_outlet_profile(api, " KOHA ")
    assert out["country"] == "Kosovo" and out["ratings_basis"] == "Editorial review"
    assert out["top_topics"] == ["Sports"] and out["outlet_page"].endswith("/sources/koha")
    with pytest.raises(GjurmeError, match="known slugs: koha, zeri"):
        get_outlet_profile(api, "nope")


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(422, json={"detail": {"code": "invalid_range"}}), "rejected the query"),
        (httpx.Response(503, text="down"), "HTTP 503"),
    ],
)
def test_api_errors_become_readable_tool_errors(response: httpx.Response, message: str) -> None:
    with pytest.raises(GjurmeError, match=message):
        search_stories(_api({"/api/v1/stories": response}), "buxheti")


def test_a_timeout_is_a_readable_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    api = PublicAPI("https://site.example", httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(GjurmeError, match="did not answer in time"):
        get_story(api, 7)


def test_the_base_url_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GJURME_API_URL", "https://other.example/")
    assert PublicAPI().base == "https://other.example"
    monkeypatch.delenv("GJURME_API_URL")
    assert PublicAPI().base == "https://gjurm.vercel.app"
