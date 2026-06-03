# Skyfleet MCP — Private FinOps & SecOps tools for Azure

> Wider context (cluster, hostnames, identity, Pulumi knobs):
> see [`../pulumi-azure-infra/docs/AI_PLATFORM_SANDBOX.md`](../pulumi-azure-infra/docs/AI_PLATFORM_SANDBOX.md).

A small FastAPI service that exposes **read-only Azure tools** (Cost
Management, Resource Graph, Defender for Cloud) to the in-cluster Open WebUI
chat. The LLM calls these tools to answer questions like:

- *"How much have we spent this month?"*
- *"Top 10 most expensive resources right now."*
- *"Any unattached disks costing us money?"*
- *"What's our Defender secure score?"*
- *"Show active high-severity security alerts."*

## Trust boundary

```
Open WebUI pod ──HTTP──> MCP pod ──azure-mgmt SDK──> Azure ARM
                          │
                          └── runs as ServiceAccount `mcp-sa` (ai-platform ns)
                              └── federated to UAMI `dev-mvp-aks-cluster-blue-01-mcp-id`
                                  └── 4 RBAC roles at subscription scope:
                                      • Reader
                                      • Cost Management Reader
                                      • Security Reader
                                      • Monitoring Reader
```

No client secrets, no service-principal credentials, no PAT. Only the MCP
pod can talk to Azure — Open WebUI itself cannot.

## Tools

| Endpoint | `operation_id` (LLM-visible) | Purpose |
|---|---|---|
| `GET /tools/costs/monthly` | `get_monthly_spend` | MTD subscription spend |
| `GET /tools/costs/top-resources` | `get_top_resources_by_cost` | Top N resources by cost over N days |
| `GET /tools/resources/by-type` | `count_resources_by_type` | Inventory grouped by resource type |
| `GET /tools/resources/list` | `list_resources` | List individual resources (filter by type / RG) |
| `GET /tools/resources/orphaned-disks` | `find_orphaned_disks` | Unattached managed disks |
| `GET /tools/security/secure-score` | `get_secure_score` | Defender for Cloud secure score |
| `GET /tools/security/alerts` | `list_security_alerts` | Active Defender alerts (filterable) |

The OpenAPI spec is at `/openapi.json` and is what Open WebUI consumes.

## Local development & testing

A `Makefile` wraps the common workflows so you never have to remember the
exact `pip` / `pytest` / `docker` flags. Requires **Python 3.12+**
(`brew install python@3.12`) and Docker (Desktop or Colima) for the smoke
target.

```bash
cd mcp-server
make help          # list available targets
make test          # offline unit + ASGI tests (no Azure, ~3 s)
make run           # uvicorn against your `az login` subscription
make smoke         # build the image and curl /health + /openapi.json
make ci            # everything above; run this before `docker buildx --push`
```

### What the tests cover

`make test` exercises three layers — all four production bugs we hit
during the PoC are now regression-locked:

| Layer | File | Locks down |
|---|---|---|
| Helper unit tests | `tests/test_cost_helpers.py` | Column-name drift (`PreTaxCost`/`Cost`) → 502, not 500. TTL cache hit/miss/expiry. 429 retry with `Retry-After`. 429 → HTTP 429 (not 502). |
| FastAPI ASGI tests | `tests/test_app.py` | `/openapi.json` lists every tool path. `operation_id`s are stable so the LLM doesn't lose its tool vocabulary. Live 429 propagates `Retry-After` to the HTTP client. `/health` performs **zero** Azure I/O. |
| Container smoke (`make smoke`) | `Makefile` | Built image actually boots; `/health` responds; `/openapi.json` paths match what Open WebUI expects. Catches Dockerfile / entrypoint / port regressions that pass unit tests. |

If `make ci` is green, the image is safe to push.

### Live smoke against your subscription

Once you've run `make run`, the same shell commands work for an end-to-end
check against real data:

```bash
curl -s http://localhost:8080/health
curl -s http://localhost:8080/tools/costs/monthly | jq
curl -s "http://localhost:8080/tools/costs/top-resources?days=7&top=5" | jq
curl -s "http://localhost:8080/tools/resources/by-type?top=5" | jq
curl -s http://localhost:8080/tools/security/secure-score | jq
curl -s http://localhost:8080/openapi.json | jq '.paths | keys'
```

## Docker on Apple Silicon (before `docker buildx push`)

