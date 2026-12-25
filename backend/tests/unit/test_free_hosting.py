"""Free hosting without a server (ADR-027): the Vercel adapter, vercel.json and the settings it
relies on. vercel.json must route exactly as the Caddyfile does on a server."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from gjurme import site_lists
from gjurme.api.app import create_app
from gjurme.api.budget import DAYS_SAVED, FRONT_PAGE
from gjurme.api.routers.share import SITE_PAGES
from gjurme.api.serverless import PATH_PARAM, VercelPaths, original_path, serverless_defaults
from gjurme.config import Settings

ROOT = Path(__file__).resolve().parents[3]
VERCEL = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
CADDYFILE = (ROOT / "frontend" / "Caddyfile").read_text(encoding="utf-8")
FUNCTION = "/api/index"


def test_serverless_defaults_fill_only_what_is_missing() -> None:
    env = {"VERCEL_PROJECT_PRODUCTION_URL": "gjurme.vercel.app", "CDN_CACHE_SECONDS": "60"}
    defaults = serverless_defaults(env)
    assert defaults["PUBLIC_BASE_URL"] == defaults["CORS_ORIGINS"] == "https://gjurme.vercel.app"
    assert "CDN_CACHE_SECONDS" not in defaults  # the environment wins
    assert defaults["GJURME_ENV"] == "production" and defaults["TRUST_PROXY_HEADERS"] == "true"
    # no admin token configured: a random one nobody knows keeps the admin API closed
    assert len(defaults["ADMIN_API_TOKEN"]) >= 32
    assert serverless_defaults({})["ADMIN_API_TOKEN"] != serverless_defaults({})["ADMIN_API_TOKEN"]
    assert "PUBLIC_BASE_URL" not in serverless_defaults({})  # a preview build has no domain yet


def test_the_reserve_is_for_what_the_front_page_asks_for() -> None:
    """The app's side of the list: frontend/src/test/budget.test.tsx (ADR-043)."""
    asked = ROOT / "frontend" / "src" / "test" / "frontPageRequests.json"
    assert json.loads(asked.read_text(encoding="utf-8")) == sorted(FRONT_PAGE)


def test_serverless_defaults_are_a_valid_production_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://neondb_owner:secret@ep-x.aws.neon.tech/neondb")
    for key, value in serverless_defaults(
        {"VERCEL_PROJECT_PRODUCTION_URL": "g.vercel.app"}
    ).items():
        monkeypatch.setenv(key, value)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    settings.validate_for_env()
    assert settings.is_production and settings.trust_proxy_headers
    assert settings.public_base_url == "https://g.vercel.app"
    assert (settings.db_pool_size, settings.db_max_overflow, settings.cdn_cache_seconds) == (
        1,
        3,
        1800,
    )
    assert settings.scheduler_interval_minutes == 30  # the workflow's cadence (edge_cache.py)
    # a connection for every answer computed at once, the front page's two included
    app = create_app(settings, sessionmaker(bind=create_engine(settings.database_url)))
    lanes = settings.api_max_concurrent_computations + app.state.front_cache.max_computations
    assert lanes == settings.db_pool_size + settings.db_max_overflow
    # a budget that cannot use up Neon's month: 5 GB, 100 CU-hours at 0.25 CU (ADR-043)
    budget = app.state.budget
    assert budget.enabled
    days = 31 + DAYS_SAVED
    pipeline_and_backups_gb = 1.6  # docs/DEPLOYMENT.md
    assert budget.bytes_day * days / 1024**3 + pipeline_and_backups_gb < 4.5
    assert budget.awake_plan / 3600 * 0.25 * 31 < 95


@pytest.mark.parametrize(
    ("path", "query", "expected"),
    [
        # Vercel hands over the path that was asked for, or the rewrite target: same result
        ("/api/v1/stories", f"days=3&{PATH_PARAM}=api/v1/stories", ("/api/v1/stories", "days=3")),
        ("/api/index", f"days=3&{PATH_PARAM}=api/v1/stories", ("/api/v1/stories", "days=3")),
        ("/api/index", f"{PATH_PARAM}=health", ("/health", "")),
        (
            "/api/index",
            f"{PATH_PARAM}=api/v1/search&q=k%C3%ABrkim",
            ("/api/v1/search", "q=k%C3%ABrkim"),
        ),
        # what Caddy rewrites on a server: a crawler's story link and the sitemap
        ("/api/index", f"{PATH_PARAM}=stories/42", ("/api/share/stories/42", "")),
        ("/stories/42", "", ("/api/share/stories/42", "")),
        ("/api/index", f"{PATH_PARAM}=sitemap.xml", ("/api/share/sitemap.xml", "")),
        ("/sitemap.xml", "", ("/api/share/sitemap.xml", "")),
        # a trailing slash goes: the app would redirect it to an address Vercel rewrites again
        ("/api/index", f"{PATH_PARAM}=health/&path=", ("/health", "path=")),
        ("/api/index", f"days=3&{PATH_PARAM}=api/v1/stories/", ("/api/v1/stories", "days=3")),
        ("/api/v1/stories/", "days=3", ("/api/v1/stories", "days=3")),
        ("/", "", ("/", "")),
        ("/api/index", f"{PATH_PARAM}=", ("/", "")),
        # anything else passes through untouched
        ("/api/v1/stories", "q=k%C3%ABrkim", ("/api/v1/stories", "q=k%C3%ABrkim")),
    ],
)
def test_original_path(path: str, query: str, expected: tuple[str, str]) -> None:
    assert original_path(path, query) == expected


