"""
Azure credential bootstrap.

In-cluster (AKS) we rely on AKS workload identity: AZURE_CLIENT_ID,
AZURE_TENANT_ID and AZURE_FEDERATED_TOKEN_FILE are injected by the mutating
webhook when the pod has the `azure.workload.identity/use=true` label. The
UserAssignedIdentity referenced by AZURE_CLIENT_ID has Reader / Cost
Management Reader / Security Reader / Monitoring Reader on the subscription
(scoped via Pulumi).

Locally (developer laptop) the same credential chain falls through to
`az login` — handy for testing without rebuilding the image.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache

from azure.identity import DefaultAzureCredential, WorkloadIdentityCredential
from azure.core.credentials import TokenCredential

_LOG = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_credential() -> TokenCredential:
    """Return the credential the server uses for every Azure SDK call.

    Prefers an explicit `WorkloadIdentityCredential` when the AKS-injected env
    vars are present (avoids a few seconds of probing other credential types
    on the first call). Falls back to `DefaultAzureCredential` so local `az
    login` works during development.
    """
    client_id = os.environ.get("AZURE_CLIENT_ID")
    tenant_id = os.environ.get("AZURE_TENANT_ID")
    token_file = os.environ.get("AZURE_FEDERATED_TOKEN_FILE")

    if client_id and tenant_id and token_file:
        _LOG.info("auth: using AKS workload identity (client_id=%s)", client_id)
        return WorkloadIdentityCredential(
            tenant_id=tenant_id,
            client_id=client_id,
            token_file_path=token_file,
        )

    _LOG.info("auth: using DefaultAzureCredential (likely az CLI for local dev)")
    return DefaultAzureCredential(
        exclude_interactive_browser_credential=True,
        exclude_visual_studio_code_credential=True,
    )


def subscription_id() -> str:
    """Return the Azure subscription ID this MCP instance is scoped to.

    Set as an env var by the Pulumi Deployment so the LLM never has to ask
    the user "which subscription?". A future multi-sub variant could turn
    this into a parameter on each tool — for now we hard-wire one sub per
    deployment.
    """
    sub = os.environ.get("AZURE_SUBSCRIPTION_ID")
    if not sub:
        raise RuntimeError(
            "AZURE_SUBSCRIPTION_ID is not set — the MCP Deployment must inject it "
            "via env (see aks-ai-mcp.ts)."
        )
    return sub


def tenant_id() -> str | None:
    """Return the Entra (Azure AD) tenant ID this MCP instance is scoped to.

    Injected by the AKS workload-identity webhook (`AZURE_TENANT_ID`). Unlike
    `subscription_id()` this is *not* fatal when missing — locally a developer
    on `az login` might rely on the credential chain, in which case the tenant
    is implicit. Returning `None` lets the account tool surface that honestly
    instead of crashing.

    NOTE: the Azure `Subscription` SDK model deliberately does **not** expose
    `.tenant_id`; the canonical answer for "which tenant owns this sub?" lives
    in the workload-identity binding, which is exactly this env var.
    """
    return os.environ.get("AZURE_TENANT_ID") or None
