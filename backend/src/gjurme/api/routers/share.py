"""Story pages for crawlers, and the sitemap.

The site is a single-page app: a story's address returns the same HTML as every other story's
until its scripts run. Link-preview crawlers (Facebook, WhatsApp, Viber ...) never run them, and
search engines do so late, from a second queue, if at all. So the edge (vercel.json, Caddyfile)
sends crawlers, and only them, here for ``/stories/{id}``: the story's own title and description,
and as plain HTML what the app shows for it (ADR-025, ADR-045). Readers always get the app.

The page says nothing the app does not say: headlines, outlets, the AI summary with its label,
never article text (ADR-003). Every value is HTML-escaped. It does not send anyone on to the
app: a browser taken for a crawler would come back here without end.

The sitemap (``/sitemap.xml`` at the edge) lists the site's pages, the outlets, the topics and
the stories of the last ``SITEMAP_DAYS`` that more than one outlet covered: the pages search
engines cannot find by following links, since the feed pages with buttons, not links.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from html import escape
from typing import Annotated, Any
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Path, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from gjurme.analytics import stories as st
from gjurme.api.deps import DB, AppSettings, cached, local_today
from gjurme.config import Settings
from gjurme.taxonomy import TOPICS

share_router = APIRouter(prefix="/api/share", include_in_schema=False)

# Browsers and proxies: the address gives readers something else. No CDN keeps it (api/app.py).
HEADERS = {"Cache-Control": "public, max-age=300", "Vary": "User-Agent"}
# The page speaks the site's language: Albanian, like the headlines it shows.
SITE_TITLE = "GJURMË — shih çdo anë të lajmit"
SITE_DESCRIPTION = "Lajmet në shqip të grupuara sipas ngjarjeve, me mediat që raportuan secilën."
_TOPIC_NAMES = {t.slug: t.name_sq for t in TOPICS}
_SITE_LINKS = (
    ("/", "Lajmet kryesore"),
    ("/blindspot", "Pikat e verbra"),
    ("/topics", "Temat"),
    ("/sources", "Mediat"),
    ("/about", "Metodologjia"),
    ("/who-we-are", "Kush jemi"),
)


def _summary(story: dict[str, Any], language: str) -> str:
    # Keyword rules store a placeholder, not a summary.
    summary: str = story.get(f"summary_{language}") or ""
    return "" if summary.startswith("[headline") else summary


def _description(story: dict[str, Any]) -> str:
    # The Albanian AI summary leads when there is one (prompt v1.2+); the English one never
    # appears in an Albanian preview.
    names = [s["name"] for s in story["sources"]]
    shown = ", ".join(names[:4]) + (f" dhe {len(names) - 4} të tjera" if len(names) > 4 else "")
    count = story["source_count"]
    coverage = (
        f"{count} media e raportuan këtë lajm: {shown}." if count > 1 else f"Raportuar nga {shown}."
    )
    return f"{_summary(story, 'sq')} {coverage}".strip()


def _link(url: str, label: str, *, lang: str | None = None) -> str:
    label = escape(label)
    if lang and lang != "sq":
        label = f'<span lang="{escape(lang, quote=True)}">{label}</span>'
    if not url.startswith(("https://", "http://")):
        return label
    return f'<a href="{escape(url, quote=True)}">{label}</a>'


def _breadcrumbs(steps: list[tuple[str, str]]) -> str:
    """Where the page is in the site, for search results (schema.org)."""
    items = [
        {"@type": "ListItem", "position": i, "name": name, "item": url}
        for i, (url, name) in enumerate(steps, 1)
    ]
    data = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": items}
    # inside <script> only "<" can end the element
    body = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return f'<script type="application/ld+json">{body}</script>\n'


def _page(
    *, title: str, description: str, url: str, base: str, body: str, extra: str = "", status: int
) -> HTMLResponse:
    t, d, u, i = (escape(v, quote=True) for v in (title, description, url, f"{base}/og-image.png"))
    nav = " · ".join(_link(base + path, label) for path, label in _SITE_LINKS)
    html = f"""<!doctype html>
