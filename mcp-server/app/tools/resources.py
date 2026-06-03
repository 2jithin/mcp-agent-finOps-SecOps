"""
Resource inventory tools — Azure Resource Graph queries.

Resource Graph is the right primitive here: it's read-only, KQL-native,
indexed across the whole subscription, and returns in <1s even for tens of
thousands of resources. The Reader role on the UAMI is sufficient.
"""

from __future__ import annotations

import logging
from typing import Any

from azure.mgmt.resourcegraph import ResourceGraphClient
from azure.mgmt.resourcegraph.models import QueryRequest
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth import get_credential, subscription_id

router = APIRouter(prefix="/tools/resources", tags=["resources"])
_LOG = logging.getLogger(__name__)


def _run_kql(kql: str) -> list[dict[str, Any]]:
    client = ResourceGraphClient(credential=get_credential())
    try:
        resp = client.resources(
            QueryRequest(subscriptions=[subscription_id()], query=kql)
        )
    except Exception as exc:
        _LOG.exception("resource graph query failed: %s", kql)
        raise HTTPException(status_code=502, detail=f"Resource Graph query failed: {exc}") from exc
    return list(resp.data or [])


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class TypeCount(BaseModel):
    type: str = Field(description="Azure resource type, e.g. 'microsoft.compute/disks'.")
    count: int


class ResourceInventoryResponse(BaseModel):
    total_resources: int
    by_type: list[TypeCount]
    summary: str


class OrphanedDisk(BaseModel):
    name: str
    resource_group: str
    location: str
    size_gb: int
    sku: str


class OrphanedDisksResponse(BaseModel):
    count: int
    estimated_monthly_waste_usd: float = Field(
        description="Rough estimate using $0.05/GB/month for Standard SSD; meant as a directional "
        "hint, not a billing figure."
    )
    disks: list[OrphanedDisk]
    summary: str


class ResourceItem(BaseModel):
    name: str
    type: str
    resource_group: str
    location: str


class ResourceListResponse(BaseModel):
    count: int
    truncated: bool = Field(
        description="True if more results exist beyond `top`; refine `type_filter` or page via skip."
    )
    results: list[ResourceItem]
    summary: str


# ---------------------------------------------------------------------------
# count_resources_by_type
# ---------------------------------------------------------------------------


@router.get(
    "/by-type",
    operation_id="count_resources_by_type",
    summary="Count Azure resources grouped by resource type",
    response_model=ResourceInventoryResponse,
)
def count_resources_by_type(
    top: int = Query(15, ge=1, le=100, description="Number of types to return (highest counts first)."),
) -> ResourceInventoryResponse:
    """Return a count of resources in the subscription, grouped by resource type.

    Useful for "what do we have running?", "how many VMs?", "inventory
    overview", and as a precursor to drilling into a specific service.
    """
    kql = f"""
    Resources
    | summarize cnt = count() by type
    | order by cnt desc
    | take {top}
    """
    rows = _run_kql(kql)
    by_type = [TypeCount(type=r["type"], count=int(r["cnt"])) for r in rows]
    total = sum(t.count for t in by_type)

    if by_type:
        top3 = ", ".join(f"{t.type} ({t.count})" for t in by_type[:3])
        summary = f"Subscription has {total}+ resources across {len(by_type)} types. Top: {top3}."
    else:
        summary = "No resources found in this subscription."

    return ResourceInventoryResponse(total_resources=total, by_type=by_type, summary=summary)


# ---------------------------------------------------------------------------
# find_orphaned_disks
# ---------------------------------------------------------------------------


@router.get(
    "/orphaned-disks",
    operation_id="find_orphaned_disks",
    summary="List managed disks not attached to any VM (cost-waste hotspot)",
    response_model=OrphanedDisksResponse,
)
def find_orphaned_disks() -> OrphanedDisksResponse:
    """Find managed disks in 'Unattached' state.

    Unattached disks still bill at the full provisioned-GB rate. This is one
    of the most common FinOps quick wins. Use when the user asks "how can we
    save money?", "cleanup recommendations", or "wasted spend".
    """
    kql = """
    Resources
    | where type =~ 'microsoft.compute/disks'
    | where properties.diskState == 'Unattached'
    | project
        name,
        resource_group = resourceGroup,
        location,
        size_gb = toint(properties.diskSizeGB),
        sku = tostring(sku.name)
    | order by size_gb desc
    """
    rows = _run_kql(kql)
    disks = [OrphanedDisk(**r) for r in rows]
    # ~$0.05/GB/month for Standard SSD is the rough industry mid-point.
    waste_estimate = round(sum(d.size_gb for d in disks) * 0.05, 2)

    if disks:
        total_gb = sum(d.size_gb for d in disks)
        summary = (
            f"Found {len(disks)} unattached disks totalling {total_gb} GB; "
            f"estimated wasted spend ≈ ${waste_estimate:.2f}/month."
        )
    else:
        summary = "No unattached disks found — good FinOps hygiene."

    return OrphanedDisksResponse(
        count=len(disks),
        estimated_monthly_waste_usd=waste_estimate,
        disks=disks,
        summary=summary,
    )


# ---------------------------------------------------------------------------
# list_resources
# ---------------------------------------------------------------------------


@router.get(
    "/list",
    operation_id="list_resources",
    summary="List individual Azure resources (name + type + RG + location)",
    response_model=ResourceListResponse,
)
def list_resources(
    type_filter: str | None = Query(
        None,
        description=(
            "Optional case-insensitive substring match on resource type. "
            "Examples: 'virtualMachines', 'storageAccounts', 'managedClusters', "
            "'disks'. Leave blank to list every type."
        ),
    ),
    resource_group: str | None = Query(
        None,
        description="Optional case-insensitive substring match on resource-group name.",
    ),
    top: int = Query(50, ge=1, le=500, description="Page size (1-500)."),
) -> ResourceListResponse:
    """Enumerate individual resources in the subscription.

    Use this when the user asks "list my VMs", "show every disk",
    "what resources are in resource group X", or "everything in this
    subscription". Returns the resource name, type, resource group, and
    location for each match — no secrets, no properties.
    """
    where_clauses: list[str] = []
    if type_filter:
        safe = type_filter.replace("'", "")
        where_clauses.append(f"type contains '{safe.lower()}'")
    if resource_group:
        safe_rg = resource_group.replace("'", "")
        where_clauses.append(f"resourceGroup contains '{safe_rg.lower()}'")
    where = ("| where " + " and ".join(where_clauses)) if where_clauses else ""

    # Probe count first so we can flag truncation honestly.
    count_kql = f"Resources {where} | count"
    count_rows = _run_kql(count_kql)
    total = int(count_rows[0]["Count"]) if count_rows else 0

    kql = f"""
    Resources
    {where}
    | project
        name,
        type,
        resource_group = resourceGroup,
        location
    | order by type asc, name asc
    | take {top}
    """
    rows = _run_kql(kql)
    items = [ResourceItem(**r) for r in rows]
    truncated = total > len(items)

    if items:
        scope = f" matching '{type_filter}'" if type_filter else ""
        if resource_group:
            scope += f" in resource group '{resource_group}'"
        summary = (
            f"Returned {len(items)} of {total} resources{scope}. "
            + ("More exist — refine `type_filter` or increase `top`." if truncated else "Full result set.")
        )
    else:
        summary = "No resources matched the filter."

    return ResourceListResponse(count=total, truncated=truncated, results=items, summary=summary)
