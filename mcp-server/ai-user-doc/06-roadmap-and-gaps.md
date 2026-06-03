# 06 · Roadmap & Known Gaps

Things that are **intentionally not done yet** and what they'd cost to add.
Sorted roughly by value-per-effort.

- [Short-term gaps (quick wins)](#short-term-gaps-quick-wins)
- [Mid-term — the AI platform proper](#mid-term--the-ai-platform-proper)
- [Long-term — productisation](#long-term--productisation)
- [Explicit non-goals](#explicit-non-goals)

---

## Short-term gaps (quick wins)

### More FinOps tools (~½ day each, same shape as existing)

| Tool | What it answers | API |
|---|---|---|
| `get_underutilised_vms` | "Which VMs are running but barely used?" | Resource Graph + Azure Monitor metrics (last-30-day CPU avg) |
| `get_reservation_recommendations` | "Should we buy RIs/Savings Plans? For what?" | `azure-mgmt-consumption` `reservation_recommendations.list()` |
| `list_unused_public_ips` | "Any IPs we're paying for but not attached?" | Resource Graph KQL — same shape as `find_orphaned_disks` |
| `get_spend_by_resource_group` | "Which RG burned the most last month?" | Cost Management query grouped by `ResourceGroupName` |
| `forecast_monthly_spend` | "How much will we end the month at?" | Cost Management `forecast` endpoint |

Pattern is well-established: drop a new module in `app/tools/`, define a router
with `operation_id="..."`, include in `main.py`, add an ASGI test. The
container smoke + OpenAPI test will lock down the new path automatically.

### More SecOps tools

| Tool | What it answers |
|---|---|
| `get_compliance_score` | Defender for Cloud regulatory compliance % per standard |
| `list_just_in_time_vms` | Which VMs have JIT enabled |
| `list_security_recommendations` | Advisor `Category eq 'Security'` (parallel to Cost recommendations we already shipped) |

### Larger / better tool-using model

phi3.5:3.8b is the current Microsoft/US-origin CPU PoC model. It works, but you still need to
hand-hold prompts (`"Use the X tool and quote the summary"`). Two paths:

| Path | What it costs |
|---|---|
| **Larger CPU model** (`llama3.1:8b` or `gemma2:9b`) | More RAM/CPU pressure on `worker01`. Worth testing only if latency is acceptable. |
| **GPU + KAITO** (`phi-3.5-mini-instruct` or similar) | An NCASv3_T4 vCPU quota grant in `centralindia`. Code is already wired (`enableAiPlatformKaitoInference`). Real $$ — keep GPU pool idle off-hours. |

### Dedicated AI node pool

Today AI pods sit on `worker01` alongside app workloads. A small `ai01` pool
with bigger OS disks (128 GiB) and a `workload=ai:NoSchedule` taint would
isolate noisy AI workloads from app pods. Pulumi change in `aks.ts` is ~20
lines.

### Continuous evaluation

`make ci` checks the build. Nothing checks the **answers**. A nightly job
that pings each tool, records `summary` fields, and diffs against a golden
fixture would catch:

- Azure API schema drift
- Model regressions (when we swap Phi for something else)
- Cache + retry behaviour going wrong silently

`pytest-recording` (VCR-style) is a natural fit.

---

## Mid-term — the AI platform proper

### Authentication for Open WebUI

Today: `aiPlatformOpenWebUiDisableAuth: false` → Open WebUI's built-in local
signup. Anyone with the URL + a willingness to register sees the chat.

Plan: federate Open WebUI to Microsoft Entra ID via OIDC. Two paths:

1. **Direct OIDC** to an Entra App Registration (a-la the existing
   `skyfleet.learnmecm.in` Keycloak federation in
   `pulumi-azure-app-registrations`). Wire env vars
   `OAUTH_CLIENT_ID/SECRET/PROVIDER_URL` in `aks-ai-openwebui.ts`.
2. **oauth2-proxy in front** of the HTTPRoute (like `skyfleet.learnmecm.in`).
   Heavier but reusable for non-OIDC backends.

(1) is the cheaper path for Open WebUI specifically since it natively supports OIDC.

### Multi-subscription

Hard-wired to one sub per MCP deployment via `AZURE_SUBSCRIPTION_ID` env.
Two shapes for multi-sub:

1. **Tool parameter.** Add `subscription_id` to each tool signature. Requires
   per-tool RBAC pre-flight check; the UAMI would need RBAC on every sub.
2. **MCP-per-sub.** Deploy multiple MCP instances on different hostnames
   (`ai-mcp-prod`, `ai-mcp-dev`). Open WebUI registers each as a separate tool
   server. Cleaner audit story, slightly heavier infra.

(2) is probably right — it preserves the "one MCP, one UAMI, one set of RBAC"
audit model.

### Visualisations beyond chat

Open WebUI shows text. For a "What's our cost trend over 6 months?" question
the model has to verbalise a chart. Two options:

1. **Tool returns image bytes** (`Content-Type: image/png`). Open WebUI
   handles this; MCP would need a chart-rendering tool (`matplotlib` /
   `plotly`).
2. **Separate dashboard service** (e.g. a Streamlit / Plotly Dash app on the
   same Envoy gateway, fed by the same MCP tools). Better UX, more code.

### Persistent cache (Redis) instead of in-process

Today each MCP pod has its own 5-minute cache. With 1 replica that's fine.
At ≥2 replicas you'd want a shared cache so the second pod doesn't re-hammer
Cost Management while the first has the answer cached. Drop-in: small Redis
on the same namespace, swap `_cached` to talk to it.

---

## Long-term — productisation

### Backups for Open WebUI's chat history

The `open-webui-data` PVC has the SQLite holding users and chat history.
Today: no backup. AKS Backup add-on (`isAksBackupRequired: true` in Pulumi)
would snapshot it daily.

### WAF on App Gateway

`isCreateWAF: false` in dev — flip on for prod. The MCP's `/openapi.json` is
read-only and public, but a baseline OWASP rule-set wouldn't hurt.

### Private Link for AGW backends

`isEnablePrivatelinkConnection: false` in dev. Locks the cluster down so that
AGW reaches it via Private Link rather than the public AKS API server. Not
strictly needed since AKS is API-server-public anyway in this stack, but the
pattern is there for a private-API-server hardening pass.

### Datadog / observability

The repo has Datadog MCP integration; the MCP server itself isn't
instrumented. Adding `opentelemetry-instrumentation-fastapi` would give
request traces and tool-call latency in Datadog.

### Long-running chat sessions (memory)

phi3.5:3.8b has a long context window, but local CPU inference is still latency-bound. Long FinOps deep-dives can blow past
that. Open WebUI's built-in memory feature is good enough for now; later we
might want a per-user vector store on a small Postgres for true cross-session
memory.

### Datadog / Sentry / structured logs for MCP

MCP currently logs via Python's standard logging to stdout. Datadog
auto-tails the pod log. For structured tracing across MCP→ARM, add
`opentelemetry-sdk` + `opentelemetry-exporter-otlp` and ship to whichever
backend the org standardises on.

---

## Explicit non-goals

| Idea | Why we're saying no |
|---|---|
| Write/mutate tools in MCP | Splits the security model. A separate "writer MCP" with its own UAMI and RBAC is the right shape — never reused with the read-only one. |
| Multi-cloud (AWS / GCP / OCI) | Different RBAC, different SDKs. A `gcp-mcp` and `aws-mcp` are siblings, not options on the same MCP. |
| Embedding chat content in tool responses | The tools return Azure state, never the user's prompt. Keep that boundary clean — it's what makes "no prompt ever leaves the cluster" provable. |
| Allowing Open WebUI to call ARM directly | Would defeat the whole privilege-separation design. MCP is the bottleneck, by design. |
| Making the public hostnames CDN-fronted | Right answer is "skip the public hostnames entirely and bind via private link / VPN" — not "wrap them in Cloudflare". |

---

## Where to file new items

Add a row to whichever section above fits, link to a tracking issue or PR, and
update [`02-implementation-notes.md`](./02-implementation-notes.md) when it
lands. Don't let this doc drift — short-term gaps that aren't tracked tend to
turn into "we should look into this someday" and get re-discovered every six
months.
