"""The API's response cache: TTL, single-flight and a bound on concurrent computations."""

from __future__ import annotations

import threading
import time

import pytest

from gjurme.api.security import STALE_SECONDS, Overloaded, TTLCache


def test_hits_until_the_ttl_expires() -> None:
    cache = TTLCache(0.05)
    calls: list[int] = []
    assert cache.get_or_set("k", lambda: calls.append(1) or "v") == "v"
    assert cache.get_or_set("k", lambda: calls.append(1) or "w") == "v"
    time.sleep(0.06)
    assert cache.get_or_set("k", lambda: calls.append(1) or "w") == "w"
    assert len(calls) == 2


def test_concurrent_misses_on_one_key_compute_once() -> None:
    cache = TTLCache(60)
    calls: list[int] = []
    results: list[str] = []

    def slow() -> str:
        calls.append(1)
        time.sleep(0.1)
        return "v"

    threads = [
        threading.Thread(target=lambda: results.append(cache.get_or_set("k", slow)))
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1 and results == ["v"] * 8


def test_without_a_ttl_identical_requests_still_share_one_computation() -> None:
    cache = TTLCache(0)
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def slow() -> str:
        calls.append(1)
        started.set()
        release.wait(1)
        return "v"

    leader = threading.Thread(target=cache.get_or_set, args=("k", slow))
    leader.start()
    started.wait(1)
    follower: list[str] = []
    t = threading.Thread(target=lambda: follower.append(cache.get_or_set("k", slow)))
    t.start()
    release.set()
    leader.join()
    t.join()
    assert follower == ["v"] and len(calls) == 1
    assert cache.get_or_set("k", lambda: "fresh") == "fresh"  # nothing was stored


def test_errors_reach_every_waiting_request_and_are_not_cached() -> None:
    cache = TTLCache(60)
    started = threading.Event()

    def failing() -> str:
        started.set()
        time.sleep(0.05)
        raise ValueError("db down")

    errors: list[BaseException] = []

    def call() -> None:
        try:
            cache.get_or_set("k", failing)
        except ValueError as exc:
            errors.append(exc)

    first = threading.Thread(target=call)
    first.start()
    started.wait(1)
    second = threading.Thread(target=call)
    second.start()
    first.join()
    second.join()
    assert len(errors) == 2
    assert cache.get_or_set("k", lambda: "ok") == "ok"


def test_an_expired_value_stands_in_for_a_named_error_but_not_for_long(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr("gjurme.api.security.time.monotonic", lambda: now[0])
    cache = TTLCache(60)

    def refused() -> str:
        raise PermissionError

    def ask(key: str = "k") -> object:
        return cache.get_or_set(key, refused, stale_on=(PermissionError,))

    cache.get_or_set("k", lambda: "v")
    now[0] += 61
    assert ask() == "v"
    with pytest.raises(PermissionError):  # only what the caller names
        cache.get_or_set("k", refused)
    with pytest.raises(PermissionError):  # nothing to show
        ask("other")
    now[0] += STALE_SECONDS
    with pytest.raises(PermissionError):  # too old: an article may have been taken down since
        ask()


def test_the_lifetime_can_be_decided_after_the_computation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr("gjurme.api.security.time.monotonic", lambda: now[0])
    cache = TTLCache(60)
    known: list[float] = []
    assert cache.get_or_set("k", lambda: known.append(600) or "v", lambda: known[0]) == "v"
    now[0] += 599
    assert cache.get_or_set("k", lambda: "w", lambda: known[0]) == "v"
    now[0] += 2
    assert cache.get_or_set("k", lambda: "w", lambda: known[0]) == "w"


def test_too_many_computations_at_once_overload() -> None:
    cache = TTLCache(60, max_computations=1, wait_seconds=0.05)
    hold = threading.Event()
    started = threading.Event()

    def slow() -> str:
        started.set()
        hold.wait(1)
        return "v"

    t = threading.Thread(target=cache.get_or_set, args=("a", slow))
    t.start()
    started.wait(1)
    with pytest.raises(Overloaded):  # a different key: no free slot within wait_seconds
        cache.get_or_set("b", lambda: "w")
    hold.set()
    t.join()
    assert cache.get_or_set("b", lambda: "w") == "w"  # free again


def test_ipv6_clients_are_limited_per_64() -> None:
    from gjurme.api.security import rate_key

    assert (
        rate_key("2a02:2f0e:1:2:aaaa::1")
        == rate_key("2a02:2f0e:1:2:bbbb::9")
        == ("2a02:2f0e:1:2::/64")
    )
    assert rate_key("2a02:2f0e:1:3::1") != rate_key("2a02:2f0e:1:2::1")
    assert rate_key("203.0.113.7") == "203.0.113.7"
    assert rate_key("::ffff:203.0.113.7") == "203.0.113.7"
    assert rate_key("testclient") == "testclient"
