# 03 · Fixes & Decisions

Every production bug we hit during the PoC build, plus a note on **why the fix
is the way it is** — so the next person (or AI) doesn't re-debug the same
class of issue.

Each entry is structured:

> **Symptom** → **Root cause** → **Fix** → **Where it lives**

---

## Fix 1 · AI workloads scheduled on the system node pool

**Symptom.** `mcp-server`, `open-webui`, and `ollama` all landed on the `system`
node pool. The system pool's only job is to host kube-system add-ons (CoreDNS,
metrics-server, CSI). A 30 GiB OS disk + two multi-GB images one node away from
`DiskPressure` was a ticking time bomb.

**Root cause.** No `nodeSelector` on the AI Deployments. AKS uses the default
scheduler, and the `worker01` pool was sometimes more loaded than `system`, so
the scheduler picked system.

**Fix.** Every AI Deployment carries

```ts
nodeSelector: { agentpool: 'worker01' }
```

in its Pulumi spec. Plus `podAntiAffinity` between `ollama` and `open-webui` so
they never co-locate on the same 30 GiB node.

**Where.** `aks-ai-mcp.ts`, `aks-ai-openwebui.ts`, `aks-ai-ollama-cpu.ts`.

---

## Fix 2 · `TOOL_SERVER_CONNECTIONS` URL shape — silent 404s on every tool call

**Symptom.** Chat answered: *"It appears that there is an internal error with
the server, as indicated by the 404 Not Found error message."* No request ever
hit MCP. Open WebUI logs showed `HTTP error 404: {"detail":"Not Found"}`.

**Root cause.** Open WebUI's `TOOL_SERVER_CONNECTIONS` schema treats `url` as
the **base URL** of the tool server and `path` as the **relative path to the
OpenAPI spec**:

- It fetches the spec from `{url}/{path}` (`http://mcp-server/openapi.json`)
- It dispatches each tool call to `{url}{operation.path}`
  (`http://mcp-server/tools/costs/monthly`)

We had originally set `url=http://mcp-server.../openapi.json`, `path=""` — so
the spec fetch worked, but every tool call was sent to
`http://mcp-server/openapi.json/tools/costs/monthly` → 404.

**Fix.** Strip any trailing `/openapi.json` from the inbound URL and put it in
`path`:

```ts
const baseUrl = url
  .replace(/\/openapi\.json\/?$/i, '')
  .replace(/\/$/, '');
return JSON.stringify([{
  url: baseUrl,
  path: 'openapi.json',
  // ...
}]);
```

**Where.** `aks-ai-openwebui.ts` (lines ~94–110) and a comment-block right
above it for the next maintainer.

---

## Fix 3 · `imagePullPolicy: IfNotPresent` → `Always`

**Symptom.** Built a new MCP image with a bug fix, pushed to Docker Hub
overwriting `:0.1.0`, ran `kubectl rollout restart deployment mcp-server`. New
pod came up. Bug was still there.

**Root cause.** `imagePullPolicy: IfNotPresent` is the default for tagged
images. The kubelet sees the cached `:0.1.0` layer already on the node and
skips the pull. The "new" pod is the *old* code.

**Fix.** Set `imagePullPolicy: 'Always'` for MCP in Pulumi. This is a PoC
concession — production should pin to immutable digests (`@sha256:…`) or
per-build tags (`:0.1.0-rev42`) and flip back to `IfNotPresent` to save
Docker Hub round-trips.

**Where.** `aks-ai-mcp.ts` (container spec, line ~159) with an explainer
comment so it doesn't silently revert.

---

## Fix 4 · Cost Management 429s leaking out as opaque 502s

**Symptom.** `get_monthly_spend` answered the user with "Cost query failed:
… 429" wrapped as a 502 Bad Gateway. The LLM dutifully reported "the cost
service is broken" — but the real situation was a 30-second backoff window.

**Root cause.** `/providers/Microsoft.CostManagement/query` has a tight
per-subscription throttle. Two consecutive UI questions ("monthly spend" then
"top resources") often blew through it. Our exception handler caught
`HttpResponseError` generically and returned 502.

**Fix.** Three additions in `app/tools/costs.py`:

1. **In-process TTL cache** (`_cached`) — 5-minute key per scope+window. Most
   of the time you're not blocked because the second question hits the cache.
2. **Exponential backoff with `Retry-After` honoured** (`_call_with_retry`) —
   read the SDK's `response.headers['Retry-After']` if present, otherwise
   1 → 2 → 4 → 8 s capped at 30 s, up to 4 attempts.
3. **Status-code-preserving error mapper** (`_raise_for_cost_error`) — 429s
   propagate as HTTP 429 with the `Retry-After` header, so the LLM can quote
   "try again in N seconds" instead of "the service is dead".

