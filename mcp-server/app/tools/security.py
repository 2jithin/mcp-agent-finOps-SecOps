"""
SecOps tools — Microsoft Defender for Cloud queries.

The UAMI has Security Reader role; that's enough to read alerts, secure
score, and assessment results across the whole subscription. We deliberately
return only severity/title/affected-resource, no PII or asset internals.
"""

from __future__ import annotations

import logging
from typing import Any

from azure.mgmt.security import SecurityCenter
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth import get_credential, subscription_id

router = APIRouter(prefix="/tools/security", tags=["secops"])
_LOG = logging.getLogger(__name__)


def _client() -> SecurityCenter:
    # `asc_location` is a required positional in the SecurityCenter constructor
    # but is only used by location-scoped sub-resources; for tenant-wide reads
    # ("centralus" is the historic default) any value is fine.
    return SecurityCenter(credential=get_credential(), subscription_id=subscription_id(), asc_location="centralus")


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class SecureScoreResponse(BaseModel):
    score_percentage: float
    current_score: float
    max_score: float
    summary: str


class SecurityAlert(BaseModel):
    title: str
    severity: str = Field(description="Informational | Low | Medium | High")
    status: str = Field(description="Active | InProgress | Resolved | Dismissed")
    resource: str = Field(description="Affected resource short name (no full ARM path).")
    detected_utc: str | None = None


class AlertsResponse(BaseModel):
    count: int
    high_severity: int
    medium_severity: int
    alerts: list[SecurityAlert]
    summary: str


# ---------------------------------------------------------------------------
# get_secure_score
# ---------------------------------------------------------------------------


@router.get(
    "/secure-score",
    operation_id="get_secure_score",
    summary="Get the overall Microsoft Defender for Cloud secure-score for the subscription",
    response_model=SecureScoreResponse,
)
def get_secure_score() -> SecureScoreResponse:
    """Return the current subscription-wide secure score.

    Use this for "how secure are we?", "Defender score", "security posture",
    "compliance overview" type questions.
    """
    try:
        scores = list(_client().secure_scores.list())
    except Exception as exc:
        _LOG.exception("secure_scores.list failed")
        raise HTTPException(status_code=502, detail=f"Defender query failed: {exc}") from exc

    # Pick the 'ascScore' entry (subscription-wide); fall back to the first.
    primary = next((s for s in scores if (s.name or "").lower() == "ascscore"), None) or (
        scores[0] if scores else None
    )
    if primary is None or primary.current is None or primary.max is None:
        raise HTTPException(
            status_code=404,
            detail="No secure score returned — Defender for Cloud may not be enabled yet.",
        )

    current = float(primary.current or 0.0)
    maximum = float(primary.max or 0.0)
    pct = (
        round(float(primary.percentage) * 100, 1)
        if primary.percentage is not None
        else (round((current / maximum) * 100, 1) if maximum else 0.0)
    )

    return SecureScoreResponse(
        score_percentage=pct,
        current_score=round(current, 2),
        max_score=round(maximum, 2),
        summary=(
            f"Defender for Cloud secure score is {pct}% "
            f"({current:.0f}/{maximum:.0f})."
        ),
    )


# ---------------------------------------------------------------------------
# list_security_alerts
# ---------------------------------------------------------------------------


@router.get(
    "/alerts",
    operation_id="list_security_alerts",
    summary="List active Defender for Cloud security alerts",
    response_model=AlertsResponse,
)
def list_security_alerts(
    min_severity: str = Query(
        "Medium",
        pattern="^(Informational|Low|Medium|High)$",
        description="Only return alerts at or above this severity.",
    ),
    top: int = Query(20, ge=1, le=100),
) -> AlertsResponse:
    """List currently active security alerts above a chosen severity.

    Use this for "any security issues?", "what's Defender flagging?",
    "critical alerts", and as a follow-up to a low secure score.
    """
    rank = {"Informational": 0, "Low": 1, "Medium": 2, "High": 3}
    threshold = rank[min_severity]

    try:
        raw = list(_client().alerts.list())
    except Exception as exc:
        _LOG.exception("alerts.list failed")
        raise HTTPException(status_code=502, detail=f"Defender alerts query failed: {exc}") from exc

    items: list[SecurityAlert] = []
    for a in raw:
        sev = (a.severity or "Low").capitalize()
        if rank.get(sev, 0) < threshold:
            continue
        if (a.status or "").lower() in {"resolved", "dismissed"}:
            continue
        rid = a.compromised_entity or (a.resource_identifiers[0].azure_resource_id if a.resource_identifiers else "")
        items.append(
            SecurityAlert(
                title=a.alert_display_name or a.alert_type or "(no title)",
                severity=sev,
                status=(a.status or "Active").capitalize(),
                resource=rid.split("/")[-1] if rid else "(subscription-level)",
                detected_utc=a.time_generated_utc.isoformat() if a.time_generated_utc else None,
            )
        )
        if len(items) >= top:
            break

    high = sum(1 for i in items if i.severity == "High")
    med = sum(1 for i in items if i.severity == "Medium")

    if items:
        summary = (
            f"{len(items)} active alerts ≥ {min_severity}: "
            f"{high} High, {med} Medium. Most recent: '{items[0].title}'."
        )
    else:
        summary = f"No active alerts at or above '{min_severity}' severity."

    return AlertsResponse(
        count=len(items),
        high_severity=high,
        medium_severity=med,
        alerts=items,
        summary=summary,
    )
