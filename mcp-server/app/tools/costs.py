"""
FinOps tools — Azure Cost Management queries.

Both endpoints below produce LLM-friendly JSON: short keys, no nested Azure
ARM envelopes, numeric values pre-rounded, and a `summary` field so the
model can paraphrase without re-doing the arithmetic.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, NoReturn

from azure.core.exceptions import HttpResponseError
from azure.mgmt.advisor import AdvisorManagementClient
from azure.mgmt.costmanagement import CostManagementClient
from azure.mgmt.costmanagement.models import (
    QueryDefinition,
    QueryDataset,
    QueryAggregation,
    QueryGrouping,
    QueryTimePeriod,
    TimeframeType,
    ExportType,
)
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth import get_credential, subscription_id

router = APIRouter(prefix="/tools/costs", tags=["finops"])
_LOG = logging.getLogger(__name__)


def _scope() -> str:
    return f"/subscriptions/{subscription_id()}"


def _client() -> CostManagementClient:
    return CostManagementClient(credential=get_credential())


# ---------------------------------------------------------------------------
# Resilience helpers — retry on 429 + in-process TTL cache.
#
# Cost Management is one of the most aggressively rate-limited Azure REST
# surfaces (per-subscription QPU + per-tenant + per-client-type buckets).
# When an LLM tool-calls `get_monthly_spend` once per chat turn we trip the
# limit within minutes, and the SDK surfaces it as
# `HttpResponseError: (429) Too many requests. Please retry.` — which was
# previously caught by `except Exception` and remapped to a 502, leaving
# the model with no idea it could simply retry.
#
# Both helpers below are deliberately tiny and dependency-free so they can
# be lifted into `app/_arm.py` later when other tools (resources, security)
# need the same treatment.
# ---------------------------------------------------------------------------

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, Any]] = {}


def _cached(key: str, ttl_seconds: int, producer: Callable[[], Any]) -> Any:
    """Return a cached value for `key`, calling `producer()` on miss/expiry.

    Single-replica MCP, so an in-process dict is enough — no Redis. The
    Azure Cost Management API updates roughly hourly, so a 5-minute TTL
    is safe and slashes 429 rate without making the data feel stale.
    """
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] > now:
            return hit[1]
    value = producer()
    with _CACHE_LOCK:
        _CACHE[key] = (now + ttl_seconds, value)
    return value


def _call_with_retry(
    fn: Callable[[], Any],
    *,
    max_attempts: int = 4,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
) -> Any:
    """Invoke `fn()`, retrying on 429 with exponential backoff.

    Honours the upstream `Retry-After` header when present (Azure sends
    one in seconds for Cost Management throttling). Non-429 errors and
    permanent 429s propagate unchanged so callers can map them to the
    right HTTP status.
    """
    attempt = 0
    while True:
        try:
            return fn()
        except HttpResponseError as exc:
            if exc.status_code != 429 or attempt >= max_attempts - 1:
                raise
            retry_after_header: str | None = None
            response = getattr(exc, "response", None)
            if response is not None:
                headers = getattr(response, "headers", None) or {}
                retry_after_header = headers.get("Retry-After") or headers.get("retry-after")
            try:
                sleep_s = float(retry_after_header) if retry_after_header else base_delay * (2 ** attempt)
            except (TypeError, ValueError):
                sleep_s = base_delay * (2 ** attempt)
            sleep_s = min(sleep_s, max_delay)
            _LOG.warning(
                "Cost Management throttled (429); retrying in %.1fs (attempt %d/%d)",
                sleep_s,
                attempt + 1,
                max_attempts,
            )
            time.sleep(sleep_s)
            attempt += 1


def _raise_for_cost_error(exc: Exception) -> NoReturn:
    """Translate an SDK exception into the right HTTPException.

    429 from Cost Management is a retry-able client signal, not a server
    fault — surfacing it as 429 (with Retry-After) lets Open WebUI / the
    LLM say "rate limited, try later" instead of inventing a 502 story.
    Everything else stays 502 because it really is an upstream failure.
    """
    if isinstance(exc, HttpResponseError) and exc.status_code == 429:
        retry_after = None
        response = getattr(exc, "response", None)
        if response is not None:
            headers = getattr(response, "headers", None) or {}
            retry_after = headers.get("Retry-After") or headers.get("retry-after")
        raise HTTPException(
            status_code=429,
            detail="Azure Cost Management rate limit hit; retry in a moment.",
            headers={"Retry-After": str(retry_after)} if retry_after else None,
        ) from exc
    raise HTTPException(
        status_code=502,
        detail=f"Cost Management query failed: {exc}",
    ) from exc


def _pick_column_index(cols: list[str], *candidate_names: str) -> int:
    """Return the index of the first matching column, or raise HTTP 502.

    Azure Cost Management has shipped slightly different column names across
    REST API revisions (e.g. `PreTaxCost` vs `Cost`, `Resource` vs `ResourceId`).
    This helper resolves the first match and surfaces an actionable 502 — not
    a generic 500 — when the upstream response shape changes again. Falling
    back to positional indexing here would be unsafe for grouped queries
    where rows mix cost, dimension, and currency in a column order that
    varies by API version.
    """
    for name in candidate_names:
        if name in cols:
            return cols.index(name)
    raise HTTPException(
        status_code=502,
        detail=(
            "Cost Management response missing expected column "
            f"(looked for {list(candidate_names)}, got {cols})."
        ),
    )


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class SpendBreakdown(BaseModel):
    name: str = Field(description="Resource group, resource, or service name.")
    cost: float = Field(description="Cost in the billing currency.")
    currency: str = Field(description="ISO currency code (e.g. USD, INR).")


class MonthlySpendResponse(BaseModel):
    period: str = Field(description="Human-friendly period label, e.g. 'May 2026 (MTD)'.")
    total_cost: float
    currency: str
    days_elapsed: int
    days_in_period: int
    summary: str = Field(description="One-sentence summary suitable for the LLM to quote.")


class TopResourcesResponse(BaseModel):
    period_days: int
    currency: str
    results: list[SpendBreakdown]
    summary: str


# ---------------------------------------------------------------------------
# get_monthly_spend
# ---------------------------------------------------------------------------


@router.get(
    "/monthly",
    operation_id="get_monthly_spend",
    summary="Get the total Azure spend so far this calendar month",
    response_model=MonthlySpendResponse,
)
def get_monthly_spend() -> MonthlySpendResponse:
    """Return the month-to-date spend for the subscription.

    Use this when the user asks anything like "how much have we spent this
    month?", "current Azure bill", or "MTD cost".
    """
    today = datetime.now(timezone.utc).date()
    start_of_month = today.replace(day=1)

    query = QueryDefinition(
        type=ExportType.ACTUAL_COST,
        timeframe=TimeframeType.MONTH_TO_DATE,
        # Omit `granularity` — azure-mgmt-costmanagement v4 only exposes `DAILY`;
        # MTD totals must use aggregation without daily rows (see REST docs).
        dataset=QueryDataset(
            aggregation={"totalCost": QueryAggregation(name="Cost", function="Sum")},
        ),
    )
    try:
        result = _cached(
            key=f"monthly:{_scope()}:{start_of_month.isoformat()}",
            ttl_seconds=300,
            producer=lambda: _call_with_retry(
                lambda: _client().query.usage(scope=_scope(), parameters=query)
            ),
        )
    except HTTPException:
        raise
    except Exception as exc:
        _LOG.exception("cost query failed")
        _raise_for_cost_error(exc)

    cols = [c.name for c in (result.columns or [])]
    total_cost = 0.0
    currency = "USD"
    if cols and result.rows:
        try:
            cost_idx = cols.index("PreTaxCost") if "PreTaxCost" in cols else cols.index("Cost")
            cur_idx = cols.index("Currency") if "Currency" in cols else None
            for row in result.rows or []:
                total_cost += float(row[cost_idx])
                if cur_idx is not None:
                    currency = str(row[cur_idx])
        except (ValueError, IndexError):
            for row in result.rows or []:
                total_cost += float(row[0])
                currency = str(row[1]) if len(row) > 1 else currency
    else:
        for row in result.rows or []:
            total_cost += float(row[0])
            currency = row[1] if len(row) > 1 else currency

    days_elapsed = (today - start_of_month).days + 1
    next_month = (start_of_month.replace(day=28) + timedelta(days=4)).replace(day=1)
    days_in_period = (next_month - start_of_month).days

    return MonthlySpendResponse(
        period=f"{today.strftime('%B %Y')} (MTD, day {days_elapsed} of {days_in_period})",
        total_cost=round(total_cost, 2),
        currency=currency,
        days_elapsed=days_elapsed,
        days_in_period=days_in_period,
        summary=(
            f"Month-to-date Azure spend is {total_cost:.2f} {currency} across "
            f"{days_elapsed} days of {start_of_month.strftime('%B %Y')}."
        ),
    )


# ---------------------------------------------------------------------------
# get_top_resources_by_cost
# ---------------------------------------------------------------------------


@router.get(
    "/top-resources",
    operation_id="get_top_resources_by_cost",
    summary="List the top N resources by spend over the last N days",
    response_model=TopResourcesResponse,
)
def get_top_resources_by_cost(
    days: int = Query(30, ge=1, le=90, description="Look-back window in days (1-90)."),
    top: int = Query(10, ge=1, le=50, description="Number of resources to return."),
) -> TopResourcesResponse:
    """List the highest-spend individual resources over a sliding window.

    Use this for "what's costing the most?", "biggest spenders", "where is
    our money going?" type questions.
    """
    today = datetime.now(timezone.utc)
    start = (today - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)

    query = QueryDefinition(
        type=ExportType.ACTUAL_COST,
        timeframe=TimeframeType.CUSTOM,
        time_period=QueryTimePeriod(from_property=start, to=today),
        dataset=QueryDataset(
            aggregation={"totalCost": QueryAggregation(name="Cost", function="Sum")},
            grouping=[QueryGrouping(type="Dimension", name="ResourceId")],
        ),
    )
    try:
        result = _cached(
            key=f"top-resources:{_scope()}:{days}",
            ttl_seconds=300,
            producer=lambda: _call_with_retry(
                lambda: _client().query.usage(scope=_scope(), parameters=query)
            ),
        )
    except HTTPException:
        raise
    except Exception as exc:
        _LOG.exception("top-resources query failed")
        _raise_for_cost_error(exc)

    # Rows come back as [cost, resourceId, currency] but the column ORDER
    # varies by Cost Management API revision, so resolve by name. Required
    # columns (cost, resourceId) fail the request with 502 when missing —
    # a positional fallback could mix up cost with resourceId and the LLM
    # would happily report garbage. Currency is optional and defaults to USD.
    cols = [c.name for c in (result.columns or [])]
    cost_idx = _pick_column_index(cols, "PreTaxCost", "Cost")
    rid_idx = _pick_column_index(cols, "ResourceId", "Resource", "ResourceID")
    cur_idx = cols.index("Currency") if "Currency" in cols else None

    items: list[SpendBreakdown] = []
    currency = "USD"
    for row in result.rows or []:
        cost = float(row[cost_idx])
        rid = str(row[rid_idx])
        if cur_idx is not None:
            currency = str(row[cur_idx])
        # Trim subscription/RG prefix — the LLM doesn't care about the full path.
        short_name = rid.split("/")[-1] if rid else "(unknown)"
        items.append(SpendBreakdown(name=short_name, cost=round(cost, 2), currency=currency))

    items.sort(key=lambda x: x.cost, reverse=True)
    items = items[:top]
    total = sum(i.cost for i in items)

    return TopResourcesResponse(
        period_days=days,
        currency=currency,
        results=items,
        summary=(
            f"Top {len(items)} resources cost {total:.2f} {currency} over the last "
            f"{days} days; the single biggest spender is "
            f"'{items[0].name}' at {items[0].cost:.2f}." if items
            else f"No spend recorded in the last {days} days."
        ),
    )


# ---------------------------------------------------------------------------
# get_cost_recommendations
#
# Azure Advisor is Microsoft's own FinOps recommendation engine — it runs
# every ~24h, looks at usage telemetry, and produces actionable items like
# "right-size this VM", "buy reserved instances", "shut down idle disks".
# We surface only the `Cost` category here so the LLM has a single "give
# me FinOps suggestions" endpoint. (Reliability / Security recs would be a
# separate tool to keep the response payload small and topically clean.)
# ---------------------------------------------------------------------------


class CostRecommendation(BaseModel):
    impact: str = Field(description="Advisor impact rating: High | Medium | Low.")
    problem: str = Field(description="What Advisor detected (e.g. 'Idle Virtual Machine').")
    solution: str = Field(description="Recommended action in human-readable terms.")
    resource: str = Field(
        description=(
            "Short name of the affected resource (last path segment of its ARM ID), "
            "or '(subscription-level)' for sub-wide recommendations."
        )
    )
    estimated_annual_savings: float | None = Field(
        default=None,
        description=(
            "Advisor's own estimate of yearly savings if the recommendation is "
            "applied. Only present when the recommendation includes savings "
            "metadata (most VM right-sizing / reservation recs do; license / "
            "policy recs do not)."
        ),
    )
    currency: str | None = Field(default=None, description="Currency for the savings estimate.")
    last_updated_utc: str | None = None


class CostRecommendationsResponse(BaseModel):
    count: int
    estimated_annual_savings_total: float = Field(
        description=(
            "Sum of `estimated_annual_savings` across the returned recommendations. "
            "Recommendations without a savings estimate contribute 0 — treat as a "
            "lower-bound for the FinOps opportunity, not a total."
        )
    )
    currency: str = Field(
        description="Reporting currency (derived from the first recommendation that ships one)."
    )
    recommendations: list[CostRecommendation]
    summary: str


def _extract_savings(ext: dict[str, Any] | None) -> tuple[float | None, str | None]:
    """Pull annual savings + currency out of Advisor's `extended_properties` blob.

    Schema varies per recommendation family. Most cost recs ship one of:
      * `annualSavingsAmount` (string number)        ← reserved instance
      * `savingsAmount`        (string number)       ← VM right-sizing
      * `monthlySavings`       (string number)       ← idle disks (×12 → annual)
    Plus an optional `savingsCurrency` / `currency` neighbour. Anything we
    don't recognise we drop quietly — partial data is fine, garbage data
    would mislead the LLM.
    """
    if not ext:
        return None, None
    currency = ext.get("savingsCurrency") or ext.get("currency")
    for key, multiplier in (("annualSavingsAmount", 1.0), ("savingsAmount", 1.0), ("monthlySavings", 12.0)):
        if key in ext:
            try:
                return round(float(ext[key]) * multiplier, 2), currency
            except (TypeError, ValueError):
                continue
    return None, currency


@router.get(
    "/recommendations",
    operation_id="get_cost_recommendations",
    summary="Get Azure Advisor FinOps recommendations (cost savings) for the subscription",
    response_model=CostRecommendationsResponse,
)
def get_cost_recommendations(
    top: int = Query(15, ge=1, le=100, description="Maximum recommendations to return."),
    min_impact: str = Query(
        "Low",
        pattern="^(Low|Medium|High)$",
        description="Filter out recommendations below this impact rating.",
    ),
) -> CostRecommendationsResponse:
    """List Azure Advisor recommendations in the Cost category.

    Use this for "give me FinOps suggestions", "how can we save money?",
    "what does Advisor recommend?", "any cost optimisation opportunities?".
    Recommendations come back ordered by estimated annual savings (highest
    first), then by impact.
    """
    impact_rank = {"Low": 0, "Medium": 1, "High": 2}
    threshold = impact_rank[min_impact]

    def _fetch_raw() -> list[Any]:
        client = AdvisorManagementClient(
            credential=get_credential(), subscription_id=subscription_id()
        )
        try:
            # OData filter narrows the response payload before the SDK
            # materialises pages — saves both wall-time and RU quota.
            return list(_call_with_retry(
                lambda: list(client.recommendations.list(filter="Category eq 'Cost'"))
            ))
        except HttpResponseError as exc:
            if exc.status_code == 429:
                _raise_for_cost_error(exc)
            _LOG.exception("advisor recommendations.list failed")
            raise HTTPException(status_code=502, detail=f"Advisor query failed: {exc}") from exc
        except Exception as exc:
            _LOG.exception("advisor recommendations.list failed")
            raise HTTPException(status_code=502, detail=f"Advisor query failed: {exc}") from exc

    raw = _cached(
        key=f"advisor-cost:{_scope()}",
        ttl_seconds=900,  # Advisor refreshes ~daily; 15 min cache is generous & cheap.
        producer=_fetch_raw,
    )

    currency = "USD"
    items: list[CostRecommendation] = []
    for rec in raw:
        impact = (getattr(rec, "impact", None) or "Low").capitalize()
        if impact_rank.get(impact, 0) < threshold:
            continue
        short = getattr(rec, "short_description", None)
        problem = getattr(short, "problem", None) or "(no problem text)"
        solution = getattr(short, "solution", None) or "(no solution text)"

        # Advisor cost recs come in two shapes:
        #
        #   1. Per-resource (`resource_metadata.resource_id` populated) —
        #      e.g. "Right-size this VM". Trim to the short name so the
        #      LLM has something quotable.
        #   2. Subscription-wide (`resource_metadata` is None) — e.g.
        #      "Buy reserved instances", "Use Azure Hybrid Benefit". The
        #      recommendation's own ARM id ends in a GUID that means
        #      nothing to a human; render these as `(subscription-level)`
        #      so the model says the right thing.
        resource_id = ""
        rmeta = getattr(rec, "resource_metadata", None)
        if rmeta is not None:
            resource_id = getattr(rmeta, "resource_id", "") or ""

        savings, rec_currency = _extract_savings(getattr(rec, "extended_properties", None))
        if rec_currency:
            currency = rec_currency

        items.append(
            CostRecommendation(
                impact=impact,
                problem=problem,
                solution=solution,
                resource=resource_id.split("/")[-1] if resource_id else "(subscription-level)",
                estimated_annual_savings=savings,
                currency=rec_currency or currency,
                last_updated_utc=(
                    rec.last_updated.isoformat()
                    if getattr(rec, "last_updated", None)
                    else None
                ),
            )
        )

    # Sort: known savings desc, then impact desc, then leave order.
    items.sort(
        key=lambda i: (
            -(i.estimated_annual_savings or 0.0),
            -impact_rank.get(i.impact, 0),
        )
    )
    items = items[:top]
    total_savings = round(sum(i.estimated_annual_savings or 0.0 for i in items), 2)

    if not items:
        summary = (
            f"Advisor has no cost recommendations at or above '{min_impact}' "
            "impact for this subscription right now."
        )
    else:
        top_line = items[0]
        savings_clause = (
            f"; potential annual savings ≈ {total_savings:.2f} {currency}"
            if total_savings > 0
            else " (Advisor did not include savings estimates)"
        )
        summary = (
            f"Advisor returned {len(items)} cost recommendation(s){savings_clause}. "
            f"Top issue: '{top_line.problem}' on '{top_line.resource}' "
            f"({top_line.impact} impact)."
        )

    return CostRecommendationsResponse(
        count=len(items),
        estimated_annual_savings_total=total_savings,
        currency=currency,
        recommendations=items,
        summary=summary,
    )
