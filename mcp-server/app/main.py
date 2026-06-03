"""
FastAPI entry point.

Open WebUI's "Tools" feature consumes the `/openapi.json` spec emitted by
FastAPI and registers every operation as a callable function. We deliberately:

  - Set `operation_id` on each route so the LLM sees clean function names.
  - Keep the spec narrow (no auth schemes, no admin routes) — anything not
    described here is invisible to the model.
  - Expose `/health` with no Azure I/O so kubelet probes never touch the
    Cost Management or Defender APIs (avoids rate-limit churn during
    rollouts and noisy logs).

Run locally:
    uvicorn app.main:app --reload --port 8080
"""

from __future__ import annotations

import logging
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .tools.account import router as account_router
from .tools.costs import router as costs_router
from .tools.resources import router as resources_router
from .tools.security import router as security_router

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

app = FastAPI(
    title="Skyfleet MCP — Azure FinOps & SecOps",
    version=os.environ.get("APP_VERSION", "0.1.0"),
    description=(
        "Read-only tools that answer FinOps and SecOps questions about your "
        "live Azure subscription. Every endpoint runs under an AKS Workload "
        "Identity scoped to four reader roles (Reader, Cost Management "
        "Reader, Security Reader, Monitoring Reader). No write operations, "
        "no chat content, no telemetry leaves the cluster."
    ),
    docs_url="/docs",
    redoc_url=None,
    openapi_url="/openapi.json",
)

# Open WebUI fetches the spec from a browser context; permit cross-origin
# GETs so the in-cluster UI can read /openapi.json without a proxy hop.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
    allow_credentials=False,
)

app.include_router(account_router)
app.include_router(costs_router)
app.include_router(resources_router)
app.include_router(security_router)


@app.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def root() -> dict[str, str]:
    return {
        "service": app.title,
        "version": app.version,
        "openapi": "/openapi.json",
        "docs": "/docs",
    }
