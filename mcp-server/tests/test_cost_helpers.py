"""
Unit tests for the resilience helpers in `app.tools.costs`.

Every test below pins behaviour we've **already had to debug in production**:

* `_pick_column_index` — column-name drift between Cost Management API
  versions (`PreTaxCost` vs `Cost`, `ResourceId` vs `Resource`) used to
  raise ValueError → 500. We want HTTPException(502) with a clear message.
* `_cached` — without an in-process TTL cache an LLM loop fires the same
  tool call every chat turn and trips Cost Management's QPU quota.
* `_call_with_retry` — Cost Management 429s under the LLM workload. We
  must back off (respecting `Retry-After`) and only surface failure when
  retries are exhausted.
* `_raise_for_cost_error` — when retries *are* exhausted, the surface
  must be HTTP 429 (so callers can retry) not HTTP 502 (which the LLM
  paraphrases as "the server is broken").
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from azure.core.exceptions import HttpResponseError
from fastapi import HTTPException

from app.tools import costs


# ---------------------------------------------------------------------------
# _pick_column_index
# ---------------------------------------------------------------------------


class TestPickColumnIndex:
    def test_returns_first_matching_candidate(self) -> None:
        # API rev with both names present — picks the first listed.
        assert costs._pick_column_index(["PreTaxCost", "Currency"], "PreTaxCost", "Cost") == 0
        assert costs._pick_column_index(["Cost", "Currency"], "PreTaxCost", "Cost") == 0

    def test_handles_secondary_candidate(self) -> None:
        # API rev that only ships the fallback name.
        assert costs._pick_column_index(["Currency", "Cost"], "PreTaxCost", "Cost") == 1

    def test_missing_columns_raise_502_with_payload(self) -> None:
        """Regression for the costs.py bug: a missing column used to raise
        ValueError (→ 500). We want a deterministic, actionable 502 so the
        LLM-side caller can render an error instead of inventing one."""
        with pytest.raises(HTTPException) as exc_info:
            costs._pick_column_index(["UnexpectedCol"], "PreTaxCost", "Cost")
        assert exc_info.value.status_code == 502
        assert "PreTaxCost" in exc_info.value.detail
        assert "UnexpectedCol" in exc_info.value.detail


# ---------------------------------------------------------------------------
# _cached
# ---------------------------------------------------------------------------


class TestCached:
    def test_caches_within_ttl(self) -> None:
        """Two calls with the same key must invoke the producer exactly once
        as long as the second falls inside the TTL window."""
        calls = {"n": 0}

        def producer() -> str:
            calls["n"] += 1
            return f"value-{calls['n']}"

        first = costs._cached("k", ttl_seconds=60, producer=producer)
        second = costs._cached("k", ttl_seconds=60, producer=producer)
        assert first == second == "value-1"
        assert calls["n"] == 1

    def test_different_keys_isolate(self) -> None:
        # Different TTL keys must not share storage.
        a = costs._cached("a", ttl_seconds=60, producer=lambda: "from-a")
        b = costs._cached("b", ttl_seconds=60, producer=lambda: "from-b")
        assert a == "from-a"
        assert b == "from-b"

    def test_refreshes_after_ttl(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """TTL expiry must force a producer rerun. Drive the clock with
        a monkeypatched `time.monotonic` so the test stays sub-millisecond."""
        clock = {"now": 1000.0}
        monkeypatch.setattr(costs.time, "monotonic", lambda: clock["now"])

        calls = {"n": 0}

        def producer() -> int:
            calls["n"] += 1
            return calls["n"]

        assert costs._cached("k", ttl_seconds=10, producer=producer) == 1
        clock["now"] += 5  # still inside TTL
        assert costs._cached("k", ttl_seconds=10, producer=producer) == 1
        clock["now"] += 10  # TTL elapsed
        assert costs._cached("k", ttl_seconds=10, producer=producer) == 2
        assert calls["n"] == 2


# ---------------------------------------------------------------------------
# _call_with_retry
# ---------------------------------------------------------------------------


def _make_throttle_error(retry_after_seconds: int | str | None) -> HttpResponseError:
    """Build an `HttpResponseError(status_code=429)` whose `.response.headers`
    carries a `Retry-After` value, exactly as Azure Cost Management sends it.
    Hand-built because the SDK's own constructor wants a full pipeline
    response object we don't have in a unit test.

    The `reason` attribute is required because `HttpResponseError.__init__`
    reads it unconditionally when a response is supplied — without it the
    SDK raises AttributeError before our test gets to assert anything."""
    headers: dict[str, str] = {}
    if retry_after_seconds is not None:
        headers["Retry-After"] = str(retry_after_seconds)
    response = SimpleNamespace(status_code=429, headers=headers, reason="Too Many Requests")
    err = HttpResponseError(message="Too many requests. Please retry.", response=response)
    # `HttpResponseError` derives `.status_code` from the response when it's a
    # real pipeline object; for our `SimpleNamespace` we set it explicitly.
    err.status_code = 429
    return err


class TestCallWithRetry:
    def test_returns_immediately_on_success(self) -> None:
        calls = {"n": 0}

        def fn() -> str:
            calls["n"] += 1
            return "ok"

        assert costs._call_with_retry(fn) == "ok"
        assert calls["n"] == 1

    def test_retries_on_429_then_succeeds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """One 429 must trigger one backoff sleep, then a fresh call. The
        test sleeps would otherwise eat ~1s — patch `time.sleep` so it's
        instant but assert the order/value of arguments passed to it."""
        sleeps: list[float] = []
        monkeypatch.setattr(costs.time, "sleep", lambda s: sleeps.append(s))

        attempts = {"n": 0}

        def fn() -> str:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise _make_throttle_error(retry_after_seconds=2)
            return "ok"

        assert costs._call_with_retry(fn, base_delay=1.0, max_delay=30.0) == "ok"
        assert attempts["n"] == 2
        assert sleeps == [2.0]  # Retry-After header honoured

    def test_falls_back_to_exponential_when_header_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without a `Retry-After` header, back off as `base_delay * 2^attempt`,
        clamped at `max_delay`."""
        sleeps: list[float] = []
        monkeypatch.setattr(costs.time, "sleep", lambda s: sleeps.append(s))

        attempts = {"n": 0}

        def fn() -> str:
            attempts["n"] += 1
            if attempts["n"] < 4:
                raise _make_throttle_error(retry_after_seconds=None)
            return "ok"

        result = costs._call_with_retry(fn, base_delay=1.0, max_delay=30.0)
        assert result == "ok"
        # attempt 0 → 1s, attempt 1 → 2s, attempt 2 → 4s (all under max_delay).
        assert sleeps == [1.0, 2.0, 4.0]

    def test_clamps_to_max_delay(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sleeps: list[float] = []
        monkeypatch.setattr(costs.time, "sleep", lambda s: sleeps.append(s))

        def fn() -> str:
            raise _make_throttle_error(retry_after_seconds=10_000)

        with pytest.raises(HttpResponseError):
            costs._call_with_retry(fn, max_attempts=2, base_delay=1.0, max_delay=15.0)
        # One retry → one sleep, clamped to max_delay.
        assert sleeps == [15.0]

    def test_gives_up_after_max_attempts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(costs.time, "sleep", lambda _s: None)

        def fn() -> str:
            raise _make_throttle_error(retry_after_seconds=1)

        with pytest.raises(HttpResponseError) as exc_info:
            costs._call_with_retry(fn, max_attempts=3)
        assert exc_info.value.status_code == 429

    def test_non_429_propagates_without_retry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A 403 (RBAC misconfigured) must surface immediately — retrying
        would only delay the operator's "fix your role assignment" feedback."""
        sleeps: list[float] = []
        monkeypatch.setattr(costs.time, "sleep", lambda s: sleeps.append(s))

        attempts = {"n": 0}

        def fn() -> str:
            attempts["n"] += 1
            response = SimpleNamespace(status_code=403, headers={}, reason="Forbidden")
            err = HttpResponseError(message="Forbidden.", response=response)
            err.status_code = 403
            raise err

        with pytest.raises(HttpResponseError):
            costs._call_with_retry(fn)
        assert attempts["n"] == 1
        assert sleeps == []


# ---------------------------------------------------------------------------
# _raise_for_cost_error
# ---------------------------------------------------------------------------


class TestRaiseForCostError:
    def test_429_becomes_429_with_retry_after(self) -> None:
        """The whole point: Open WebUI / the LLM must see a real 429 so it
        can say 'rate-limited, retry later' instead of the previous bug
        where this code-path returned 502 → the model invented a story."""
        err = _make_throttle_error(retry_after_seconds=7)
        with pytest.raises(HTTPException) as exc_info:
            costs._raise_for_cost_error(err)
        assert exc_info.value.status_code == 429
        assert exc_info.value.headers == {"Retry-After": "7"}

    def test_429_without_header_omits_header(self) -> None:
        err = _make_throttle_error(retry_after_seconds=None)
        with pytest.raises(HTTPException) as exc_info:
            costs._raise_for_cost_error(err)
        assert exc_info.value.status_code == 429
        # When upstream didn't send Retry-After, we must not invent one.
        assert exc_info.value.headers is None

    def test_other_errors_become_502(self) -> None:
        with pytest.raises(HTTPException) as exc_info:
            costs._raise_for_cost_error(RuntimeError("network died"))
        assert exc_info.value.status_code == 502
        assert "network died" in exc_info.value.detail