<html lang="sq">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{t}</title>
<meta name="description" content="{d}">
<link rel="canonical" href="{u}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="GJURMË">
<meta property="og:title" content="{t}">
<meta property="og:description" content="{d}">
<meta property="og:url" content="{u}">
<meta property="og:image" content="{i}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
{extra}</head>
<body>
<main>
{body}
</main>
<nav>{nav}</nav>
</body>
</html>
"""
    return HTMLResponse(html, status_code=status, headers=HEADERS)


def _summary_line(story: dict[str, Any]) -> str:
    """The AI summary with the label the app gives it (features/stories/pages/Story.tsx)."""
    albanian, english = _summary(story, "sq"), _summary(story, "en")
    if not (albanian or english):
        return ""
    outlets = story.get("summary_outlets")
    if story.get("summary_scope") == "story" and outlets:
        of = "raportimit të 1 medias" if outlets == 1 else f"raportimeve të {outlets} mediave"
        label = f"(përmbledhje nga AI e {of}; mund të ketë gabime, lexoni burimet më poshtë)"
    else:
        label = "(përmbledhje nga AI)" if albanian else "(përmbledhje nga AI, në anglisht)"
    lang = "sq" if albanian else "en"
    return f'<p><span lang="{lang}">{escape(albanian or english)}</span> {label}</p>\n'


def _story_body(story: dict[str, Any], base: str, tz: ZoneInfo) -> str:
    def when(at: datetime) -> str:
        return f'<time datetime="{at.isoformat()}">{at.astimezone(tz):%d.%m.%Y %H:%M}</time>'

    def outlet(slug: str, name: str) -> str:
        return _link(f"{base}/sources/{slug}", name)

    articles = story["articles"]
    media = story["source_count"]
    first = next((a for a in articles if a["is_first"]), None)
    if first:
        by = outlet(first["source_slug"], first["source_name"])
        reported = f"Raportuar së pari nga {by}, {when(first['published_at'])}"
    else:
        reported = (
            f"Raportuar së pari {when(story['first_published_at'])}"
            " (nuk dihet cila media ishte e para)"
        )
    count = f"{media} media" if media != 1 else "1 medium"
    reports = "\n".join(
        f"<li>{outlet(a['source_slug'], a['source_name'])}: "
        f"{_link(a['url'], a['title'], lang=a['language'])}, {when(a['published_at'])}</li>"
        for a in articles
    )
    tags = [
        _link(f"{base}/topics/{t['slug']}", _TOPIC_NAMES.get(t["slug"], t["name_en"]))
        for t in story["topics"]
        if t["slug"] != "other"  # says nothing about the story, and the app leaves it out too
    ] + [_link(f"{base}/entities/{e['id']}", e["name"]) for e in story["entities"]]
    related = "\n".join(
        "<li>" + _link(f"{base}/stories/{r['id']}", r["title"], lang=r["language"]) + "</li>"
        for r in story["related"]
    )
    lang = escape(story.get("language") or "sq", quote=True)
    return (
        f'<article>\n<h1 lang="{lang}">{escape(story["title"])}</h1>\n'
        + _summary_line(story)
        + f"<p>{reported}. {count}.</p>\n<h2>Kush e raportoi</h2>\n<ul>\n{reports}\n</ul>\n"
        + (f"<h2>Etiketat</h2>\n<p>{', '.join(tags)}</p>\n" if tags else "")
        + (f"<h2>Lajme të ngjashme</h2>\n<ul>\n{related}\n</ul>\n" if related else "")
        + "</article>"
    )


def _story_page(
    request: Request, db: Session, settings: Settings, story_id: int, search_engine: bool = False
) -> HTMLResponse:
    base = settings.public_base_url.rstrip("/")
    # the app's own answer, so that one computation serves a reader and the crawlers
    key = f"/api/v1/stories/{story_id}?"
    story = cached(
        request, lambda: st.story_detail(db, story_id), key=key, search_engine=search_engine
    )
    if story is None:
        return _page(
            title=SITE_TITLE,
            description=SITE_DESCRIPTION,
            url=f"{base}/",
            base=base,
            body="<h1>Lajmi nuk u gjet</h1>",
            extra='<meta name="robots" content="noindex">\n',
            status=404,
        )
    # a merged story's address names the story it joined
    url = f"{base}/stories/{story['id']}"
    steps = [(f"{base}/", "GJURMË")]
    topic = _TOPIC_NAMES.get(story.get("topic_slug") or "")
    if topic and story["topic_slug"] != "other":
        steps.append((f"{base}/topics/{story['topic_slug']}", topic))
    return _page(
        title=f"{story['title']} · GJURMË",
        description=_description(story),
        url=url,
        base=base,
        body=_story_body(story, base, ZoneInfo(settings.timezone)),
        extra=_breadcrumbs([*steps, (url, story["title"])]),
        status=200,
    )


StoryId = Annotated[int, Path(ge=1)]


@share_router.get("/stories/{story_id}", response_class=HTMLResponse)
def story_preview(
    request: Request, db: DB, settings: AppSettings, story_id: StoryId
) -> HTMLResponse:
    """For link previews: someone is sharing the story now."""
    return _story_page(request, db, settings, story_id)


@share_router.get("/search/stories/{story_id}", response_class=HTMLResponse)
def story_for_search_engines(
    request: Request, db: DB, settings: AppSettings, story_id: StoryId
) -> HTMLResponse:
    """The same page; when the readers' budget runs low, search engines come back later."""
    return _story_page(request, db, settings, story_id, search_engine=True)


