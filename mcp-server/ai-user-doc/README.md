# Skyfleet Private AI Platform — User & Engineering Docs

> **Goal:** answer FinOps & SecOps questions in a private, in-cluster chat without
> any prompt, response, or Azure-state data leaving the AKS cluster.

This folder is the **review-friendly** version of everything we built around the
private AI platform on AKS. Each document is short, focused, and stands alone.

| # | File | When to read |
|---|---|---|
| 0 | This file | Map of the docs. Start here. |
| 1 | [`01-architecture.md`](./01-architecture.md) | End-to-end architecture, **network isolation diagrams**, identity flow, pod placement. |
| 2 | [`02-implementation-notes.md`](./02-implementation-notes.md) | What was actually built — components, file map, tool catalog, test layers. |
| 3 | [`03-fixes-and-decisions.md`](./03-fixes-and-decisions.md) | Every production bug we hit + why each fix is the way it is. The "we already debugged this" memory. |
| 4 | [`04-finops-cookbook.md`](./04-finops-cookbook.md) | Chat prompts you can paste, mapped to the MCP tool they trigger and a sample answer. |
| 5 | [`05-operations.md`](./05-operations.md) | Day-2 runbook: rebuild + push the image, roll pods, smoke-test, tear-down. |
| 6 | [`06-roadmap-and-gaps.md`](./06-roadmap-and-gaps.md) | What's intentionally not done yet and what's next. |

---

## 30-second tour

```
┌─────────────┐  HTTPS  ┌────────────┐  HTTP   ┌───────────────────────────┐
│  Browser    │ ──────▶ │ App Gateway │ ──────▶ │ Envoy Gateway → Open WebUI │
└─────────────┘ *.learn │ 20.204.x.x │         │      │             │       │
                mecm.in └────────────┘         │      ▼             ▼       │
                                               │   Ollama        MCP        │
                                               │  (phi3.5:3.8b)   │         │
                                               │                  │         │
                                               │  ┌───────────────┘         │
                                               │  ▼                         │
                                               │  Azure ARM (Reader-only,   │
                                               │  Workload Identity)        │
                                               └───────────────────────────┘
                                                     AKS Private Cluster
```

- **Chat traffic** stays inside `ai-platform` namespace — enforced by a
  `NetworkPolicy` egress lockdown, not just config.
- **Azure reads** happen only from the MCP pod, via AKS Workload Identity
  federation to a UAMI with 4 Reader-class roles at subscription scope.
- **No client secrets** stored anywhere in the cluster or in env vars.

Full diagrams in [`01-architecture.md`](./01-architecture.md).

## Public surface (the only things on the internet)

| URL | What it is |
|---|---|
| `https://ai-webui.learnmecm.in/` | Open WebUI chat |
| `https://ai-mcp.learnmecm.in/openapi.json` | MCP tool spec (read-only) |
| `https://ai-mcp.learnmecm.in/health` | Liveness ping |
| `https://ai-mcp.learnmecm.in/docs` | Swagger UI for the tools |

Everything else (Ollama, the model weights cache, the MCP→ARM auth, pod-to-pod
chat traffic) is reachable only from inside the cluster.

## How to use these docs

- **Reviewing the PR?** Read `01-architecture.md` then `03-fixes-and-decisions.md`.
- **Trying to chat with the bot?** Read `04-finops-cookbook.md`.
- **Pulled on-call?** Read `05-operations.md`.
- **Want to extend it?** Read `02-implementation-notes.md` then
  `06-roadmap-and-gaps.md`.

## Single source of truth

Lower-level operational reference (Pulumi knobs, raw kubectl commands, first-time
sandbox bootstrap) is in
[`../../pulumi-azure-infra/docs/AI_PLATFORM_SANDBOX.md`](../../pulumi-azure-infra/docs/AI_PLATFORM_SANDBOX.md).
The docs in *this* folder are the **explanation** of that runbook — why each piece
exists and how the parts fit together.