def test_vercel_paths_rewrites_the_scope_only_when_needed() -> None:
    seen: list[dict[str, Any]] = []

    async def inner(scope: dict[str, Any], _receive: Any, _send: Any) -> None:
        seen.append(scope)

    app = VercelPaths(inner)
    target = {
        "type": "http",
        "path": "/api/index",
        "raw_path": b"/api/index",
        "query_string": f"{PATH_PARAM}=api/v1/status".encode(),
    }
    asyncio.run(app(target, None, None))
    plain = {"type": "http", "path": "/health", "raw_path": b"/health", "query_string": b""}
    asyncio.run(app(plain, None, None))
    asyncio.run(app({"type": "lifespan"}, None, None))
    assert (seen[0]["path"], seen[0]["raw_path"], seen[0]["query_string"]) == (
        "/api/v1/status",
        b"/api/v1/status",
        b"",
    )
    assert seen[1] is plain and seen[2] == {"type": "lifespan"}


# ------------------------------------------------------------------------------------------
# vercel.json
# ------------------------------------------------------------------------------------------
def _caddy_names(matcher: str) -> list[str]:
    """The User-Agent names of a named matcher in the Caddyfile."""
    match = re.search(
        rf"@{matcher} {{[^}}]*?header_regexp User-Agent \(\?i\)\(([^)]*)\)", CADDYFILE
    )
    assert match, matcher
    return match.group(1).split("|")


def _caddy_header(name: str) -> str:
    match = re.search(rf'\n\t\t\??{re.escape(name)} "([^"]*)"', CADDYFILE)
    assert match, name
    return match.group(1)


IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1"
# the browser inside Viber for Android names the app at the end
VIBERS_BROWSER = (
    "Mozilla/5.0 (Linux; Android 14; SM-A536B; wv) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Version/4.0 Chrome/139.0.7258.158 Mobile Safari/537.36 Viber/26.1.2.0"
)


@pytest.mark.parametrize(
    ("index", "matcher"), [(0, "story_search"), (1, "story_preview"), (2, "story_preview_app")]
)
def test_the_crawlers_are_the_caddyfiles(index: int, matcher: str) -> None:
    rule = VERCEL["rewrites"][index]
    [condition] = rule["has"]
    assert (condition["type"], condition["key"]) == ("header", "user-agent")
    # Vercel's routing is JavaScript regex, matched whole and without an (?i) flag: each
    # letter is a character class, so any casing of the Caddyfile's names matches.
    pattern = re.compile(condition["value"])
    names = _caddy_names(matcher)
    assert condition["value"].count("|") == len(names) - 1
    for token in names:
        for name in (token, token.upper(), token.title()):
            assert pattern.fullmatch(f"Mozilla/5.0 (compatible; {name}/1.0)"), name
    # an app's name counts only when it is not the app's built-in browser
    block = re.search(rf"@{matcher} {{([^}}]*)}}", CADDYFILE)
    assert block
    browsers_excluded = "not header_regexp User-Agent AppleWebKit" in block.group(1)
    assert browsers_excluded == (matcher == "story_preview_app") == ("missing" in rule)


SEARCH = f"{FUNCTION}?{PATH_PARAM}=api/share/search/stories/42&id=42"
PREVIEW = f"{FUNCTION}?{PATH_PARAM}=stories/42&id=42"
APP = "/app.html?kind=stories&id=42"


@pytest.mark.parametrize(
    ("user_agent", "destination"),
    [
        (
            "Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X) AppleWebKit/537.36 Chrome/139.0 Mobile "
            "Safari/537.36 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
            SEARCH,
        ),
        ("Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)", SEARCH),
        ("facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)", PREVIEW),
        # iMessage, which calls itself Safari and two crawlers
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_11_1) AppleWebKit/601.2.4 (KHTML, like "
            "Gecko) Safari/601.2.4 facebookexternalhit/1.1 Facebot Twitterbot/1.0",
            PREVIEW,
        ),
        ("WhatsApp/2.24.20.80 A", PREVIEW),
        ("Viber/22.4.0", PREVIEW),
        ("Mozilla/5.0 (compatible; ViberBot/1.0; +https://developers.viber.com)", PREVIEW),
        ("Mozilla/5.0 (compatible; Bluesky Cardyb/1.1; +mailto:support@bsky.app)", PREVIEW),
        (IPHONE, APP),
        (VIBERS_BROWSER, APP),
        ("", APP),
    ],
)
def test_who_gets_the_crawlers_page(user_agent: str, destination: str) -> None:
    assert _vercel_rewrite("/stories/42", user_agent) == destination


