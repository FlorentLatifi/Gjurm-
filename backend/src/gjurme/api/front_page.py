"""The front page's answers: made once per pipeline run, for every instance (ADR-044).

Most readers only open the front page, and the CDN answers most of them. When its copy has
expired, a function instance is asked, and on a quiet site that instance is often a new one that
remembers nothing: it had to ask the database, which had gone back to sleep, and waking it costs
5 minutes of the readers' budget (ADR-043). So a run asks for the front page as it ends
(``gjurme refresh-front-page``), while the database is still awake, and the answers are kept
where every instance finds them: in Vercel's Runtime Cache.

* **An answer is good until the next run starts** (``copy_ttl``). From then on the run may end at
  any moment and the database is awake anyway, so an instance looks again after a minute.
* **The shared cache is a help, never a need.** Without it (your own server, a preview without
  the client, the free allowance used up, an outage) each instance keeps its own copy, as before.
  It gets ``WAIT_SECONDS`` to answer; one that is slower or fails is left alone for a minute.
* **It holds only public answers**, under this deployment's name: another version of the code
  may shape them differently.
"""

from __future__ import annotations

import importlib
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from fastapi.encoders import jsonable_encoder

from gjurme.api.budget import FRONT_PAGE, BudgetSpent, ReaderBudget
from gjurme.api.edge_cache import LOOK_AGAIN
from gjurme.api.security import Overloaded, TTLCache

log = logging.getLogger(__name__)

WAIT_SECONDS = 0.7
PAUSE_SECONDS = 60.0  # after the shared cache was slow or failed
ASK_AGAIN_SECONDS = 30.0  # after it had no copy: a flood must not use up its free reads
STATUS_KEY = "/api/v1/status?"
COPY_HEADER = "X-Front-Page"  # when the answer was made, and where this one came from


@dataclass(frozen=True, slots=True)
class Copy:
    value: Any
    made: float  # unix time
    source: str  # "database", "memory" or "shared": where this request found it

    def header(self) -> str:
        return f"made={self.made:.0f}; from={self.source}"


def vercel_cache() -> Any:
    """Vercel's Runtime Cache for the request being served, None anywhere else."""
    try:
        context = importlib.import_module("vercel.cache.context")
    except ImportError:
        return None
    return context.get_context().cache


def _delete(name: str, cache: Any) -> None:
    cache.delete(name)


class SharedCopies:
    """What the instances of one deployment share. Never raises and never waits long."""

    def __init__(self, deployment: str, client: Callable[[], Any] = vercel_cache) -> None:
        self._prefix = f"gjurme-{deployment}-"
        self._client = client if deployment else lambda: None
        self._pool = ThreadPoolExecutor(max_workers=len(FRONT_PAGE), thread_name_prefix="shared")
        self._paused_until = 0.0

    def get(self, key: str) -> dict[str, Any] | None:
        found = self._call(lambda cache: cache.get(self._name(key)))
        return found if isinstance(found, dict) else None

    def put(self, key: str, copy: dict[str, Any], ttl: int) -> None:
        self._call(lambda cache: cache.set(self._name(key), copy, {"ttl": ttl}))

    def clear(self) -> None:
        for name in map(self._name, FRONT_PAGE):
            self._call(partial(_delete, name))

    def _name(self, key: str) -> str:
        return self._prefix + "".join(c if c.isalnum() else "-" for c in key)

    def _call(self, work: Callable[[Any], Any]) -> Any:
        if time.monotonic() < self._paused_until:
            return None
        cache = self._client()
        if cache is None:
            return None
        # The client waits up to 30 s for an answer; a reader should not.
        try:
            return self._pool.submit(work, cache).result(timeout=WAIT_SECONDS)
        except Exception as exc:
            self._paused_until = time.monotonic() + PAUSE_SECONDS
            log.warning("shared cache unavailable", extra={"error": repr(exc)[:200]})
            return None


class FrontPage:
    """Answers from this instance's memory, then from the shared copy, then from the database."""

    def __init__(self, cache: TTLCache, budget: ReaderBudget, shared: SharedCopies) -> None:
        self._cache = cache
        self._budget = budget
        self._shared = shared
        self._asked: dict[str, float] = {}  # when the shared cache last had no copy
        # whoever comes while the first one asks for the same answer waits for it
        self._asking = {key: threading.Lock() for key in FRONT_PAGE}

    def answer(self, key: str, compute: Callable[[], Any]) -> Copy:
        """``compute`` asks and charges the budget. An answer made before the budget ran out
        beats none."""
        self._load(key)
        if key != STATUS_KEY:
            self._budget.learn()
        made: list[Copy] = []

        def make() -> Copy:
            made.append(Copy(compute(), time.time(), "database"))
            return replace(made[0], source="memory")

        copy: Copy = self._cache.get_or_set(
            key,
            make,
            lambda: max(self._budget.copy_ttl(), self._cache.ttl),
            stale_on=(BudgetSpent, Overloaded),
        )
        if not made:
            return copy
        self._share(key, made[0])
        return made[0]

    def clear(self) -> None:
        self._cache.clear()
        self._shared.clear()

    def _load(self, key: str) -> None:
        if self._cache.has(key):
            return
        with self._asking[key]:
            if self._cache.has(key):
                return
            now = time.monotonic()
            if now - self._asked.get(key, -ASK_AGAIN_SECONDS) < ASK_AGAIN_SECONDS:
                return
            self._asked[key] = now
            found = self._shared.get(key)
            if found is None:
                return
            try:
                left = float(found["until"]) - time.time()
                copy = Copy(found["value"], float(found["made"]), "shared")
                state = str(found["budget"])
            except (KeyError, TypeError, ValueError):
                return
            if left > 0:
                self._budget.learn(state)
                self._cache.put(key, copy, left)

    def _share(self, key: str, copy: Copy) -> None:
        ttl, state = self._budget.copy_ttl(), self._budget.header()
        if state is None or ttl <= LOOK_AGAIN.total_seconds():
            return  # the account cannot be read; or a run is under way, and a newer answer near
        body = {
            "value": jsonable_encoder(copy.value),
            "made": copy.made,
            "until": copy.made + ttl,
            "budget": state,
        }
        self._shared.put(key, body, ttl)
