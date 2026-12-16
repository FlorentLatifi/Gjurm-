"""The MCP server through the official client: in-process, and over stdio as Claude Code runs it."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import anyio
import httpx
import pytest

pytest.importorskip("mcp")

from mcp import Client, StdioServerParameters

from gjurme.mcp_server import PublicAPI, build_server
from tests.unit.test_mcp_tools import STORY

ROUTES: dict[str, Any] = {
    "/api/v1/stories": {"items": [STORY], "total": 1},
    "/api/v1/stories/7": STORY,
}


def _api() -> PublicAPI:
    def handler(request: httpx.Request) -> httpx.Response:
        body = ROUTES.get(request.url.path)
        return httpx.Response(200, json=body) if body else httpx.Response(404, json={})

    return PublicAPI("https://site.example", httpx.Client(transport=httpx.MockTransport(handler)))


def test_tools_are_listed_read_only_with_their_schemas() -> None:
    async def run() -> None:
        async with Client(build_server(_api())) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert set(tools) == {
                "search_stories",
                "get_story",
                "get_blindspots",
                "get_outlet_profile",
            }
            for t in tools.values():
                assert t.annotations is not None and t.annotations.read_only_hint is True
                assert t.description
            props = tools["search_stories"].input_schema["properties"]
            assert props["country"]["anyOf"][0]["enum"] == ["XK", "AL", "MK"]
            assert props["days"]["maximum"] == 90

    anyio.run(run)


def test_a_call_returns_structured_content_and_errors_are_tool_errors() -> None:
    async def run() -> None:
        async with Client(build_server(_api())) as client:
            found = await client.call_tool("search_stories", {"query": "buxheti"})
            assert not found.is_error
            assert found.structured_content["stories"][0]["story_id"] == 7
            story = await client.call_tool("get_story", {"story_id": 7})
            assert list(story.structured_content["headlines_by_country"]) == ["Kosovo", "Albania"]
            missing = await client.call_tool("get_story", {"story_id": 99})
            assert missing.is_error and "no story 99" in missing.content[0].text

    anyio.run(run)


class _FakeSite(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = ROUTES.get(self.path.split("?")[0])
        data = json.dumps(body if body is not None else {"detail": "not found"}).encode()
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def fake_site() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeSite)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_over_stdio_as_claude_code_starts_it(fake_site: str) -> None:
    """``gjurme-mcp`` as a subprocess: the command ``claude mcp add`` registers."""
    command = shutil.which("gjurme-mcp", path=os.path.dirname(sys.executable))
    assert command, "the gjurme-mcp script is installed with the package"
    env = {
        **os.environ,
        "GJURME_API_URL": fake_site,
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
    }
    params = StdioServerParameters(command=command, env=env)

    async def run() -> None:
        async with Client(params, read_timeout_seconds=30) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            assert "get_story" in names
            result = await client.call_tool("get_story", {"story_id": 7})
            assert not result.is_error
            assert result.structured_content["first_reported_by"] == "KOHA"

    anyio.run(run)