SITEMAP_DAYS = 90
SITEMAP_MAX_STORIES = 45_000  # the protocol allows 50,000 URLs per file
SITEMAP_TTL_SECONDS = 3600
# The app's own pages (the router's static routes; per-item pages are listed from the data).
SITE_PAGES = (
    "/",
    "/blindspot",
    "/dashboard",
    "/trends",
    "/topics",
    "/entities",
    "/sources",
    "/articles",
    "/about",
    "/who-we-are",
    "/privacy",
)


@share_router.get("/sitemap.xml")
def sitemap(request: Request, db: DB, settings: AppSettings) -> Response:
    xml = cached(request, lambda: _sitemap(db, settings), ttl=SITEMAP_TTL_SECONDS)
    return Response(
        xml,
        media_type="application/xml",
        headers={"Cache-Control": f"public, max-age={SITEMAP_TTL_SECONDS}"},
    )


def _sitemap(db: Session, settings: Settings) -> str:
    base = settings.public_base_url.rstrip("/")
    since = local_today(settings) - timedelta(days=SITEMAP_DAYS)
    urls: list[tuple[str, str | None]] = [(path, None) for path in SITE_PAGES]
    stories = db.execute(
        text("""
        SELECT a.story_id, max(a.published_at) AS last_at
        FROM core.articles a JOIN core.stories st ON st.id = a.story_id
        WHERE st.published_date >= :since AND a.published_date >= :since AND NOT a.is_hidden
        GROUP BY a.story_id HAVING count(DISTINCT a.source_id) >= 2
        ORDER BY last_at DESC LIMIT :limit
    """),
        {"since": since, "limit": SITEMAP_MAX_STORIES},
    )
    urls += [(f"/stories/{r.story_id}", r.last_at.date().isoformat()) for r in stories]
    sources = db.scalars(
        text("""
        SELECT slug FROM core.sources s
        WHERE s.is_active OR EXISTS (SELECT 1 FROM core.articles a WHERE a.source_id = s.id)
        ORDER BY slug
    """)
    )
    urls += [(f"/sources/{slug}", None) for slug in sources]
    topics = db.scalars(text("SELECT slug FROM core.topics ORDER BY sort_order, slug"))
    urls += [(f"/topics/{slug}", None) for slug in topics]
    entries = "\n".join(
        f"  <url><loc>{xml_escape(base + path)}</loc>"
        + (f"<lastmod>{lastmod}</lastmod>" if lastmod else "")
        + "</url>"
        for path, lastmod in urls
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}\n</urlset>\n"
    )
