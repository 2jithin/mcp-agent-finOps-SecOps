"""
Account / subscription identity tool.

A small but high-leverage endpoint: every chat session that talks about
spend, security, or resources benefits from the LLM knowing **which**
subscription it's reasoning about. Before this tool existed the model
hallucinated answers like "I don't have access to your account" when the
user asked for the subscription id or name.

The subscription ID is already in env (`AZURE_SUBSCRIPTION_ID`, injected
by Pulumi). The display name and tenant id come from
`SubscriptionClient.subscriptions.get(...)` — a single ARM read, gated by
the `Reader` role the UAMI already holds.
"""

from __future__ import annotations

import logging

from azure.mgmt.subscription import SubscriptionClient
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..auth import get_credential, subscription_id, tenant_id
from .costs import _cached  # shared in-process TTL cache

router = APIRouter(prefix="/tools/account", tags=["account"])
_LOG = logging.getLogger(__name__)


class SubscriptionInfoResponse(BaseModel):
    subscription_id: str = Field(description="Azure subscription ID (GUID).")
    name: str = Field(description="Human-friendly subscription display name.")
    tenant_id: str = Field(description="Microsoft Entra (Azure AD) tenant ID.")
    state: str = Field(
        description="Subscription state: Enabled, Disabled, Deleted, PastDue, or Warned."
    )
    summary: str = Field(
        description="One-sentence summary the LLM can quote when asked 'which subscription is this?'."
    )


@router.get(
    "/info",
    operation_id="get_subscription_info",
    summary="Return the Azure subscription id, display name, tenant id, and state",
    response_model=SubscriptionInfoResponse,
)
def get_subscription_info() -> SubscriptionInfoResponse:
    """Return identity metadata for the subscription this MCP is scoped to.

    Use this whenever the user asks "which subscription?", "what's the
    subscription name / id?", "where am I?", or before quoting a number
    so the model can disambiguate (e.g. "$X in *Dev-MVP*").
    """
    sub_id = subscription_id()
    tid = tenant_id() or "(unknown — credential is not workload-identity)"

    def _fetch() -> dict[str, str]:
        try:
            sub = SubscriptionClient(credential=get_credential()).subscriptions.get(sub_id)
        except Exception as exc:
            _LOG.exception("subscription lookup failed")
            raise HTTPException(
                status_code=502,
                detail=f"Subscription metadata lookup failed: {exc}",
            ) from exc
        # NOTE: the SDK's `Subscription` model exposes display_name and state
        # but NOT tenant_id — that lives on the credential, not the sub.
        # See ../auth.py::tenant_id for why.
        return {
            "name": sub.display_name or "(unnamed)",
            "state": getattr(sub, "state", None) or "Unknown",
        }

    # 10 min TTL — subscription metadata almost never changes during a chat
    # session and ARM has its own (separate) rate limits we'd rather not
    # tap into for an essentially-static answer.
    meta = _cached(key=f"sub-info:{sub_id}", ttl_seconds=600, producer=_fetch)

    return SubscriptionInfoResponse(
        subscription_id=sub_id,
        name=meta["name"],
        tenant_id=tid,
        state=meta["state"],
        summary=(
            f"This MCP is connected to Azure subscription "
            f"'{meta['name']}' (id={sub_id}, state={meta['state']})."
        ),
    )
