# 01 · Architecture & Network Isolation

This document is the end-to-end picture. Four diagrams cover every interesting
boundary; the rest is just commentary on those diagrams.

- [End-to-end system diagram](#1-end-to-end-system)
- [Network isolation & trust zones](#2-network-isolation--trust-zones)
- [Chat sequence — one user query, end to end](#3-chat-sequence--one-user-query-end-to-end)
- [Identity flow — how MCP reaches Azure with no secrets](#4-identity-flow--workload-identity-federation)
- [Pod placement & node pools](#5-pod-placement--node-pools)

All diagrams are Mermaid; GitHub renders them inline.

---

## 1. End-to-end system

```mermaid
flowchart LR
    User([Browser User])
    DNS[Azure DNS<br/>*.learnmecm.in]
    TM[Traffic Manager<br/>skyfleet-mvp.tm…]
    AGW["Azure App Gateway<br/>PIP 20.204.203.205<br/>TLS terminator<br/>(wildcard *.learnmecm.in)"]

    subgraph cluster[AKS Cluster · dev-mvp-aks-cluster-blue-01 · centralindia]
        direction LR
        subgraph envoy_ns[ns · envoy-gateway-system]
            Envoy[Envoy Gateway<br/>Gateway API HTTPRoute]
        end
        subgraph ai_ns[ns · ai-platform · node pool worker01]
            OWUI[open-webui<br/>chat UI · :8080]
            Ollama[ollama<br/>phi-4-mini,phi-3.5-mini,qwen2.5:1.5b CPU · :11434]
            MCP[mcp-server<br/>FastAPI · :8080]
            SA[mcp-sa<br/>ServiceAccount<br/>+ workload-identity label]
        end
        subgraph kube_sys[ns · kube-system]
            DNS_kube[CoreDNS]
        end
        NetPol[(NetworkPolicy<br/>open-webui-lockdown<br/>egress = DNS + ai-platform only)]
    end

    subgraph azure_ctrl[Azure Control Plane]
        UAMI[UAMI<br/>dev-mvp-…-mcp-id<br/>clientId aaf6b4af-…]
        ARM[Azure ARM<br/>management.azure.com]
        OIDC[AKS OIDC issuer<br/>federated subject:<br/>system:serviceaccount:<br/>ai-platform:mcp-sa]
    end

    User -->|HTTPS<br/>ai-webui / ai-mcp .learnmecm.in| DNS
    DNS --> TM --> AGW
    AGW -->|HTTP backend<br/>10.x.x.x:80| Envoy
    Envoy -->|HTTPRoute<br/>ai-webui| OWUI
    Envoy -->|HTTPRoute<br/>ai-mcp| MCP
    OWUI -->|OpenAI API<br/>ClusterIP :11434| Ollama
    OWUI -->|"OpenAPI tools<br/>ClusterIP :80<br/>(TOOL_SERVER_CONNECTIONS)"| MCP
    MCP --- SA
    SA -.->|projected SA token<br/>/var/run/secrets/azure/tokens/| OIDC
    OIDC -.->|trust| UAMI
    MCP -.->|"Azure SDK<br/>(token from UAMI)"| ARM
    NetPol -.enforces.- OWUI

    classDef public fill:#fee,stroke:#c00
    classDef private fill:#eef,stroke:#06f
    classDef azure fill:#cef,stroke:#069
    class User,DNS,TM,AGW public
    class OWUI,Ollama,MCP,SA,Envoy,DNS_kube private
    class UAMI,ARM,OIDC azure
```

### Why this shape

- **Single TLS terminator (App Gateway).** Wildcard `*.learnmecm.in` cert lives
  there. Inside the cluster everything is plain HTTP — there is no MITM concern
  because the pod network is private.
- **Envoy Gateway (not Ingress NGINX).** Gateway API is the upstream-blessed
  successor to Ingress; we adopted it during the migration. Each public hostname
  is an `HTTPRoute` referencing the same Envoy `Gateway` listener.
- **Two distinct in-cluster Services for chat vs tools.** Open WebUI talks to
  Ollama for inference, and to MCP for tools. The model never sees Azure
  credentials and MCP never sees a chat prompt — they're orthogonal.
- **MCP is the only path to Azure.** Open WebUI cannot reach `management.azure.com`
  (proven by the egress NetworkPolicy below). Even if a future tool plug-in
  tried to call ARM directly, it would be dropped at the dataplane.

---

## 2. Network isolation & trust zones

This is the **important diagram** for the "not shared / public-isolated"
requirement. Each coloured box is a trust zone; arrows that cross zones are the
only places a security boundary is enforced.

```mermaid
flowchart TB
    subgraph zone_public["🌐 Zone PUBLIC — open internet"]
        Browser([Browser User<br/>any source IP])
    end

    subgraph zone_az_pub["🟦 Zone AZURE-PUBLIC — Azure's TLS edge"]
        TM[Traffic Manager<br/>DNS-level routing]
        AGW["App Gateway<br/>PIP 20.204.203.205<br/>TLS terminator<br/>wildcard *.learnmecm.in<br/>(WAF off in dev — flip on for prod)"]
    end

    subgraph zone_cluster["🔒 Zone CLUSTER — AKS private overlay<br/>Azure CNI Overlay + Cilium dataplane + Cilium NetworkPolicy"]
        direction TB
        subgraph zone_envoy["L7 router · envoy-gateway-system"]
            Envoy[Envoy Gateway<br/>HTTPRoute by Host header]
        end
        subgraph zone_ai["Workloads · ai-platform"]
            direction LR
            OWUI[open-webui<br/>label: app=open-webui]
            Ollama[ollama<br/>label: app=ollama]
            MCP[mcp-server<br/>label: app=mcp-server]
        end
        subgraph zone_kube["System · kube-system"]
            CoreDNS[CoreDNS]
        end
        NP_egress[(NetworkPolicy<br/>open-webui-lockdown<br/>EGRESS deny-all except:<br/>• UDP/TCP 53 → kube-system<br/>• any → ai-platform)]
    end

    subgraph zone_azctrl["🟦 Zone AZURE-CONTROL — management plane"]
        ARM[ARM endpoints<br/>management.azure.com<br/>RBAC: Reader-class only]
        OIDC[AKS OIDC issuer<br/>token federation]
        UAMI[UAMI<br/>4 read-only RBAC roles<br/>at subscription scope]
    end

    Browser ==HTTPS== TM ==HTTPS== AGW
    AGW ==HTTP== Envoy
    Envoy --> OWUI
    Envoy --> MCP

    OWUI -->|"in-namespace<br/>ClusterIP only"| Ollama
    OWUI -->|"in-namespace<br/>ClusterIP only"| MCP
    OWUI -.->|DNS only| CoreDNS

    NP_egress -.enforces.- OWUI

    MCP -.->|"projected SA token<br/>↓ exchanged for AAD token"| OIDC
    OIDC -.trust.- UAMI
    MCP ==>|"Azure Mgmt SDK<br/>AAD token in Authorization hdr"| ARM
    ARM -.RBAC gates.- UAMI

    classDef pub fill:#fee,stroke:#c00,color:#000
    classDef azpub fill:#cdf,stroke:#06c,color:#000
    classDef priv fill:#dfd,stroke:#0a0,color:#000
    classDef azctrl fill:#fed,stroke:#c60,color:#000
    class Browser pub
    class TM,AGW azpub
    class Envoy,OWUI,Ollama,MCP,CoreDNS priv
    class ARM,OIDC,UAMI azctrl
```

### Zones, in order of trust

| #   | Zone                        | Reachable from                                      | Reaches                                                         | Auth/enforcement                                         |
| --- | --------------------------- | --------------------------------------------------- | --------------------------------------------------------------- | -------------------------------------------------------- |
| 1   | **PUBLIC** (internet)       | Anywhere                                            | TM/AGW only                                                     | DNS, TLS                                                 |
| 2   | **AZURE-PUBLIC** (TM + AGW) | PUBLIC                                              | Cluster backend pool                                            | TLS termination, optional WAF, App Gateway health probes |
| 3   | **CLUSTER** (AKS pods)      | AZURE-PUBLIC only (via AGW backend), and other pods | Other pods in same overlay; egress restricted per NetworkPolicy | CNI policy + Cilium                                      |
| 4   | **AZURE-CONTROL** (ARM)     | CLUSTER (only the MCP pod)                          | —                                                               | OIDC federation + Entra ID + Azure RBAC at sub scope     |

### What enforces each boundary

| Boundary     | Enforced by                                              | Where defined                                     |
| ------------ | -------------------------------------------------------- | ------------------------------------------------- |
| Public → AGW | DNS A record + AGW PIP                                   | `ag.ts`, Traffic Manager profile                  |
| AGW → Envoy  | AGW backend pool (private IP)                            | `ag.ts`, listener + HTTP settings                 |
| Envoy → pod  | HTTPRoute `hostnames:` + `backendRefs:`                  | `aks-ai-openwebui.ts`, `aks-ai-mcp.ts`            |
| Pod → pod    | Kubernetes Service + NetworkPolicy `open-webui-lockdown` | `aks-ai-openwebui.ts` (egress section, line ~344) |
| Pod → ARM    | Workload Identity federation + UAMI RBAC                 | `aks-ai-mcp.ts` (`READ_ONLY_ROLES`, line ~56)     |
| ARM action   | Azure RBAC role definitions                              | Microsoft-managed, immutable role IDs             |

### What this means in plain English

| If an attacker…                      | They get…                                                                                                                                                                       |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Compromises the open WebUI container | Read-only access to Ollama + MCP. **They cannot reach `management.azure.com`** — egress NetworkPolicy drops the packets.                                                        |
| Compromises the MCP container        | Read-only Azure access (4 Reader roles) — no write, no delete, no key extraction.                                                                                               |
| Steals the projected SA token        | The token is bound to `system:serviceaccount:ai-platform:mcp-sa`; it expires in 1h; it can only be exchanged at the AKS OIDC issuer. No reuse outside the cluster's federation. |
| Pulls the Docker image               | Source-equivalent of the FastAPI app and Azure SDK pins. **No credentials.**                                                                                                    |

---

## 3. Chat sequence — one user query, end to end

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant AGW as App Gateway
    participant EG as Envoy Gateway
    participant W as Open WebUI
    participant O as Ollama (phi3.5:3.8b)
    participant M as MCP server
    participant AAD as Entra ID (OIDC)
    participant ARM as Azure ARM

    U->>AGW: GET /chat<br/>(ai-webui.learnmecm.in)
    AGW->>EG: HTTP (TLS terminated)
    EG->>W: HTTPRoute → open-webui:80
    W->>U: chat UI (SvelteKit)

    U->>W: "What's our monthly spend?<br/>Any FinOps suggestions?"
    W->>O: POST /v1/chat/completions<br/>(prompt + tool list)
    O-->>W: tool_call: get_monthly_spend()
    W->>M: GET /tools/costs/monthly
    M->>AAD: token exchange<br/>(projected SA token → AAD)
    AAD-->>M: AAD access token (1h)
    M->>ARM: POST /providers/.../CostManagement/query
    ARM-->>M: { pretax_cost, currency, … }
    M-->>W: { value, currency, summary: "MTD … is $…" }
    W->>O: result → next turn

    O-->>W: tool_call: get_cost_recommendations()
    W->>M: GET /tools/costs/recommendations
    M->>ARM: GET /providers/Microsoft.Advisor/recommendations
    ARM-->>M: [recommendations]
    M-->>W: { count, recommendations, summary }
    W->>O: final summary turn
    O-->>W: assistant text
    W-->>U: streamed answer
```

The model is small (1.5B params, CPU). The chat coordinator (Open WebUI) is what
turns OpenAPI tool specs into concrete HTTP calls; the model only sees the tool
catalog and emits `tool_call(...)` instructions.

---

## 4. Identity flow — workload identity federation

```mermaid
flowchart LR
    SA["ServiceAccount<br/>ai-platform/mcp-sa<br/>annotation<br/>azure.workload.identity/client-id=aaf6b4af-…"]
    Pod[Pod: mcp-server<br/>label azure.workload.identity/use=true]
    TokenFile[("Projected token<br/>/var/run/secrets/azure/tokens/<br/>azure-identity-token<br/>(refreshed every 1h)")]
    OIDC[AKS OIDC issuer URL<br/>https://<cluster>.oic.prod-aks.azure.com]
    FIC[FederatedIdentityCredential<br/>subject = system:serviceaccount:<br/>ai-platform:mcp-sa<br/>audience = api://AzureADTokenExchange]
    UAMI[UAMI<br/>dev-mvp-…-mcp-id]
    AAD[Entra ID<br/>OAuth 2.0 token endpoint]
    Roles[Subscription-scope RBAC:<br/>• Reader<br/>• Cost Management Reader<br/>• Security Reader<br/>• Monitoring Reader]
    ARM[ARM API]

    SA --> Pod
    Pod --> TokenFile
    TokenFile -->|client_assertion| AAD
    OIDC -.federated trust.- FIC
    FIC --- UAMI
    UAMI --- Roles
    AAD -->|access_token<br/>aud=management.azure.com| Pod
    Pod -->|Bearer access_token| ARM
    ARM -.checks RBAC.- Roles
```

### Why workload identity (instead of a client secret)

| Approach                          | Where the secret lives                           | Rotation                                                            | Audit trail                                                        |
| --------------------------------- | ------------------------------------------------ | ------------------------------------------------------------------- | ------------------------------------------------------------------ |
| Service Principal + client_secret | Kubernetes Secret (or env var)                   | Manual / scheduled job                                              | Hard to attribute back to a workload                               |
| **Workload Identity (chosen)**    | Nowhere — short-lived token is fetched on demand | Automatic; tokens are 1-hour, projected SA token rotated by kubelet | Pod identity is the SA name; Azure activity logs the UAMI clientId |

There is **no client secret stored in the cluster** for MCP. If a pod is
compromised, the worst an attacker can do is read Azure for ~1 hour with the
exact RBAC the UAMI was granted — and deleting the pod kills the token.

---

## 5. Pod placement & node pools

```mermaid
flowchart TB
    subgraph cluster_pools[AKS Cluster - Node Pools]
        subgraph sys_pool["system pool · Standard_DS2_v2 · 30 GiB OS disk · 3 nodes"]
            CoreDNS[CoreDNS]
            Metrics[metrics-server]
            CSI[csi-* drivers]
            EnvoyP[envoy-gateway controller]
        end
        subgraph worker_pool["worker01 pool · Standard_DS2_v2 · 30 GiB OS disk · 1 node<br/>nodeSelector: { agentpool: worker01 }"]
            OWUI_w[open-webui]
            Ollama_w[ollama<br/>+ models PVC]
            MCP_w[mcp-server]
            AppPods[app pods<br/>skyfleet, labsolution, …]
        end
    end

    style sys_pool fill:#eef
    style worker_pool fill:#efe
```

### Placement rules (in Pulumi)

- Every AI Deployment carries `nodeSelector: { agentpool: 'worker01' }` — the
  system pool stays reserved for AKS add-ons.
- `ollama` and `open-webui` have **pod anti-affinity** so they don't co-locate
  on a 30 GiB-OS-disk node and trigger `DiskPressure` from two multi-GB images.
- All three AI pods carry **`ephemeral-storage` requests** (250 Mi – 1 Gi) so
  the scheduler accounts for image footprint before binding.
- `mcp-server` carries `imagePullPolicy: Always` (PoC concession — mutable tag
  `:0.1.0` is overwritten every build; without `Always` the kubelet reuses the
  cached layer and your new code never runs). Switch back to `IfNotPresent` once
  the project moves to immutable digests or per-build tags.

### What lives where (today)

| Pool       | Replicas | Pods                                                              |
| ---------- | -------- | ----------------------------------------------------------------- |
| `system`   | 3 nodes  | kube-system add-ons only                                          |
| `worker01` | 1 node   | `open-webui`, `ollama`, `mcp-server`, app pods (`skyfleet`, etc.) |

Future hardening — a dedicated `ai01` pool with bigger OS disks and a
`workload=ai:NoSchedule` taint — is queued in
[`06-roadmap-and-gaps.md`](./06-roadmap-and-gaps.md).

---

## Cluster facts (cheat sheet)

| Item             | Value                                                                                  |
| ---------------- | -------------------------------------------------------------------------------------- |
| AKS cluster      | `dev-mvp-aks-cluster-blue-01`                                                          |
| Resource group   | `dev-mvp-aks-blue-rg-01`                                                               |
| Region           | `centralindia` (DR: `southindia`)                                                      |
| Subscription     | `6c389f01-77d0-4c2c-b846-8dfa36987531`                                                 |
| Tenant           | `0ae51e19-07c8-4e4b-bb6d-648ee58410f4`                                                 |
| AKS K8s version  | 1.35.3                                                                                 |
| Node SKU         | `Standard_DS2_v2` (system & worker01)                                                  |
| CNI / Policy     | Azure CNI Overlay + **Cilium** dataplane + Cilium NetworkPolicy                        |
| Wildcard cert    | `*.learnmecm.in` (Let's Encrypt R13)                                                   |
| Public IP (AGW)  | `20.204.203.205`                                                                       |
| UAMI for MCP     | `dev-mvp-aks-cluster-blue-01-mcp-id` (clientId `aaf6b4af-e0ea-47a9-a111-8f8ede108ca1`) |
| Docker Hub image | `jithincm/skyfleet-mcp:0.1.0` (public, no secrets in the image)                        |
