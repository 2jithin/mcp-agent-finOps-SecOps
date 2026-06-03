# 02 · Implementation Notes

What was actually built, file by file. Read this *after*
[`01-architecture.md`](./01-architecture.md) so the diagrams already make sense.

- [Components](#components)
- [Pulumi: infrastructure as code](#pulumi--infrastructure-as-code)
- [MCP server: the FastAPI app](#mcp-server--the-fastapi-app)
- [Tool catalog](#tool-catalog-llm-visible-via-openapi)
- [Open WebUI wiring](#open-webui-wiring)
- [Testing strategy](#testing-strategy)
- [Build & ship workflow](#build--ship-workflow)

---

## Components

| Component | Image | Where it runs | Purpose |
|---|---|---|---|
| **App Gateway** | Azure-managed | Azure | Public TLS terminator, hostname routing, optional WAF |
| **Envoy Gateway** | OSS Gateway API impl | `envoy-gateway-system` ns | L7 routing inside cluster (HTTPRoute) |
| **Open WebUI** | `ghcr.io/open-webui/open-webui:main` | `ai-platform` ns / `worker01` pool | Multi-user chat, OpenAI-compatible client, tool dispatcher |
| **Ollama** | `ollama/ollama:latest` (CPU) | `ai-platform` ns / `worker01` pool | LLM inference (phi3.5:3.8b, CPU-only) |
| **MCP server** | `jithincm/skyfleet-mcp:0.1.0` | `ai-platform` ns / `worker01` pool | FastAPI exposing 9 read-only Azure tools |
| **UAMI** | Azure-managed | Azure | Workload-identity-federated principal for MCP, 4 Reader roles |

KAITO + GPU pool are coded but **off** — they're queued behind a vCPU quota
increase (`Standard_NCASv3_T4` family). When the quota lands, flipping two
Pulumi knobs activates GPU inference; see
[`06-roadmap-and-gaps.md`](./06-roadmap-and-gaps.md).

---

## Pulumi · infrastructure as code

| File | What it provisions |
|---|---|
| [`pulumi-azure-infra/aks-ai-platform.ts`](../../pulumi-azure-infra/aks-ai-platform.ts) | `ai-platform` namespace + placeholder HTTPRoutes (keep AGW probes green before real workloads land) |
| [`pulumi-azure-infra/aks-ai-ollama-cpu.ts`](../../pulumi-azure-infra/aks-ai-ollama-cpu.ts) | Ollama Deployment + Service + PVC for model weights |
| [`pulumi-azure-infra/aks-ai-openwebui.ts`](../../pulumi-azure-infra/aks-ai-openwebui.ts) | Open WebUI Deployment + Service + HTTPRoute + egress NetworkPolicy |
| [`pulumi-azure-infra/aks-ai-mcp.ts`](../../pulumi-azure-infra/aks-ai-mcp.ts) | UAMI + Federated Credential + 4 RBAC roles + SA + Deployment + Service + HTTPRoute |
| [`pulumi-azure-infra/aks-kaito-workspace.ts`](../../pulumi-azure-infra/aks-kaito-workspace.ts) | KAITO Workspace CR (GPU path; off until quota lands) |
| [`pulumi-azure-infra/ag.ts`](../../pulumi-azure-infra/ag.ts) | App Gateway listener config + per-host CSP rewrite for Open WebUI's SvelteKit UI |

All AI features are **opt-in** via `Pulumi.eap-dev.yaml`:

```yaml
eap.dev.skyfleet:enableAiPlatform: true
eap.dev.skyfleet:enableAiPlatformOpenWebUi: true
eap.dev.skyfleet:enableAiPlatformOllamaCpu: true
eap.dev.skyfleet:enableAiPlatformMcp: true
eap.dev.skyfleet:aiPlatformOllamaModel: "phi3.5:3.8b"
eap.dev.skyfleet:aiPlatformMcpImage: "jithincm/skyfleet-mcp:0.1.0"
eap.dev.skyfleet:aiPlatformUiHostName: "ai-webui.learnmecm.in"
eap.dev.skyfleet:aiPlatformMcpHostName: "ai-mcp.learnmecm.in"
# KAITO GPU path - blocked on quota
eap.dev.skyfleet:enableAiPlatformGpuPool: false
eap.dev.skyfleet:enableAiPlatformKaitoInference: false
```

---

## MCP server · the FastAPI app

| Path | Purpose |
|---|---|
| `mcp-server/app/main.py` | FastAPI app + router registration + `/health` |
| `mcp-server/app/auth.py` | `get_credential()` (Workload Identity / DefaultAzureCredential fallback) + `subscription_id()` + `tenant_id()` |
| `mcp-server/app/tools/account.py` | `/tools/account/info` — subscription identity |
| `mcp-server/app/tools/costs.py` | `/tools/costs/*` — monthly, top-resources, recommendations (Advisor) + shared 429/cache helpers |
| `mcp-server/app/tools/resources.py` | `/tools/resources/*` — by-type, list, orphaned-disks (Resource Graph KQL) |
| `mcp-server/app/tools/security.py` | `/tools/security/*` — secure-score, alerts (Defender) |
| `mcp-server/Dockerfile` | python:3.12-slim, non-root uid 1001, uvicorn entrypoint |
| `mcp-server/pyproject.toml` | Project metadata + Azure SDK pins + `[dev]` deps for `pytest` |
| `mcp-server/Makefile` | `help / install / test / smoke / docker-push / ci` |

### Auth (no client secrets, ever)

`auth.py` prefers an explicit `WorkloadIdentityCredential` when the AKS-injected
trio of env vars is present:

- `AZURE_CLIENT_ID` — UAMI clientId
- `AZURE_TENANT_ID` — Entra tenant
- `AZURE_FEDERATED_TOKEN_FILE` — path to the projected SA token

Locally (no AKS), it falls back to `DefaultAzureCredential` so an `az login`
session is used — the same code runs on a laptop and in the cluster.

### Why each tool has a `summary` field

Open WebUI's tool dispatcher hands the *entire JSON response* back to the LLM.
phi3.5:3.8b is still a compact CPU model — it does much better quoting one already-composed
sentence than synthesising a number out of a deeply nested object. So every
response model has a top-level `summary: str` that's tuned to be the literal
answer to the most common prompt for that tool.

Examples of summaries:

- `"MTD cost is 42.10 USD"` ← `get_monthly_spend`
- `"This MCP is connected to Azure subscription 'EAP Sandbox' (id=…)."`
  ← `get_subscription_info`
- `"Advisor returned 1 cost recommendation(s) … Top issue: 'Consider Spot nodes …' on 'dev-mvp-aks-cluster-blue-01' (Medium impact)."`
  ← `get_cost_recommendations`

The trade-off is bigger response payloads vs. fewer model-reasoning hops. For a
1.5B-param model on CPU, this trade is overwhelmingly correct.

### Why a single FastAPI app and not "true" MCP / SSE

Open WebUI's official integration story is **"point me at an OpenAPI URL"**.
The full MCP protocol (stdio / SSE / streaming) would add complexity without
buying anything for the PoC. The directory name `mcp-server` is kept because:
(a) the role is exactly the same — expose tools to an LLM — and (b) when we
want to wire other MCP-aware clients (Claude Desktop, etc.), bolting on an SSE
adapter is much cheaper than rewriting the tools.

---

## Tool catalog (LLM-visible via OpenAPI)

| `operation_id` | Endpoint | Azure SDK / API |
|---|---|---|
| `get_subscription_info` | `GET /tools/account/info` | `azure-mgmt-subscription` |
| `get_monthly_spend` | `GET /tools/costs/monthly` | `azure-mgmt-costmanagement` query (TimeframeType.MonthToDate) |
| `get_top_resources_by_cost` | `GET /tools/costs/top-resources?days=N&top=N` | Cost Management query grouped by ResourceId |
| `get_cost_recommendations` | `GET /tools/costs/recommendations?min_impact=…` | `azure-mgmt-advisor` (filter `Category eq 'Cost'`) |
| `count_resources_by_type` | `GET /tools/resources/by-type` | Resource Graph KQL `summarize cnt = count() by type` |
| `list_resources` | `GET /tools/resources/list?type_filter=…&resource_group=…` | Resource Graph KQL |
| `find_orphaned_disks` | `GET /tools/resources/orphaned-disks` | Resource Graph KQL `properties.diskState == 'Unattached'` |
| `get_secure_score` | `GET /tools/security/secure-score` | `azure-mgmt-security` `secure_scores.list()` |
| `list_security_alerts` | `GET /tools/security/alerts?min_severity=…` | `azure-mgmt-security` `alerts.list()` |

Sample chat prompts that drive each tool are in
[`04-finops-cookbook.md`](./04-finops-cookbook.md).

### Resilience helpers (shared across cost tools)

`app/tools/costs.py` owns three helpers reused by other modules via `from .costs import _cached`:

| Helper | What it does |
|---|---|
| `_cached(key, ttl_seconds, producer)` | In-process TTL cache — Cost Management has a tight throttle, Advisor refreshes daily; both belong in cache |
| `_call_with_retry(fn, max_attempts, base_delay, max_delay)` | Exponential backoff on 429 with `Retry-After` honoured |
| `_raise_for_cost_error(exc)` | Maps `HttpResponseError` → `HTTPException(429)` with `Retry-After` propagated, or `502` otherwise |
| `_pick_column_index(cols, candidates)` | Column-name resilience for Cost Management responses (`PreTaxCost` vs `Cost`) → 502 on missing |

Bug histories for each are in [`03-fixes-and-decisions.md`](./03-fixes-and-decisions.md).

---

## Open WebUI wiring

Pulumi sets two env vars that make the integration **zero-touch** — admins
don't have to click through the UI to register MCP after every restart:

| Env var | Set in | Effect |
|---|---|---|
| `TOOL_SERVER_CONNECTIONS` | `aks-ai-openwebui.ts` (line ~94) | JSON array describing the MCP OpenAPI URL — Open WebUI auto-registers it as a tool server on every boot. |
| `DEFAULT_MODELS` | `aks-ai-openwebui.ts` (env section) | `phi3.5:3.8b` selected by default for every new chat for every user. |
| `ENABLE_PERSISTENT_CONFIG=False` | Same file | Forces env-driven config to win over UI-saved values. Without this, admins can drift config from the UI and a pod restart doesn't notice. |

The `TOOL_SERVER_CONNECTIONS` payload has a subtle shape requirement that bit
us once — `url` must be the **base URL** and `path` is the relative location of
the OpenAPI spec. The fix and explanation are in
[`03-fixes-and-decisions.md`](./03-fixes-and-decisions.md#fix-2--tool_server_connections-url-shape).

### Other Open WebUI hardening (already wired)

- `ANONYMIZED_TELEMETRY=False`
- `DO_NOT_TRACK=1`
- `SCARF_NO_ANALYTICS=true`
- `WEBUI_VERSION_CHECK_ENABLED=False`
- `OPENAI_API_BASE_URL=http://ollama.ai-platform.svc.cluster.local:11434/v1`
- `startupProbe` with a 5-minute budget (Alembic migrations + langchain imports
  take 2–3 min the first time)
- `NetworkPolicy open-webui-lockdown` — egress dropped except DNS + same-namespace

---

## Testing strategy

`make ci` chains every layer below; all 26 tests + smoke pass before
`docker buildx push`.

| Layer | File | What's locked down |
|---|---|---|
| Unit (helpers) | `tests/test_cost_helpers.py` | `_pick_column_index` (column drift → 502), `_cached` (hit/miss/expiry), `_call_with_retry` (429 + `Retry-After`, exponential backoff, max-attempts), `_raise_for_cost_error` (mapping) |
| ASGI (FastAPI in-process) | `tests/test_app.py` | `/openapi.json` contains every expected path; every `operation_id` is stable; `/health` does **zero** Azure I/O; subscription info handles missing tenant; cost recs sort by savings + filter by impact; cache prevents redundant SDK calls; 429 surfaces as 429 to the HTTP client |
| Container smoke | `Makefile` `smoke` target | Built image actually boots; `/health` 200; `/openapi.json` lists exactly the production paths |

```bash
cd mcp-server
make help      # list targets
make test      # 26 tests, ~3s, no Azure
make smoke     # build + curl /health + /openapi.json in a real container
make ci        # everything above; gate before docker-push
```

### What the tests deliberately do NOT do

- No real Azure calls. Every Azure SDK client is monkey-patched in `conftest.py`.
- No image registry calls. `make smoke` builds locally; `make docker-push`
  is a separate target.
- No Pulumi calls. The infra layer is reviewed by Pulumi preview, not pytest.

---

## Build & ship workflow

```bash
cd mcp-server

# 1) gate
make ci                                    # tests + container smoke

# 2) docker hub credentials (one-time per shell; stored in Key Vault)
DOCKER_USER=$(az keyvault secret show --vault-name eap-common-kv-01 \
  --name docker-login-name --query value -o tsv | awk '{print $NF}')
DOCKER_PASS=$(az keyvault secret show --vault-name eap-common-kv-01 \
  --name docker-login-access-key --query value -o tsv)
echo "$DOCKER_PASS" | docker login -u "$DOCKER_USER" --password-stdin

# 3) cross-build amd64 (we're on Apple Silicon) and push
make docker-push                           # tag = current :0.1.0 in Makefile

# 4) roll the cluster pod onto the new image
kubectl -n ai-platform rollout restart deployment mcp-server
kubectl -n ai-platform rollout status   deployment mcp-server --timeout=3m
```

`imagePullPolicy: Always` (set in `aks-ai-mcp.ts`) makes step 4 actually pull
the new image even though the tag (`:0.1.0`) hasn't moved. Without that, the
kubelet reuses its cached layer and your fix never runs in production. See
[Fix #3](./03-fixes-and-decisions.md#fix-3--imagepullpolicy--ifnotpresent--always)
for the war story.
