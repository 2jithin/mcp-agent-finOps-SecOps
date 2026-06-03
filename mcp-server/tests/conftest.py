"""
Shared fixtures.

The MCP server is built around the Azure management SDKs. Every test in
this suite explicitly avoids calling Azure: we either monkeypatch the
`_client()` factory to return a stub, or never hit a code path that
constructs one. The fixtures below set the absolute minimum required for
`app.auth` and `app.tools.costs` to import without raising, and reset the
in-process TTL cache between tests so per-test state never leaks.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest


# ---------------------------------------------------------------------------
# Env bootstrap — autouse so every test sees a fake-but-shaped subscription.
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fake_subscription_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hand `subscription_id()` a sentinel ID so tests never fall through to
    a real `AZURE_SUBSCRIPTION_ID` from the developer's shell. We also seed
    a sentinel tenant id because the new `get_subscription_info` tool reads
    it for the response payload."""
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "00000000-0000-0000-0000-000000000000")
    monkeypatch.setenv("AZURE_TENANT_ID", "cafef00d-cafe-cafe-cafe-cafef00dcafe")
    # Defensive: blow away the *credential* workload-identity env so
    # DefaultAzureCredential cannot accidentally pick up a federated token
    # file on a dev laptop. (AZURE_TENANT_ID alone is harmless — the
    # credential needs the trio of client+tenant+token-file to activate
    # WorkloadIdentityCredential.)
    for var in ("AZURE_CLIENT_ID", "AZURE_FEDERATED_TOKEN_FILE"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _clear_cost_cache() -> Iterator[None]:
    """The cost endpoints use a module-level dict for their TTL cache.
    Reset it before *and* after each test so tests can run in any order."""
    from app.tools import costs

    costs._CACHE.clear()
    yield
    costs._CACHE.clear()


# ---------------------------------------------------------------------------
# Cost Management SDK stub.
# ---------------------------------------------------------------------------


class FakeColumn:
    """Minimal stand-in for `azure.mgmt.costmanagement.models.QueryColumn`.
    The real type carries `.name` + `.type`; we only read `.name`."""

    def __init__(self, name: str) -> None:
        self.name = name


class FakeQueryResult:
    """Stand-in for the `QueryResult` the SDK returns from `.query.usage()`."""

    def __init__(self, columns: list[str], rows: list[list[Any]]) -> None:
        self.columns = [FakeColumn(c) for c in columns]
        self.rows = rows


def make_fake_client(result: FakeQueryResult | Exception) -> Any:
    """Return an object that mimics `CostManagementClient` enough for
    `_client().query.usage(scope=..., parameters=...)` to either return
    `result` or raise it (when `result` is an Exception instance)."""

    def usage(*_args: Any, **_kwargs: Any) -> FakeQueryResult:
        if isinstance(result, Exception):
            raise result
        return result

    return SimpleNamespace(query=SimpleNamespace(usage=usage))


@pytest.fixture
def patch_cost_client(monkeypatch: pytest.MonkeyPatch):
    """Helper fixture: returns a callable that swaps `costs._client()`
    for a stub that yields `result` (or raises it).

    Usage::

        def test_my_thing(patch_cost_client):
            patch_cost_client(FakeQueryResult(["PreTaxCost", "Currency"], [[1.23, "EUR"]]))
    """
    from app.tools import costs

    def _patch(result: FakeQueryResult | Exception) -> None:
        monkeypatch.setattr(costs, "_client", lambda: make_fake_client(result))

    return _patch
