"""The topics and outlets the web build writes a page for (ADR-045).

The build gives each address it knows its own HTML file, with the page's title in it; an address
without one is a 404. Topics and outlets are declared here in the backend, and the web image is
built without it, so the list is a file of the frontend's. After a change to ``taxonomy.py`` or
``sources.yaml`` write it anew (a test fails until then):

    uv run python -m gjurme.site_lists
"""

from __future__ import annotations

import json
from pathlib import Path

from gjurme.sources.registry import load_registry
from gjurme.taxonomy import DESCRIPTION_SQ, TOPICS

FILE = Path(__file__).resolve().parents[3] / "frontend" / "src" / "shared" / "seo" / "lists.json"


def site_lists() -> str:
    lists = {
        "topics": [
            {"slug": t.slug, "name": t.name_sq, "description": DESCRIPTION_SQ[t.slug]}
            for t in TOPICS
        ],
        # disabled ones too: they are in the database, and so in the app
        "outlets": [{"slug": s.slug, "name": s.name} for s in load_registry().sources],
    }
    return json.dumps(lists, ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    FILE.write_text(site_lists(), encoding="utf-8")
