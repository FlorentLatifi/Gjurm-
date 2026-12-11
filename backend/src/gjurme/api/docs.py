"""The interactive API docs (Swagger UI, ReDoc) with pinned, integrity-checked assets.

FastAPI's own docs pages load ``swagger-ui-dist@5`` and ``redoc@2`` from jsDelivr: whatever
release those tags point to at the moment, with no integrity check. The pages are served from the
site's own origin, where the app keeps each reader's reading history (localStorage), so a
malicious release of either package would run with access to it. Here the versions are exact and
the browser refuses a file whose SHA-384 differs.

Upgrading: change a version, then recompute its hashes from the npm tarball (jsDelivr serves
npm's files byte for byte), e.g.::

    npm pack swagger-ui-dist@<version> && tar xzf swagger-ui-dist-<version>.tgz
    openssl dgst -sha384 -binary package/swagger-ui-bundle.js | base64 -w0
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse

SWAGGER_UI = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0"
REDOC = "https://cdn.jsdelivr.net/npm/redoc@2.5.4"
SWAGGER_JS = f"{SWAGGER_UI}/swagger-ui-bundle.js"
SWAGGER_CSS = f"{SWAGGER_UI}/swagger-ui.css"
REDOC_JS = f"{REDOC}/bundles/redoc.standalone.js"
INTEGRITY = {
    SWAGGER_JS: "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+",
    SWAGGER_CSS: "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc",
    REDOC_JS: "sha384-w447zOpYfw/1Tv/5AK9NfHTlQIqE3RVR6KY62jCyy9zNDgO64cMwGGP1Fj0zJVf5",
}


def with_integrity(html: str) -> str:
    """``html`` with an ``integrity`` attribute on every pinned asset it loads."""
    for url, digest in INTEGRITY.items():
        html = html.replace(f'"{url}"', f'"{url}" integrity="{digest}" crossorigin="anonymous"')
    return html


def add_docs(app: FastAPI, *, openapi_url: str, docs_url: str, redoc_url: str) -> None:
    @app.get(docs_url, include_in_schema=False)
    def swagger_ui() -> HTMLResponse:
        page = get_swagger_ui_html(
            openapi_url=openapi_url,
            title=f"{app.title} - Swagger UI",
            swagger_js_url=SWAGGER_JS,
            swagger_css_url=SWAGGER_CSS,
        )
        return HTMLResponse(with_integrity(bytes(page.body).decode()))

    @app.get(redoc_url, include_in_schema=False)
    def redoc() -> HTMLResponse:
        page = get_redoc_html(
            openapi_url=openapi_url,
            title=f"{app.title} - ReDoc",
            redoc_js_url=REDOC_JS,
            with_google_fonts=False,  # the docs CSP does not allow them
        )
        return HTMLResponse(with_integrity(bytes(page.body).decode()))
