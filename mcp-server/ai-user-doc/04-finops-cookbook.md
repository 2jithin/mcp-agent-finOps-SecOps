# 04 · FinOps & SecOps Chat Cookbook

Things you can actually type into <https://ai-webui.learnmecm.in/>, what tool
the model will call, and a sketch of the answer you should get.

> **Tip:** the compact phi3.5:3.8b CPU model behaves much better when the prompt
> explicitly says "use the X tool and quote the summary field". The prompts
> below are written that way. Even with a larger model, freeform
> phrasing will work too.

- [Subscription & identity](#subscription--identity)
- [Spend & cost trends](#spend--cost-trends)
- [FinOps suggestions](#finops-suggestions)
- [Resource inventory](#resource-inventory)
- [Security posture](#security-posture)
- [Recipes — chaining multiple tools in one turn](#recipes--chaining-multiple-tools-in-one-turn)
- [Limitations — what the bot can't do](#limitations--what-the-bot-cant-do)
- [Troubleshooting](#troubleshooting)

---

## Subscription & identity

| Prompt | Tool called | What you get back |
|---|---|---|
| *"Use the `get_subscription_info` tool and quote the summary field."* | `get_subscription_info` | `"This MCP is connected to Azure subscription 'EAP Sandbox' (id=6c389f01-…, state=Enabled)."` |
| *"Which Azure subscription is this MCP wired to?"* | `get_subscription_info` | Same, paraphrased. |
| *"What's the tenant id?"* | `get_subscription_info` | Tenant id from the response, e.g. `0ae51e19-07c8-4e4b-bb6d-648ee58410f4`. |

### Why this works now (it didn't before)

Before we shipped `get_subscription_info` the model answered *"I don't have
access to the account"* because no tool exposed subscription metadata. See
[Fix #10](./03-fixes-and-decisions.md#fix-10--open-webui-said-i-dont-have-access-to-the-account).

---

## Spend & cost trends

| Prompt | Tool called | Sample summary |
|---|---|---|
| *"Use the `get_monthly_spend` tool and quote the summary field."* | `get_monthly_spend` | `"MTD subscription cost is 42.10 USD (as of 2026-05-14)."` |
| *"How much have we spent month-to-date?"* | `get_monthly_spend` | Same. |
| *"What are the top 5 most expensive resources this week?"* | `get_top_resources_by_cost` `?days=7&top=5` | `"Top 5 resources cost 28.41 USD over the last 7 days; the single biggest spender is 'dev-mvp-aks-…' at 14.22."` |
| *"Top 10 cost drivers in the last 30 days."* | `get_top_resources_by_cost` `?days=30&top=10` | Sorted list + summary. |

### Things to know

- **Currency** is whatever Cost Management returns for the subscription — the
  tool doesn't FX-convert.
- **Resource IDs in `top-resources`** are full ARM IDs in the array; the
  `summary` strips them to short names for the LLM's convenience.
- **Throttling.** Cost Management's `/query` API has a tight per-subscription
  throttle. If you fire several spend questions in quick succession, the second
  hits the in-process cache (5 min TTL). If the cache misses and Azure 429s,
  the tool retries up to 4 times with backoff and honours `Retry-After`.
- **Recency.** Cost data is **24-48 h delayed** by Azure. "Today's spend" is
  literally not knowable until tomorrow.

---

## FinOps suggestions

| Prompt | Tool called | Sample summary |
|---|---|---|
| *"Use the `get_cost_recommendations` tool with `min_impact=Low` and summarise the top opportunities."* | `get_cost_recommendations` | `"Advisor returned 1 cost recommendation(s) … Top issue: 'Consider Spot nodes for workloads that can handle interruptions' on 'dev-mvp-aks-cluster-blue-01' (Medium impact)."` |
| *"What does Azure Advisor recommend we do to save money?"* | `get_cost_recommendations` | Same. |
| *"Any high-impact FinOps suggestions?"* | `get_cost_recommendations?min_impact=High` | Filtered list. Returns `count: 0` summary if none. |
| *"Are there any unattached disks costing us money?"* | `find_orphaned_disks` | `"Found 3 unattached disks totalling 256 GB; estimated wasted spend ≈ $12.80/month."` |

### Recommendation payload shape

```json
{
  "count": 1,
  "estimated_annual_savings_total": 0.0,
  "currency": "USD",
  "recommendations": [{
    "impact": "Medium",
    "problem": "Consider Spot nodes for workloads that can handle interruptions",
    "solution": "Consider Spot nodes for workloads that can handle interruptions",
    "resource": "dev-mvp-aks-cluster-blue-01",
    "estimated_annual_savings": null,
    "currency": "USD",
    "last_updated_utc": "2026-05-13T12:11:33+00:00"
  }],
  "summary": "Advisor returned 1 cost recommendation(s) …"
}
```

- `estimated_annual_savings` is `null` for recs without a savings estimate
  (license / policy recs). Recs with savings (right-sizing, reservations,
  idle resources) report a number; the tool sums them into
  `estimated_annual_savings_total`.
- `resource = "(subscription-level)"` for sub-wide recs like "Buy reserved
  instances". This used to be an opaque GUID — see
  [Fix #11](./03-fixes-and-decisions.md#fix-11--give-me-finops-suggestions-had-no-tool).

---

## Resource inventory

| Prompt | Tool called | Sample summary |
|---|---|---|
| *"Use `count_resources_by_type` and list the top types."* | `count_resources_by_type` | `"Subscription has 84+ resources across 17 types. Top: microsoft.network/networkinterfaces (12), microsoft.compute/disks (10), microsoft.storage/storageaccounts (7)."` |
| *"How many VMs do we have?"* | `list_resources?type_filter=virtualMachines` | `"Returned 6 of 6 resources matching 'virtualMachines'. Full result set."` |
| *"Show every resource in resource group 'dev-mvp-aks-blue-rg-01'."* | `list_resources?resource_group=dev-mvp-aks-blue-rg-01` | Filtered list. |
| *"List managed disks."* | `list_resources?type_filter=managedClusters` | Filtered list. |

`list_resources` always reports `truncated: true|false` so the model can
honestly say "5 of 47 — refine the filter to see the rest."

---

## Security posture

| Prompt | Tool called | Sample summary |
|---|---|---|
| *"What's our Defender for Cloud secure score?"* | `get_secure_score` | `"Defender for Cloud secure score is 72.3% (37/51)."` |
| *"Any active security alerts above Medium?"* | `list_security_alerts?min_severity=Medium` | `"3 active alerts ≥ Medium: 1 High, 2 Medium. Most recent: 'Suspicious sign-in from new location'."` |
| *"Critical alerts only."* | `list_security_alerts?min_severity=High` | Filtered list. |

- The tool deliberately strips ARM resource paths to **short names** and never
  returns secrets or asset internals — the LLM gets enough to name the
  affected resource but not enough to leak it via prompt history.
- If Defender isn't enabled in the subscription, `get_secure_score` returns
  HTTP 404 with a clear message; the LLM will surface "Defender doesn't seem
  enabled yet".

---

## Recipes — chaining multiple tools in one turn

The small model handles 2–3 tool calls in one chat well; beyond that, ask
two questions in two turns.

### Recipe 1 · "Where's our money going and how do we save?"

```
You: Use get_monthly_spend, then get_top_resources_by_cost with days=30, then
     get_cost_recommendations. Quote the summary of each.
```

Triggers all three tools in sequence. Final answer is a 4-line bullet:

- MTD spend
- Top resource(s) consuming it
- Advisor's recommended actions (with savings estimate when present)
- Any unattached disks (if `find_orphaned_disks` was added to the prompt)

### Recipe 2 · "Which subscription are we talking about, and what's the picture?"

```
You: Use get_subscription_info first, then get_monthly_spend, then list 3
     security alerts at Medium or above. Quote summaries.
```

The model will lead with subscription identity (so the user knows the answer
isn't from a wrong sub), then numbers.

### Recipe 3 · "Cleanup hit-list"

```
You: Run find_orphaned_disks then get_cost_recommendations with min_impact=High.
     Build a prioritised cleanup list.
```

Useful before a billing review meeting. Output is two ranked sections — disks
you can delete now, and Advisor recs to act on.

---

## Limitations — what the bot can't do

| Want | Status | Reason |
|---|---|---|
| Right-size a VM for you | ❌ | All UAMI roles are Reader-class. No write tools exist. Intentional. |
| Delete an orphan disk for you | ❌ | Same as above. |
| Pull a graph / chart | ❌ today | Open WebUI doesn't render images from tool responses. Would need a separate viz tool. |
| Query a specific resource group's actual cost | ⚠️ partial | `get_top_resources_by_cost` is whole-subscription. RG-scoped cost = a future tool (see roadmap). |
| Ask about non-Azure resources | ❌ | The MCP is Azure-only. Different clouds → different MCPs. |
| Multi-subscription | ❌ today | Hard-wired to one sub per MCP deployment. Multi-sub = a future change. |
| Forecast next month's spend | ❌ today | Easy to add — Cost Management has `forecast`; not exposed yet. |
| Set a budget alert | ❌ | Write-side; explicitly out of scope. |

If you really need a write action, the answer is **"run an `az` command
yourself"** — the bot is intentionally a read-only adviser.

---

## Troubleshooting

### The model says "404 Not Found" / "the service is broken"

If you see this *now* it's almost certainly an MCP rollout in flight. Wait
30 s and retry. If it persists, see [`05-operations.md`](./05-operations.md).

### The model says "I don't have access"

Means **a tool is missing**, not RBAC. Check `/openapi.json`:

```bash
kubectl -n ai-platform exec deploy/open-webui -- python -c "
import urllib.request, json
spec = json.loads(urllib.request.urlopen(
    'http://mcp-server.ai-platform.svc.cluster.local/openapi.json',
    timeout=10).read())
print(sorted({m.get('operationId') for p in spec['paths'].values() for m in p.values()
              if isinstance(m, dict) and m.get('operationId')}))
"
```

If the operation you expected is not in the list, that's the bug. See
[Fix #10](./03-fixes-and-decisions.md#fix-10--open-webui-said-i-dont-have-access-to-the-account).

### The model invents a number

phi3.5:3.8b is still a compact local model. If the prompt is fuzzy ("what's our
spend?") it may free-associate. Force it to use a tool:

> *"Use the `get_monthly_spend` tool **and quote the summary field**."*

The `summary` field is the literal LLM-quotable answer for every tool.

### Cost answer feels stale

It is. Azure Cost Management has 24–48 h ingestion lag plus an additional 5
min MCP-side cache. "Today's spend" doesn't exist as a meaningful number yet.

### Tool answers are wildly different in two consecutive chats

You probably hit the cache miss/hit boundary, or a 429 retry kicked in. The
TTL is 5 min for cost, 15 min for Advisor; identical questions inside that
window return identical numbers. Outside it, a new query lands and can show
small drift from Azure's own re-aggregation.