Install [Docker Desktop for Mac (Apple Chip)](https://docs.docker.com/desktop/setup/install/mac-install/) or [Colima](https://github.com/abiosoft/colima). For AKS you must build **linux/amd64** — use `make docker-push` or `docker buildx build --platform linux/amd64 ... --push` (see below).

## Local dev (optional: uv instead of pip / make)

If you prefer raw commands or use [uv](https://github.com/astral-sh/uv):

```bash
uv sync --extra dev && source .venv/bin/activate
pytest -v
az login
export AZURE_SUBSCRIPTION_ID="$(az account show --query id -o tsv)"
uvicorn app.main:app --reload --port 8080
```

## Build & push to Docker Hub

The container needs to target `linux/amd64` because AKS nodes are x86_64,
but you're probably building from an Apple Silicon Mac:

```bash
cd mcp-server

# One-time: enable buildx for multi-arch
docker buildx create --use --name skyfleet-builder 2>/dev/null || true

# Authenticate (uses creds you've stored in eap-common-kv-01)
DOCKER_USER=$(az keyvault secret show --vault-name eap-common-kv-01 \
  --name docker-login-name --query value -o tsv | awk '{print $NF}')
DOCKER_PASS=$(az keyvault secret show --vault-name eap-common-kv-01 \
  --name docker-login-access-key --query value -o tsv)
echo "$DOCKER_PASS" | docker login -u "$DOCKER_USER" --password-stdin

# Cross-build for amd64 and push in one step
docker buildx build \
  --platform linux/amd64 \
  --tag jithincm/skyfleet-mcp:0.1.0 \
  --tag jithincm/skyfleet-mcp:latest \
  --push \
  .
```

Image size lands around **150 MB** (python:3.12-slim + venv + app code).

## Wire into the cluster

In `pulumi-azure-infra/Pulumi.eap-dev.yaml`, set:

```yaml
eap.dev.skyfleet:aiPlatformMcpImage: "jithincm/skyfleet-mcp:0.1.0"
```

Then:

```bash
cd pulumi-azure-infra
pulumi up --stack eap-dev --yes
```

On apply, Pulumi will:

1. Delete the leftover placeholder HTTPRoute that currently serves
   `ai-mcp.learnmecm.in` (it was only there to keep AppGW probes green).
2. Create the MCP Deployment, Service, and HTTPRoute in the `ai-platform`
   namespace.
3. The HTTPRoute claims `ai-mcp.learnmecm.in` on the existing Envoy Gateway.

After ~1 min:

```bash
curl -s https://ai-mcp.learnmecm.in/health
# → {"status":"ok"}

curl -s https://ai-mcp.learnmecm.in/openapi.json | jq '.info.title'
# → "Skyfleet MCP — Azure FinOps & SecOps"
```

## Wire into Open WebUI

1. Open `https://ai-webui.learnmecm.in/` → sign in.
2. **Settings → Admin Panel → Tools** (or **Workspace → Tools** in newer
   versions).
3. Click **+ Add** → **OpenAPI / URL** → paste:
   ```
   http://mcp-server.ai-platform.svc.cluster.local/openapi.json
   ```
   (In-cluster DNS — never use the public hostname for tool calls; that
   would round-trip out through AppGW unnecessarily.)
4. Save. The 6 tools appear under `finops`, `resources`, and `secops`.
5. In a new chat, hit the wrench icon and enable the tools you want the
   model to consider.
6. Ask: *"What's our biggest cost driver this month and is there any
   wasted spend we should clean up?"* — the LLM should call
   `get_monthly_spend`, `get_top_resources_by_cost`, and
   `find_orphaned_disks` in sequence.

## Adding more tools

Drop a new module in `app/tools/`, define a router with `tags=[...]` and
`operation_id="..."` on each route, then `app.include_router(...)` from
`app/main.py`. The OpenAPI spec regenerates automatically and Open WebUI
re-imports on demand.

## Security checklist

- [x] No write operations — every Azure SDK call is on a `.list()` /
      `.query()` / `.get()` method
- [x] No secrets in env or files — all auth via workload identity federation
- [x] No outbound calls except to `*.azure.com` (RBAC enforced; no PII or
      chat content ever flows out)
- [x] Image runs as non-root UID 1001
- [x] Liveness/readiness probes hit `/health` only — no Azure I/O on probe
      paths