```python
def _raise_for_cost_error(exc: Exception) -> NoReturn:
    if isinstance(exc, HttpResponseError) and exc.status_code == 429:
        retry_after = (exc.response.headers or {}).get("Retry-After")
        headers = {"Retry-After": retry_after} if retry_after else None
        raise HTTPException(status_code=429, headers=headers,
                            detail=f"Azure Cost Management throttled the request: {exc}")
    raise HTTPException(status_code=502, detail=f"Cost query failed: {exc}") from exc
```

**Where.** `mcp-server/app/tools/costs.py` plus the unit tests in
`tests/test_cost_helpers.py` that lock all of this in.

---

## Fix 5 · `cols.index("Cost")` raising `ValueError` → bare 500

**Symptom.** `get_top_resources_by_cost` returned a 500 for some windows. The
LLM reported "the service is broken" with no useful detail.

**Root cause.** The Cost Management response column is sometimes `Cost`,
sometimes `PreTaxCost`, depending on the offer type. The old code did
`cols.index("Cost")` directly — if neither name was present, Python's `list.index`
raised `ValueError`, FastAPI mapped it to a generic 500.

**Fix.** A small helper `_pick_column_index(cols, candidates) -> int` that
walks the candidate list and raises a structured `HTTPException(502)` with the
*actual* column names in the payload:

```python
def _pick_column_index(cols: list[str], candidates: tuple[str, ...]) -> int:
    for c in candidates:
        if c in cols:
            return cols.index(c)
    raise HTTPException(
        status_code=502,
        detail=f"Cost response missing all of {candidates!r}; got columns {cols!r}",
    )
```

Now the LLM can quote *"Cost response is missing the expected column — Azure
returned PreTaxCostUSD instead. This is upstream, not a tool bug."*

**Where.** `mcp-server/app/tools/costs.py` + tests in `test_cost_helpers.py`.

---

## Fix 6 · `uvicorn --no-access-log` made tool-routing bugs invisible

**Symptom.** While debugging Fix #2 above, we needed to see *which path* Open
WebUI's dispatcher was actually hitting on MCP. Logs were silent.

**Root cause.** The Dockerfile launched uvicorn with `--no-access-log`. Saved a
few CPU cycles, hid the bug entirely.

**Fix.** Removed `--no-access-log`. Cost is negligible — one line per request
on a single-replica read-only API.

**Where.** `mcp-server/Dockerfile` (CMD line).

---

## Fix 7 · `wget` not in container → couldn't smoke-test in-cluster