def test_security_headers_are_the_caddyfiles() -> None:
    every_path, html, assets = VERCEL["headers"]
    assert every_path["source"] == "/(.*)"
    for header in every_path["headers"]:
        assert header["value"] == _caddy_header(header["key"]), header["key"]
    # the API sends its own, stricter policy: the app's CSP is for every other path
    assert html["source"] == "/:path((?!api/|health).*)"
    assert html["headers"] == [
        {"key": "Content-Security-Policy", "value": _caddy_header("Content-Security-Policy")}
    ]
    assert assets["source"] == "/assets/(.*)"
    assert "immutable" in assets["headers"][0]["value"]


def test_rewrites_send_api_paths_to_the_function_and_pages_to_their_files() -> None:
    to_function = [
        r["destination"].startswith(f"{FUNCTION}?{PATH_PARAM}=") for r in VERCEL["rewrites"]
    ]
    assert to_function == [True] * 7 + [False] * 3
    assert list(VERCEL["functions"]) == ["api/index.py"]


LISTS = json.loads(site_lists.FILE.read_text(encoding="utf-8"))


def test_the_web_builds_topics_and_outlets_are_the_backends() -> None:
    assert site_lists.FILE.read_text(encoding="utf-8") == site_lists.site_lists(), (
        "run: uv run python -m gjurme.site_lists"
    )


@pytest.mark.parametrize(
    ("path", "file"),
    [
        *((path, f"{path}.html") for path in SITE_PAGES if path != "/"),
        *((f"/topics/{t['slug']}", f"/topics/{t['slug']}.html") for t in LISTS["topics"]),
        *((f"/sources/{o['slug']}", f"/sources/{o['slug']}.html") for o in LISTS["outlets"]),
        *((f"/{kind}/7", "/app.html") for kind in ("stories", "articles", "entities")),
    ],
)
def test_every_page_has_its_file(path: str, file: str) -> None:
    """The files themselves are written by the web build: frontend/src/test/seo.test.tsx."""
    assert _vercel_rewrite(path, IPHONE).partition("?")[0] == file


@pytest.mark.parametrize(
    "path",
    [
        *("/nuk-ekziston", "/about/x", "/wp-login.php", "/.env", "/assets/gone-0000.js"),
        *("/stories/abc", "/stories/0", "/stories/-1", "/stories/1/2", "/entities/x"),
        *("/topics/a/b", "/topics/..", "/sources/%2e%2e", "/_vercel/insights/script.js"),
    ],
)
def test_an_address_that_does_not_exist_is_a_404(path: str) -> None:
    """No rule claims it, for anyone: Vercel then answers 404 with the build's 404.html."""
    for user_agent in (IPHONE, "Googlebot/2.1", "WhatsApp/2.24"):
        assert _vercel_rewrite(path, user_agent) is None


# A path parameter in a rewrite's source: ":path*", or ":id(pattern)" with one level of brackets.
_PARAMETER = re.compile(r"/:(\w+)(?:(\*)|\(((?:[^()]|\([^()]*\))*)\))")


def _source_pattern(source: str) -> re.Pattern[str]:
    """A source as Vercel compiles it (@vercel/routing-utils): "/:path*" is zero or more
    segments, so "/health/:path*" matches plain "/health" too, but not "/health/"."""
    pattern, end = "", 0
    for parameter in _PARAMETER.finditer(source):
        name, repeated, custom = parameter.groups()
        pattern += re.escape(source[end : parameter.start()])
        pattern += f"(?:/(?P<{name}>[^/]+(?:/[^/]+)*))?" if repeated else f"/(?P<{name}>{custom})"
        end = parameter.end()
    return re.compile(pattern + re.escape(source[end:]))


