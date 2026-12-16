"""GJURMË as a read-only MCP server (``gjurme-mcp``, stdio).

An AI client (Claude Code, Claude Desktop, any MCP client) can ask GJURMË how Albanian-language
outlets covered a story: which outlets, from which country and perspective, who reported first,
each outlet's own headline. Four tools, all read-only:

* ``search_stories`` — stories matching a query in the last days, with their coverage split;
* ``get_story`` — one story's headlines per outlet, grouped by the outlet's country;
* ``get_blindspots`` — stories one side, or one country's outlets, barely covered;
* ``get_outlet_profile`` — an outlet's ratings and their basis, ownership and coverage.

It reads only the **public API** (``GJURME_API_URL``, default the live site), through the
site's CDN, with no database credentials: it can see nothing a reader cannot, and a request
that the CDN holds does not wake the database. Every answer carries links to the originals
and to the story page. Needs the ``mcp`` extra: ``pip install "gjurme[mcp]"``.
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from typing import TYPE_CHECKING, Annotated, Any, Literal

import httpx
from pydantic import Field

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

DEFAULT_API = "https://gjurm.vercel.app"
COUNTRIES = {"XK": "Kosovo", "AL": "Albania", "MK": "North Macedonia"}
USER_AGENT = "gjurme-mcp/1.0 (+https://github.com/FlorentLatifi/Gjurm-)"

INSTRUCTIONS = """GJURMË groups Albanian-language news from Kosovo (XK), Albania (AL) and North \
Macedonia (MK) into stories: the articles of different outlets that report the same event. \
To answer how outlets covered something, call search_stories, then get_story with a story \
id: its headlines are grouped by the outlet's country, with each outlet's perspective rating. \
search_stories matches its query as one phrase inside the headlines (case and diacritics \
ignored), so use one distinctive word as Albanian headlines spell it, or its stem for \
inflected names ("Kurt" finds Kurti, Kurtin, Kurtit; "Bruksel" finds Brukseli, Brukselit); \
try another word if nothing comes back. \
Ratings are editorial (see get_outlet_profile for their basis); topics, tone and names are \
machine-generated and can be wrong. Quote headlines as headlines and link the originals."""


class GjurmeError(RuntimeError):
    """An answer the API could not give (unknown id or slug, a bad query, the site unreachable)."""


class PublicAPI:
    """GET-only client for the public API; one instance per server."""

    def __init__(self, base_url: str | None = None, client: httpx.Client | None = None) -> None:
        self.base = (base_url or os.environ.get("GJURME_API_URL") or DEFAULT_API).rstrip("/")
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(20.0, connect=10.0), follow_redirects=False
        )

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            resp = self._client.get(
                f"{self.base}/api/v1{path}",
                params=clean,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
        except httpx.TimeoutException as exc:
            raise GjurmeError(f"GJURMË did not answer in time ({self.base})") from exc
        except httpx.HTTPError as exc:
            raise GjurmeError(f"GJURMË could not be reached ({type(exc).__name__})") from exc
        if resp.status_code == 404:
            raise GjurmeError("not found")
        if resp.status_code == 422:
            raise GjurmeError(f"the API rejected the query: {_detail(resp)}")
        if resp.status_code >= 400:
            raise GjurmeError(f"the API answered HTTP {resp.status_code}")
        return resp.json()

    def page_url(self, path: str) -> str:
        return f"{self.base}{path}"


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200]
    detail = body.get("detail") if isinstance(body, dict) else body
    return str(detail)[:300]


# ------------------------------------------------------------------------------------------------
# Shaping the API's answers for a model: small, with names spelled out and links kept
# ------------------------------------------------------------------------------------------------
def _story_brief(api: PublicAPI, s: dict[str, Any]) -> dict[str, Any]:
    cov = s.get("coverage") or {}
    return {
        "story_id": s["id"],
        "headline": s.get("title"),
        "summary": _summary(s),
        "topic": s.get("topic_name"),
        "outlets": s.get("source_count"),
        "articles": s.get("article_count"),
        "first_published_at": s.get("first_published_at"),
        "last_published_at": s.get("last_published_at"),
        "first_reported_by": s.get("first_source_name"),
        "outlets_by_country": cov.get("region") or {},
        "outlets_by_perspective": cov.get("bias") or {},
        "tone_of_articles": s.get("tone") or {},
        "blindspots": [_blindspot_text(b) for b in s.get("blindspots") or []],
        "story_page": api.page_url(f"/stories/{s['id']}"),
    }


def _summary(s: dict[str, Any]) -> str | None:
    text = s.get("summary_en")
    if not text or str(text).startswith("[headline"):
        return None  # no model summary: the headline is all there is
    scope = s.get("summary_scope")
    outlets = s.get("summary_outlets")
    if scope == "story" and outlets:
        return f"{text} (machine summary of {outlets} outlets' reports)"
    return f"{text} (machine summary of one article)"


def _blindspot_text(b: dict[str, Any]) -> str:
    if b.get("kind") == "region":
        country = COUNTRIES.get(b.get("missing", ""), b.get("missing"))
        return f"no outlet based in {country} covered it"
    side = b.get("side") or b.get("missing")
    return f"barely covered by {side}-leaning outlets" if side else str(b)


# ------------------------------------------------------------------------------------------------
# The tools (plain functions, so they can be tested without a client)
# ------------------------------------------------------------------------------------------------
def search_stories(
    api: PublicAPI,
    query: str,
    days: int = 7,
    country: str | None = None,
    topic: str | None = None,
    min_outlets: int = 2,
    limit: int = 10,
) -> dict[str, Any]:
    if len(query.strip()) < 2:
        raise GjurmeError("query needs at least 2 characters")
    data = api.get(
        "/stories",
        {
            "q": query.strip(),
            "days": days,
            "country": country,
            "topic": topic,
            "min_sources": min_outlets,
            "sort": "top",
            "page_size": limit,
        },
    )
    stories = [_story_brief(api, s) for s in data.get("items", [])]
    return {
        "query": query,
        "days": days,
        "matching_stories": data.get("total", len(stories)),
        "stories": stories,
        "note": (
            "Most covered first. outlets_by_country counts outlets per country "
            "(XK Kosovo, AL Albania, MK North Macedonia). Call get_story for the headlines."
        ),
    }


def get_story(api: PublicAPI, story_id: int) -> dict[str, Any]:
    try:
        s = api.get(f"/stories/{story_id}")
    except GjurmeError as exc:
        if str(exc) == "not found":
            raise GjurmeError(
                f"no story {story_id} (stories older than 90 days are not listed)"
            ) from exc
        raise
    by_country: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in sorted(s.get("articles") or [], key=lambda a: a.get("published_at") or ""):
        country = a.get("source_country") or "?"
        by_country[COUNTRIES.get(country, country)].append(
            {
                "outlet": a.get("source_name"),
                "perspective": a.get("source_bias"),
                "factuality": a.get("source_factuality"),
                "ownership": a.get("source_ownership"),
                "headline": a.get("title"),
                "published_at": a.get("published_at"),
                "tone": a.get("sentiment_label"),
                "reported_first": bool(a.get("is_first")),
                "url": a.get("url"),
            }
        )
    out = _story_brief(api, s)
    out["headlines_by_country"] = dict(by_country)
    out["names"] = [e.get("name") for e in (s.get("entities") or [])[:12]]
    out["related_stories"] = [
        {"story_id": r.get("id"), "headline": r.get("title")} for r in (s.get("related") or [])[:5]
    ]
    out["note"] = (
        "Perspective and factuality are GJURMË's editorial ratings of the outlet, not of the "
        "article; tone and names are machine-generated."
    )
    return out


def get_blindspots(
    api: PublicAPI,
    kind: Literal["perspective", "region"] | None = None,
    days: int = 7,
    limit: int = 10,
) -> dict[str, Any]:
    data = api.get("/stories/blindspots", {"kind": kind, "days": days, "limit": limit})
    return {
        "days": days,
        "kind": kind or "both",
        "method": data.get("method"),
        "stories": [_story_brief(api, s) for s in data.get("items", [])],
    }


def get_outlet_profile(api: PublicAPI, slug: str, days: int = 30) -> dict[str, Any]:
    try:
        p = api.get(f"/sources/{slug.strip().lower()}", {"days": days})
    except GjurmeError as exc:
        if str(exc) != "not found":
            raise
        known = api.get("/sources")
        items = known["items"] if isinstance(known, dict) else known
        slugs = sorted(s["slug"] for s in items)
        raise GjurmeError(f"no outlet {slug!r}; known slugs: {', '.join(slugs)}") from exc
    return {
        "outlet": p.get("name"),
        "slug": p.get("slug"),
        "country": COUNTRIES.get(p.get("country", ""), p.get("country")),
        "homepage": p.get("homepage_url"),
        "collected": bool(p.get("is_active")),
        "perspective": p.get("bias"),
        "factuality": p.get("factuality"),
        "ownership": p.get("ownership"),
        "owner": p.get("owner"),
        "ratings_basis": p.get("ratings_note"),
        "window": p.get("range"),
        "articles": p.get("articles"),
        "stories": p.get("stories"),
        "first_reports": p.get("first_reports"),
        "exclusives": p.get("exclusives"),
        "share_of_all_stories": p.get("coverage_share"),
        "top_topics": [t.get("name_en") for t in (p.get("top_topics") or [])[:5]],
        "most_overlapping_outlets": [o.get("name") for o in (p.get("overlap") or [])[:5]],
        "outlet_page": api.page_url(f"/sources/{p.get('slug')}"),
    }


# ------------------------------------------------------------------------------------------------
# The server
# ------------------------------------------------------------------------------------------------
def build_server(api: PublicAPI | None = None) -> MCPServer[Any]:
    """The MCP server with the four tools (``mcp`` imported here: it is an optional extra)."""
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    from gjurme import __version__

    # stdout is the protocol; stderr would get a line per request from httpx: keep it quiet
    logging.getLogger("httpx").setLevel(logging.WARNING)
    client = api or PublicAPI()
    server: MCPServer[Any] = MCPServer(
        name="gjurme",
        title="GJURMË",
        description="How Albanian-language outlets in Kosovo, Albania and North Macedonia cover "
        "each story (read-only)",
        instructions=INSTRUCTIONS,
        website_url=client.base,
        version=__version__,
        log_level="WARNING",
    )
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=True, idempotentHint=True)

    def call(fn: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            result: dict[str, Any] = fn(client, *args, **kwargs)
        except GjurmeError as exc:
            raise ToolError(str(exc)) from exc
        return result

    @server.tool(name="search_stories", title="Search stories", annotations=read_only)
    def search_stories_tool(
        query: Annotated[
            str,
            Field(
                description="One word or phrase as headlines spell it, matched inside the "
                "headline (case and diacritics ignored), e.g. 'Rama', 'buxhet', 'Bruksel'"
            ),
        ],
        days: Annotated[int, Field(ge=1, le=90, description="Look back this many days")] = 7,
        country: Annotated[
            Literal["XK", "AL", "MK"] | None,
            Field(description="Only stories an outlet from this country covered"),
        ] = None,
        topic: Annotated[
            str | None, Field(description="Topic slug, e.g. politics, kosovo_serbia, economy")
        ] = None,
        min_outlets: Annotated[int, Field(ge=1, le=20, description="Covered by at least")] = 2,
        limit: Annotated[int, Field(ge=1, le=25)] = 10,
    ) -> dict[str, Any]:
        """Find stories (one event, reported by several outlets) matching a query: each with the
        number of outlets per country and per perspective, who reported first, and an id for
        get_story."""
        return call(search_stories, query, days, country, topic, min_outlets, limit)

    @server.tool(name="get_story", title="Get a story", annotations=read_only)
    def get_story_tool(story_id: Annotated[int, Field(ge=1)]) -> dict[str, Any]:
        """One story: every outlet's headline, grouped by the outlet's country (Kosovo, Albania,
        North Macedonia), with the outlet's perspective rating, time, tone and a link."""
        return call(get_story, story_id)

    @server.tool(name="get_blindspots", title="Get blindspots", annotations=read_only)
    def get_blindspots_tool(
        kind: Annotated[
            Literal["perspective", "region"] | None,
            Field(
                description="perspective: one side barely covered it; region: a country's "
                "own outlets did not"
            ),
        ] = None,
        days: Annotated[int, Field(ge=1, le=90)] = 7,
        limit: Annotated[int, Field(ge=1, le=30)] = 10,
    ) -> dict[str, Any]:
        """Stories that left- or right-leaning outlets barely covered, or that the outlets of
        the country they are about did not report."""
        return call(get_blindspots, kind, days, limit)

    @server.tool(name="get_outlet_profile", title="Get an outlet's profile", annotations=read_only)
    def get_outlet_profile_tool(
        slug: Annotated[str, Field(description="Outlet slug, e.g. koha, telegrafi, a2news")],
        days: Annotated[int, Field(ge=1, le=90)] = 30,
    ) -> dict[str, Any]:
        """An outlet's perspective and factuality ratings with their basis, its owner, and how
        much of the news it covers and reports first."""
        return call(get_outlet_profile, slug, days)

    return server


def main() -> None:
    """``gjurme-mcp``: serve over stdio (for ``claude mcp add``)."""
    try:
        server = build_server()
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise SystemExit('gjurme-mcp needs the mcp extra: pip install "gjurme[mcp]"') from exc
    server.run("stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
