"""
End-to-end ASGI tests using `fastapi.testclient.TestClient`.

These call the running FastAPI app exactly the same way Open WebUI does
(an HTTP GET on `/openapi.json`, then an HTTP GET on each tool path).
The Azure SDK is mocked at the `_client()` boundary so no real network
calls happen. If `/openapi.json` or any tool path 404s after a refactor,
this suite goes red — the same failure mode that produced the
`"detail":"Not Found"` reply the LLM hallucinated earlier today.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import FakeQueryResult


# Construct once at import time — TestClient is cheap to reuse and the app
# has no per-test mutable state beyond the cost cache (cleared by autouse).
client = TestClient(app)


# ---------------------------------------------------------------------------
# Static surface — /health, /, /openapi.json
# ---------------------------------------------------------------------------


def test_health_does_not_touch_azure() -> None:
    """Kubelet probes hit /health every few seconds. It must never invoke
    the Azure SDK — that would burn Cost Management QPU on every rollout."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_root_returns_metadata() -> None:
    response = client.get("/")
    assert response.status_code == 200
    payload = response.json()
    assert payload["openapi"] == "/openapi.json"
    assert payload["docs"] == "/docs"
    assert "Skyfleet MCP" in payload["service"]


def test_openapi_spec_lists_every_documented_tool() -> None:
    """If a refactor accidentally drops a router or renames a path, the
    LLM-visible tool surface silently shrinks. Pin the exact set of paths
    Open WebUI consumes."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    spec = response.json()
    paths = set(spec["paths"].keys())
    expected = {
        "/tools/account/info",
        "/tools/costs/monthly",
        "/tools/costs/top-resources",
        "/tools/costs/recommendations",
        "/tools/resources/by-type",
        "/tools/resources/list",
        "/tools/resources/orphaned-disks",
        "/tools/security/secure-score",
        "/tools/security/alerts",
    }
    missing = expected - paths
    assert not missing, f"Tool endpoints disappeared from OpenAPI spec: {missing}"


def test_openapi_uses_stable_operation_ids() -> None:
    """The LLM picks tools by `operation_id`. A rename = a silent breaking
    change to every existing chat that referenced the old name."""
    spec = client.get("/openapi.json").json()
    ops: dict[str, str] = {}
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            if "operationId" in op:
                ops[op["operationId"]] = f"{method.upper()} {path}"

    for required in (
        "get_subscription_info",
        "get_monthly_spend",
        "get_top_resources_by_cost",
        "get_cost_recommendations",
        "count_resources_by_type",
        "list_resources",
        "find_orphaned_disks",
        "get_secure_score",
        "list_security_alerts",
    ):
        assert required in ops, f"operation_id `{required}` is missing from the spec"


# ---------------------------------------------------------------------------
# Tool surface — happy path + the 429 → 429 contract
# ---------------------------------------------------------------------------


def test_get_monthly_spend_returns_summary(patch_cost_client) -> None:
    """A successful Cost Management response must produce the
    LLM-friendly payload (rounded total + one-sentence summary).

    Numbers chosen so their sum is exact in IEEE-754 (no .333 trailing
    bits). Otherwise `round(12.345 + 3.21, 2)` flips between 15.55 and
    15.56 depending on the platform and the test becomes flaky."""
    patch_cost_client(
        FakeQueryResult(
            columns=["PreTaxCost", "Currency"],
            rows=[[10.25, "EUR"], [5.30, "EUR"]],
        )
    )

    response = client.get("/tools/costs/monthly")
    assert response.status_code == 200
    body = response.json()
    assert body["total_cost"] == 15.55
    assert body["currency"] == "EUR"
    assert "MTD" in body["period"]
    assert body["summary"].startswith("Month-to-date Azure spend is 15.55 EUR")


def test_get_monthly_spend_propagates_429(patch_cost_client) -> None:
    """The previous bug: a Cost Management 429 was mapped to a 502. The
    test pins the new contract — clients (Open WebUI / the LLM) see 429
    *and* a `Retry-After` header they can act on."""
    from tests.test_cost_helpers import _make_throttle_error

    patch_cost_client(_make_throttle_error(retry_after_seconds=4))
    # The retry helper inside get_monthly_spend will exhaust its budget on
    # repeated 429s. Patch sleep so the test runs in milliseconds, not
    # tens of seconds.
    from app.tools import costs

    sleeps_called: list[float] = []
    original_sleep = costs.time.sleep
    costs.time.sleep = lambda s: sleeps_called.append(s)  # type: ignore[assignment]
    try:
        response = client.get("/tools/costs/monthly")
    finally:
        costs.time.sleep = original_sleep  # type: ignore[assignment]

    assert response.status_code == 429
    assert response.headers.get("retry-after") == "4"
    assert sleeps_called, "expected at least one backoff sleep before giving up"


def test_get_top_resources_handles_missing_columns(patch_cost_client) -> None:
    """Trigger the `_pick_column_index` 502 path through the HTTP layer to
    prove FastAPI surfaces the helper's HTTPException intact (instead of
    silently converting it to 500)."""
    patch_cost_client(
        FakeQueryResult(
            columns=["TotallyUnexpectedColumn"],
            rows=[["row data"]],
        )
    )

    response = client.get("/tools/costs/top-resources?days=7&top=3")
    assert response.status_code == 502
    assert "missing expected column" in response.json()["detail"]


def test_get_subscription_info_returns_id_name_tenant(monkeypatch) -> None:
    """The 'no access to the account' bug fix: this tool must always
    return the sub id (from env) + display name + tenant id when the
    SubscriptionClient succeeds.

    Note: the SDK's `Subscription` model has NO `tenant_id` attribute
    (https://learn.microsoft.com/...) — the tenant is bound to the
    *credential*, not the sub. We therefore source it from
    `AZURE_TENANT_ID` (set by workload identity, seeded in conftest)."""
    from types import SimpleNamespace

    from app.tools import account

    def fake_get(sub_id: str):
        return SimpleNamespace(display_name="Dev-MVP", state="Enabled")

    fake_client = SimpleNamespace(subscriptions=SimpleNamespace(get=fake_get))
    monkeypatch.setattr(account, "SubscriptionClient", lambda credential: fake_client)

    response = client.get("/tools/account/info")
    assert response.status_code == 200
    body = response.json()
    assert body["subscription_id"] == "00000000-0000-0000-0000-000000000000"
    assert body["name"] == "Dev-MVP"
    assert body["tenant_id"] == "cafef00d-cafe-cafe-cafe-cafef00dcafe"
    assert body["state"] == "Enabled"
    assert "Dev-MVP" in body["summary"]
    assert "00000000-0000-0000-0000-000000000000" in body["summary"]


def test_get_subscription_info_handles_missing_tenant_env(monkeypatch) -> None:
    """A developer running with `az login` (no workload identity) has no
    AZURE_TENANT_ID — the tool must still return 200 with a clear marker
    so the LLM doesn't hallucinate a value."""
    from types import SimpleNamespace

    from app.tools import account

    monkeypatch.delenv("AZURE_TENANT_ID", raising=False)
    fake_client = SimpleNamespace(
        subscriptions=SimpleNamespace(
            get=lambda _sid: SimpleNamespace(display_name="Dev-MVP", state="Enabled")
        )
    )
    monkeypatch.setattr(account, "SubscriptionClient", lambda credential: fake_client)

    response = client.get("/tools/account/info")
    assert response.status_code == 200
    body = response.json()
    assert "unknown" in body["tenant_id"].lower()


def test_get_cost_recommendations_sorts_by_savings(monkeypatch) -> None:
    """Validates the FinOps recommendations endpoint:
      * Sorts by estimated annual savings (desc).
      * Sums savings into the response total.
      * Falls back to `(subscription-level)` when a recommendation has no
        resource_metadata (sub-wide recs like 'Buy reserved instances').
      * Filters out recs below `min_impact`."""
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from app.tools import costs

    fake_recs = [
        SimpleNamespace(
            impact="Medium",
            short_description=SimpleNamespace(
                problem="Right-size underutilised VM",
                solution="Resize to Standard_B2s",
            ),
            resource_metadata=SimpleNamespace(
                resource_id="/subscriptions/x/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/web-01"
            ),
            extended_properties={"annualSavingsAmount": "240", "savingsCurrency": "USD"},
            last_updated=datetime(2026, 5, 14, tzinfo=timezone.utc),
            id="/subscriptions/x/providers/Microsoft.Advisor/recommendations/r1",
        ),
        SimpleNamespace(
            impact="High",
            short_description=SimpleNamespace(
                problem="Buy reserved instances",
                solution="Purchase 1-year RIs for D-series",
            ),
            resource_metadata=None,
            extended_properties={"annualSavingsAmount": "1500", "savingsCurrency": "USD"},
            last_updated=datetime(2026, 5, 14, tzinfo=timezone.utc),
            id="/subscriptions/x/providers/Microsoft.Advisor/recommendations/r2",
        ),
        SimpleNamespace(
            # Low impact — must be filtered out at min_impact=Medium.
            impact="Low",
            short_description=SimpleNamespace(problem="Tag resources", solution="Add cost tags"),
            resource_metadata=None,
            extended_properties=None,
            last_updated=None,
            id="/subscriptions/x/providers/Microsoft.Advisor/recommendations/r3",
        ),
    ]

    fake_client = SimpleNamespace(
        recommendations=SimpleNamespace(list=lambda filter: iter(fake_recs))
    )
    monkeypatch.setattr(
        costs,
        "AdvisorManagementClient",
        lambda credential, subscription_id: fake_client,
    )

    response = client.get("/tools/costs/recommendations?min_impact=Medium&top=10")
    assert response.status_code == 200
    body = response.json()

    assert body["count"] == 2  # Low-impact filtered out
    # Sorted by savings desc: RI rec ($1500) before VM rightsize rec ($240).
    assert body["recommendations"][0]["problem"] == "Buy reserved instances"
    assert body["recommendations"][0]["resource"] == "(subscription-level)"
    assert body["recommendations"][1]["resource"] == "web-01"
    assert body["estimated_annual_savings_total"] == 1740.00
    assert body["currency"] == "USD"
    assert "Advisor returned 2" in body["summary"]


def test_cost_cache_avoids_redundant_sdk_calls(monkeypatch) -> None:
    """Two consecutive HTTP hits on the same endpoint must result in **one**
    Cost Management SDK call — otherwise the in-process cache is broken and
    an LLM chat session will re-trip Azure's QPU quota. Uses `monkeypatch`
    directly (instead of `patch_cost_client`) because we need a stateful
    counter rather than a single canned result."""
    from types import SimpleNamespace

    from app.tools import costs

    invocations = {"n": 0}

    def fake_usage(*_args, **_kwargs):
        invocations["n"] += 1
        return FakeQueryResult(columns=["PreTaxCost", "Currency"], rows=[[1.0, "USD"]])

    fake_client = SimpleNamespace(query=SimpleNamespace(usage=fake_usage))
    monkeypatch.setattr(costs, "_client", lambda: fake_client)

    first = client.get("/tools/costs/monthly")
    second = client.get("/tools/costs/monthly")
    assert first.status_code == second.status_code == 200
    assert invocations["n"] == 1, (
        f"expected exactly one Cost Management call across two HTTP hits, "
        f"got {invocations['n']}"
    )