def _vercel_rewrite(path: str, user_agent: str = "") -> str | None:
    """The address the first matching rewrite gives, None when there is none. Vercel also appends
    every path parameter that the destination's own path does not use, an empty one included
    ("&path=")."""

    def met(conditions: list[dict[str, str]]) -> list[bool]:
        return [bool(re.fullmatch(c["value"], user_agent)) for c in conditions]

    for rule in VERCEL["rewrites"]:
        match = _source_pattern(rule["source"]).fullmatch(path)
        if match and all(met(rule.get("has", []))) and not any(met(rule.get("missing", []))):
            parameters = {name: value or "" for name, value in match.groupdict().items()}
            destination: str = rule["destination"]
            in_path = destination.partition("?")[0]
            for name, value in parameters.items():
                destination = destination.replace(f":{name}*", value).replace(f":{name}", value)
            if left := {k: v for k, v in parameters.items() if f":{k}" not in in_path}:
                destination += ("&" if "?" in destination else "?") + urlencode(left)
            return destination
    return None


@pytest.mark.parametrize(
    ("path", "user_agent", "destination"),
    [
        ("/stories/42", "WhatsApp/2.24", PREVIEW),
        ("/stories/42", "Googlebot/2.1", SEARCH),
        ("/sitemap.xml", "", f"{FUNCTION}?{PATH_PARAM}=sitemap.xml"),
        ("/api/v1/status", "", f"{FUNCTION}?{PATH_PARAM}=api/v1/status&path=v1%2Fstatus"),
        ("/health/ready", "", f"{FUNCTION}?{PATH_PARAM}=health/ready&path=ready"),
        ("/health", "", f"{FUNCTION}?{PATH_PARAM}=health/&path="),
    ],
)
def test_every_api_path_is_answered_through_the_rewrites(
    path: str, user_agent: str, destination: str
) -> None:
    assert _vercel_rewrite(path, user_agent) == destination
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, gjurme_env="test", database_url="postgresql+psycopg://u:p@localhost/x"
    )
    client = TestClient(VercelPaths(create_app(settings, sessionmaker())), follow_redirects=False)
    response = client.get(destination)
    # No database here: a matched route fails on it (5xx), an unmatched path is a 404. A redirect
    # would come back through the same rewrite: /health went round in circles that way.
    assert response.status_code == 200 or response.status_code >= 500, response.headers
    if path == "/health":
        assert (response.status_code, response.json()["status"]) == (200, "ok")


@pytest.mark.parametrize("path", ["/api/v1/stories/", "/health/", "/sitemap.xml/", "/stories/42/"])
def test_an_address_ending_in_a_slash_is_the_one_without_it(path: str) -> None:
    """No function rewrite matches a slash at the end: /api/v1/stories/ was Vercel's own 404 and
    /health/ the app's page. Vercel now redirects (308) to the address without it, first. The
    Caddyfile does the same for the pages: frontend/e2e/seo.spec.ts."""
    assert VERCEL["trailingSlash"] is False
    destination = _vercel_rewrite(path.removesuffix("/"), "WhatsApp/2.24")
    assert destination and destination.startswith(FUNCTION)


def test_no_api_route_ends_in_a_slash() -> None:
    # Vercel and VercelPaths drop the slash, the app would redirect to add it: without end.
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, gjurme_env="test", database_url="postgresql+psycopg://u:p@localhost/x"
    )
    paths = create_app(settings, sessionmaker()).openapi()["paths"]
    assert "/health" in paths
    assert [path for path in paths if path.endswith("/")] == []


# ------------------------------------------------------------------------------------------
# Database settings from hosting dashboards
# ------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "url",
    ["postgres://u:p@h/db", "postgresql://u:p@h/db", "postgresql+psycopg://u:p@h/db"],
)
def test_database_url_from_a_dashboard_uses_psycopg(url: str) -> None:
    settings = Settings(_env_file=None, database_url=url)  # type: ignore[call-arg]
    assert settings.database_url == "postgresql+psycopg://u:p@h/db"


def test_the_unpooled_database_url_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    # The Neon integration on Vercel sets both; PgBouncer in transaction mode would drop the
    # session settings and the pipeline's advisory lock.
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@ep-x-pooler.neon.tech/db")
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", "postgresql://u:p@ep-x.neon.tech/db")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.database_url == "postgresql+psycopg://u:p@ep-x.neon.tech/db"


def test_the_free_paths_story_settings_default_to_the_codes() -> None:
    """The workflow repeats each STORY_* default for an unset repository variable; a default
    changed in config.py must change there too, or the free path keeps the old value."""
    from gjurme.config import Settings

    workflow = (Path(__file__).parents[3] / ".github/workflows/free-hosting.yml").read_text()
    found = dict(re.findall(r"(STORY_\w+): \$\{\{ vars\.\1 \|\| '([^']+)' \}\}", workflow))
    assert set(found) == {
        "STORY_SIMILARITY_THRESHOLD",
        "STORY_MEMBER_SIMILARITY_THRESHOLD",
        "STORY_MERGE_SIMILARITY_THRESHOLD",
        "STORY_IDF_POWER",
    }
    for name, value in found.items():
        assert float(value) == Settings.model_fields[name.lower()].default, name