**Symptom.** Tried `kubectl exec` into Open WebUI with `wget http://mcp-server.../health`.
`wget: not found`. Same with `curl` (Open WebUI's base image is minimal).

**Fix.** Use `python -c "import urllib.request; …"` instead — Python is in
every image we care about. This is now the documented pattern in
[`05-operations.md`](./05-operations.md).

---

## Fix 8 · Open WebUI `CrashLoopBackOff` on every cold start

**Symptom.** Open WebUI pod restarted every ~60 seconds on a fresh deploy,
never serving traffic.

**Root cause.** Open WebUI does Alembic migrations + langchain imports +
uvicorn warm-up on first boot. On `Standard_DS2_v2` (2 vCPU) this takes 2–3
minutes. Liveness probe (default 30 s grace) declared it dead long before then.

**Fix.** Add a dedicated `startupProbe` with a 5-minute budget. Once it
passes, the liveness probe takes over with the normal cadence. AKS guarantees
liveness is never run while startup is still in-flight.

```ts
startupProbe: {
  httpGet: { path: '/health', port: 8080 },
  periodSeconds: 10,
  failureThreshold: 30,   // 5 min budget
},
```

**Where.** `aks-ai-openwebui.ts`.

---

## Fix 9 · `Subscription` SDK model doesn't expose `tenant_id`

**Symptom.** Right after shipping `get_subscription_info`, a live call to
`/tools/account/info` returned **500 Internal Server Error**:

```
AttributeError: 'Subscription' object has no attribute 'tenant_id'
```

**Root cause.** The `azure-mgmt-subscription` SDK model `Subscription` exposes
`display_name`, `state`, `subscription_id`, etc., but **not** `tenant_id`. The
tenant lives on the **credential**, not the subscription — which makes sense:
one credential can hold many subscriptions all in the same tenant.

**Fix.** Read `AZURE_TENANT_ID` from env (it's injected by AKS workload
identity). Added a `tenant_id()` helper to `app/auth.py` parallel to
`subscription_id()`. Returns `None` (not raise) when missing — the
local-laptop fallback path doesn't have this env var, and the LLM can quote
"tenant unknown" honestly rather than crashing the tool.

```python
def tenant_id() -> str | None:
    return os.environ.get("AZURE_TENANT_ID") or None
```

**Where.** `mcp-server/app/auth.py`, `mcp-server/app/tools/account.py`. Test
that locks both happy path + missing-env path is in `tests/test_app.py`.

---

## Fix 10 · Open WebUI said "I don't have access to the account"

**Symptom.** User asked *"Give me the subscription id and name"*. The model
responded *"I don't have access to the account"*. Spent time checking RBAC —
turns out it was fine.

**Root cause.** There was **no tool** that returned subscription metadata.
The LLM correctly refused to make one up, but the phrasing made it look like
an auth failure.

**Fix.** Added `get_subscription_info` (`/tools/account/info`). Returns id,
display name, tenant id, state, plus a one-sentence `summary` the model can
quote verbatim.

**Lesson.** If the LLM says "I don't have access" → check the `/openapi.json`
spec FIRST. Missing tools look identical to missing permissions from the
model's perspective.

**Where.** `mcp-server/app/tools/account.py`.

---

## Fix 11 · "Give me FinOps suggestions" had no tool

**Symptom.** User asked for FinOps advice. The LLM hallucinated generic tips
("right-size your VMs, use reserved instances…") with no Azure-specific data.

**Root cause.** Same as Fix 10 — no tool. The LLM has no way to know what
Azure Advisor has already flagged for *this* subscription.

**Fix.** Added `get_cost_recommendations` (`/tools/costs/recommendations`).
Calls `azure-mgmt-advisor` with `$filter=Category eq 'Cost'`, parses the
`extended_properties` for annual savings estimates, sorts by savings desc,
filters by impact rating.

```python
@router.get("/recommendations", operation_id="get_cost_recommendations", …)
def get_cost_recommendations(top: int = 15, min_impact: str = "Low"):
    raw = _cached(key=f"advisor-cost:{_scope()}", ttl_seconds=900, producer=…)
    # … sort by (savings desc, impact desc) …
    return { count, estimated_annual_savings_total, recommendations, summary }
```

**Special case.** Recommendations with no `resource_metadata` (sub-wide recs
like "Buy reserved instances") used to render as the recommendation's own
ARM GUID. Replaced that with `"(subscription-level)"` so the LLM has
something quotable.

**Where.** `mcp-server/app/tools/costs.py`.

---

## Fix 12 · Model + tool-server badge still showed "Private"

**Symptom.** Even after setting `BYPASS_MODEL_ACCESS_CONTROL=True` and
`USER_PERMISSIONS_FEATURES_DIRECT_TOOL_SERVERS=True`, the Open WebUI admin
panel kept showing the **phi3.5:3.8b** model and the **skyfleet-mcp** tool
server as `Private`. Non-admin users *could* actually use them (the bypass
flag works), but the badge made it look like the platform was admin-only.

**Root cause.** The Private/Public badge reflects each model/tool record's
stored `access_control` field in Open WebUI's SQLite DB. Two distinct
mechanisms exist:

1. **Runtime bypass** (env-driven, what we set) — overrides access checks
   for *every* user. Works. But the stored value is unchanged.
2. **Stored access_control** (per-record, only writable via the Admin UI
   or the `/api/v1/{models,tools}/{id}/access/update` REST endpoint) — this
   is what the UI badge reads.

There is **no** environment variable to seed `access_control: null` on
record creation, and `TOOL_SERVER_CONNECTIONS` does not include
`access_control` as a documented field (we had been speculatively setting
it; it is silently ignored by Open WebUI's loader).

**Fix.** Two halves:

1. **Env-driven half (Pulumi)** — left
   `BYPASS_MODEL_ACCESS_CONTROL=True` and
   `USER_PERMISSIONS_FEATURES_DIRECT_TOOL_SERVERS=True` in place. They are
   the functional safety net so the UI works for everyone *regardless* of
   the badge.
2. **One-time bootstrap (script)** — added
   `mcp-server/ai-user-doc/scripts/make-models-and-tools-public.sh`. The
   script takes an admin API key (generated once via Open WebUI →
   Settings → Account → API Keys), lists models + tools, and POSTs
   `{"access_control": null}` to each. Idempotent, runnable from any
   developer laptop, takes ~2 seconds.

**Why not in Pulumi.** The script needs an Open WebUI admin **API key**,
which can only be generated from inside Open WebUI itself — there's no
bootstrap-token env var. Wiring this as a Kubernetes Job would mean
materialising the API key as a K8s Secret and threading it through Pulumi
stack config; that's more risk surface than a one-time `./script.sh`.

**Where.** `mcp-server/ai-user-doc/scripts/make-models-and-tools-public.sh`
plus the runbook entry in `05-operations.md`.

---

## Fix 13 · Empty home screen — no idea what the chat could answer

**Symptom.** Fresh users landed on the Open WebUI home screen, saw no
suggested prompts (the generic Open WebUI defaults had been wiped), and
typed things like "hello" or "what can you do?" — the model would
hallucinate generic answers because nothing in the chat history told it
about the MCP tool set.

**Root cause.** Open WebUI's `DEFAULT_PROMPT_SUGGESTIONS` env var was unset.
Without it, the home screen shows zero suggestion cards on a clean DB.

**Fix.** Wired a curated 8-prompt FinOps + SecOps catalogue into the
Pulumi Open WebUI module:

```typescript
const DEFAULT_FINOPS_PROMPT_SUGGESTIONS = [
  { title: ['Monthly spend', 'this month so far'], content: '… get_monthly_spend …' },
  { title: ['Top cost drivers', 'biggest line items'], content: '… get_top_resources_by_cost …' },
  { title: ['Advisor savings', 'FinOps recommendations'], content: '… get_cost_recommendations …' },
  { title: ['Orphaned disks', 'cleanup candidates'], content: '… find_orphaned_disks …' },
  { title: ['Which subscription', 'identity + tenant'], content: '… get_subscription_info …' },
  { title: ['Resource inventory', 'what is running'], content: '… count_resources_by_type …' },
  { title: ['Defender posture', 'secure score'], content: '… get_secure_score …' },
  { title: ['Security alerts', 'active high-severity'], content: '… list_security_alerts …' },
];
```

Each card name maps 1:1 to an MCP `operation_id`, and the prompt body
explicitly instructs the LLM to call that tool and quote its `summary`
field — so the first click already exercises the chain `prompt → LLM →
MCP → Azure → response`. The catalogue is overridable per stack via the
`promptSuggestions` arg on `deployOpenWebUi`.

**Where.** `pulumi-azure-infra/aks-ai-openwebui.ts` (the
`DEFAULT_FINOPS_PROMPT_SUGGESTIONS` constant and the
`DEFAULT_PROMPT_SUGGESTIONS` env var hookup, gated on
`ENABLE_PERSISTENT_CONFIG=False`).

---

## Decision · Why phi3.5:3.8b on Ollama-CPU (not GPT or KAITO)

**Why not OpenAI/Azure OpenAI?** They're external services. Prompts and
responses would leave the cluster. The whole point of this stack is "no chat
content ever flows out."

**Why not KAITO + GPU?** KAITO is wired (`aks-kaito-workspace.ts`,
`enableAiPlatformKaitoInference`) but **blocked on a vCPU quota increase**
(`Standard_NCASv3_T4` family in `centralindia`). When the quota lands, flip
two Pulumi knobs and the platform routes to KAITO instead of Ollama. Until
then, GPU nodes would idle and burn money.

**Why phi3.5:3.8b on CPU?** It gives a stronger Microsoft/US-origin enterprise
story than Qwen while still fitting comfortably on the upgraded `Standard_D4ds_v5`
worker (4 vCPU / 16 GiB RAM / 128 GiB OS disk). It is slower than the old
1.5B Qwen model, but better aligned for management demos and private Azure PoC use.
Cost is still **$0 incremental**
— it runs on the existing worker pool.

**Cost ceiling.** Total monthly run-rate for the AI surface today is just the
extra ~30% CPU+RAM headroom we provisioned on `worker01`. No SKU upgrades, no
GPU SKUs, no model API fees.

---

## Decision · Why `ENABLE_PERSISTENT_CONFIG=False`

Open WebUI persists every admin-UI change to a SQLite DB on its PVC. After
first boot, env-var configuration is **ignored** in favour of whatever's in
the DB. So if anyone touches the tool-server list, default model, or any
config-editable knob from the UI, a pod restart silently restores the old
state.

For an environment we re-deploy from code, that's the wrong default.
`ENABLE_PERSISTENT_CONFIG=False` makes env vars authoritative on every pod
start — Pulumi is the single source of truth.

Caveat: user accounts, chat history, custom prompts (the user-data parts of
the SQLite) are untouched. We only disable persistence for *configuration*
keys.

---

## Decision · The 9 tools, all read-only

Every Azure SDK call in the MCP code is on a `.list()`, `.query()`, `.get()`,
or similar **read** method. There is **no** SDK method that mutates state
anywhere in the codebase. This is enforced by:

- The 4 UAMI roles being Reader-class (`Reader`, `Cost Management Reader`,
  `Security Reader`, `Monitoring Reader`). Azure RBAC refuses writes server-side.
- A grep of `app/tools/**` will find zero `.create_*`, `.update_*`,
  `.delete_*`, or `.begin_*` calls.

If a future tool needs to mutate, it should land in a **separate** MCP service
with its own UAMI, its own RBAC, and visible review of the "writer" tag in
the OpenAPI spec.
