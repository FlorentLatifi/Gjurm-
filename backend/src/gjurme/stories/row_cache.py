"""The articles the CLUSTER stage read last time, so a run downloads only what changed (ADR-038).

Every run needs all articles of the last days for its IDF weights, and nearly all of them are the
ones the run before read. On a free database plan that transfer is metered. So the database
splits the window into ``CHUNK_SECONDS`` of publication time and sends one digest per chunk; the
rows follow only for chunks whose digest the cache does not hold. The digest covers every value
the stage reads, so a cached row can never be out of date: any change to an article, its names or
its story changes its chunk's digest and the chunk is sent again.

The file is a saving, never a source of truth: missing, damaged or from another version, the run
reads everything once and writes it anew.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

log = logging.getLogger(__name__)

CHUNK_SECONDS = 600
FORMAT = 1  # raise it when the fields of LoadedRow change


class LoadedRow(NamedTuple):
    """One article as the clustering query returns it."""

    id: int
    title: str
    published_at: datetime
    story_id: int | None
    duplicate_of_id: int | None
    excerpt: str | None
    people: list[str]
    places: list[str]
    orgs: list[str]


class Chunk(NamedTuple):
    digest: str
    rows: list[LoadedRow]


class RowCache:
    """The chunks of the latest load, by chunk number. Without a ``path`` it lives in memory."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.chunks: dict[int, Chunk] = {}
        if path is not None and path.is_file():
            try:
                self.chunks = _decode(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                log.warning("cluster cache unreadable, reading everything: %s", exc)

    def save(self) -> None:
        """Write the latest load. A cache that cannot be written must not fail the run."""
        if self.path is None or not self.chunks:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            partial = self.path.with_suffix(".partial")
            partial.write_text(_encode(self.chunks), encoding="utf-8")
            os.replace(partial, self.path)
        except OSError as exc:
            log.warning("cluster cache not written: %s", exc)


def _encode(chunks: dict[int, Chunk]) -> str:
    return json.dumps(
        {"format": FORMAT, "chunks": {str(n): [c.digest, c.rows] for n, c in chunks.items()}},
        ensure_ascii=False,
        default=datetime.isoformat,
    )


def _decode(data: Any) -> dict[int, Chunk]:
    if data["format"] != FORMAT:
        return {}
    chunks = {}
    for number, (digest, rows) in data["chunks"].items():
        loaded = [LoadedRow(*row) for row in rows]
        chunks[int(number)] = Chunk(
            digest,
            [r._replace(published_at=datetime.fromisoformat(str(r.published_at))) for r in loaded],
        )
    return chunks
