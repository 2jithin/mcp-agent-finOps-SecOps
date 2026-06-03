# 05 · Operations Runbook

Day-2 operations. Pulled-on-call cheatsheet.

- [Quick health checks](#quick-health-checks)
- [Roll a new MCP image](#roll-a-new-mcp-image)
- [Roll Open WebUI / Ollama](#roll-open-webui--ollama)
- [One-time post-deploy: flip model + tool badge to Public](#one-time-post-deploy-flip-model--tool-badge-to-public)
- [Common diagnostics](#common-diagnostics)
- [Verify the egress lockdown actually works](#verify-the-egress-lockdown-actually-works)
- [Verify the workload identity binding](#verify-the-workload-identity-binding)
- [Tear-down options](#tear-down-options)

> **Single source of operational truth.** The first-time bootstrap and the
> low-level Pulumi commands are in
> [`../../pulumi-azure-infra/docs/AI_PLATFORM_SANDBOX.md`](../../pulumi-azure-infra/docs/AI_PLATFORM_SANDBOX.md).
> This page is the **steady-state** runbook for someone who already has the
> cluster up.

---

## Quick health checks

```bash
# Public surface (one-line E2E: DNS → AGW → Envoy → pod)
curl -sS https://ai-mcp.learnmecm.in/health
curl -sS https://ai-webui.learnmecm.in/health

# Pod status
kubectl -n ai-platform get pods,svc,httproute,networkpolicy

# Recent logs
kubectl -n ai-platform logs -l app.kubernetes.io/name=mcp-server  --tail=50
kubectl -n ai-platform logs -l app.kubernetes.io/name=open-webui  --tail=50
kubectl -n ai-platform logs -l app.kubernetes.io/name=ollama      --tail=20

# Confirm Ollama actually loaded the model
POD=$(kubectl -n ai-platform get pod -l app.kubernetes.io/name=ollama \
       -o jsonpath='{.items[0].metadata.name}')
kubectl -n ai-platform exec "$POD" -- /bin/ollama list
```

If all three pods report `1/1 Ready` and the two public URLs return non-error
status codes, the platform is healthy.

---

## Roll a new MCP image

Most common day-2 task — fix a bug in MCP, ship it.

```bash
cd mcp-server

# 1. Gate: tests + container smoke
make ci          # 26 unit/ASGI tests + boot a container locally

# 2. Docker Hub creds (Key Vault — no copy/paste passwords)
DOCKER_USER=$(az keyvault secret show --vault-name eap-common-kv-01 \
  --name docker-login-name --query value -o tsv | awk '{print $NF}')
DOCKER_PASS=$(az keyvault secret show --vault-name eap-common-kv-01 \
  --name docker-login-access-key --query value -o tsv)
echo "$DOCKER_PASS" | docker login -u "$DOCKER_USER" --password-stdin

# 3. Cross-build amd64 (Apple Silicon → AKS x86_64) and push
make docker-push

# 4. Roll the pod
kubectl -n ai-platform rollout restart deployment mcp-server
kubectl -n ai-platform rollout status   deployment mcp-server --timeout=3m
```

Step 4 actually picks up the new image because `imagePullPolicy: Always` is
set on the MCP container — see
[Fix #3](./03-fixes-and-decisions.md#fix-3--imagepullpolicy--ifnotpresent--always)
for the war story.

### Verify the new code is actually running

```bash
kubectl -n ai-platform exec deploy/mcp-server -- python -c "
import urllib.request, json
spec = json.loads(urllib.request.urlopen('http://127.0.0.1:8080/openapi.json',
                                          timeout=10).read())
print('build paths:', sorted(spec['paths']))
print('build operation_ids:', sorted({m.get('operationId')
       for p in spec['paths'].values() for m in p.values()
       if isinstance(m, dict) and m.get('operationId')}))
"
```

If a tool you just added is missing → image didn't pull. Force pull:

```bash
kubectl -n ai-platform scale deploy mcp-server --replicas=0
kubectl -n ai-platform scale deploy mcp-server --replicas=1
```

### Smoke-test the actual tools end-to-end

```bash
kubectl -n ai-platform exec deploy/mcp-server -- python -c "
import urllib.request, json
paths = ['/tools/account/info',
         '/tools/costs/monthly',
         '/tools/costs/recommendations?top=5',
         '/tools/resources/by-type?top=5']
for p in paths:
    try:
        body = json.loads(urllib.request.urlopen(f'http://127.0.0.1:8080{p}', timeout=45).read())
        print('==', p, '==')
        print(body.get('summary', body))
    except Exception as e:
        print('==', p, 'ERR ==', e)
    print()
"
```

If a tool errors with HTTP 429 → it's Cost Management throttling, NOT a bug.
The MCP cache means a retry in 30 s will succeed.

---

## Roll Open WebUI / Ollama

```bash
kubectl -n ai-platform rollout restart deployment open-webui
kubectl -n ai-platform rollout status   deployment open-webui --timeout=5m

kubectl -n ai-platform rollout restart deployment ollama
kubectl -n ai-platform rollout status   deployment ollama --timeout=10m
```

- Open WebUI cold start: **2–3 min** (Alembic migrations + langchain imports).
  Don't panic when it sits `0/1 Running` for the first minute.
- Ollama cold start on first pod: **several minutes** to pull `phi3.5:3.8b` (~2.2 GB)
  from `registry.ollama.ai`. Subsequent restarts reuse the PVC and start in
  ~10 s.

### When to roll Open WebUI

- After changing `TOOL_SERVER_CONNECTIONS` (rare — only if MCP service name or
  URL changes).
- After changing `DEFAULT_MODELS`.
- After changing `DEFAULT_PROMPT_SUGGESTIONS` (home-screen FinOps prompt cards).
- After a Pulumi change to any env var (Pulumi already triggers this).

---

## One-time post-deploy: flip model + tool badge to Public

`BYPASS_MODEL_ACCESS_CONTROL=True` and
`USER_PERMISSIONS_FEATURES_DIRECT_TOOL_SERVERS=True` (both set by Pulumi)
already make every model and the `skyfleet-mcp` tool server
**functionally** accessible to every signed-in user. But the cosmetic
**Private** badge in the UI reflects each record's stored `access_control`
field, and Open WebUI does not expose an environment variable to seed that
field on first boot.

So once — after a brand-new cluster, after wiping the Open WebUI PVC, or
after upgrading an Open WebUI version that re-created records — run the
provided helper:

```bash
# 1) In Open WebUI: Settings → Account → API Keys → Create new key (admin)
# 2) Run the helper, pointing it at your public hostname:
WEBUI_URL=https://ai-webui.learnmecm.in \
WEBUI_API_KEY='sk-...' \
mcp-server/ai-user-doc/scripts/make-models-and-tools-public.sh
```

The script is idempotent (re-running it is a no-op once everything is
Public), exits non-zero with a clear message if auth fails or Open WebUI
is unreachable, and supports `DRY_RUN=1` for a first look. After it runs,
**reload the browser** — the badges on the phi3.5 model and the
skyfleet-mcp tool server flip from Private → Public.

> This is not in Pulumi because (a) it needs an admin **API key** which
> can only be generated from inside Open WebUI itself, and (b) it is a
> one-time operation per fresh DB — bundling it into every `pulumi up`
> would make the deploy slower and noisier for no real gain.

---

## Common diagnostics

### "The chat is hallucinating / not calling tools"

1. Check that Open WebUI sees the MCP tools:
   ```bash
   kubectl -n ai-platform exec deploy/open-webui -- python -c "
   import urllib.request, json
   url = 'http://mcp-server.ai-platform.svc.cluster.local/openapi.json'
   spec = json.loads(urllib.request.urlopen(url, timeout=10).read())
   print(sorted({m.get('operationId')
          for p in spec['paths'].values() for m in p.values()
          if isinstance(m, dict) and m.get('operationId')}))
   "
   ```
2. Make sure the wrench icon in the chat has the tools you want enabled.
3. Be explicit in the prompt: `"Use the get_monthly_spend tool and quote the
   summary field."` phi3.5:3.8b is still compact — give it the tool name.

### "MCP returns 502 for everything"

Almost always a transient `HttpResponseError` from Azure on first request
after pod start. Look at logs:

```bash
kubectl -n ai-platform logs deploy/mcp-server --tail=80
```

If you see `WorkloadIdentityCredential.get_token_info` succeeding but then a
specific endpoint failing — it's that Azure API, not auth. Cost Management
429s come and go; retry. Resource Graph 500s are rare and usually clear in
~30 s.

### "MCP returns 500 with `AttributeError`"

Bug in code. Find the file/line in the log traceback, fix, ship via the rollout
recipe above. Don't try to hot-patch the container — it has no shell tooling
beyond Python.

### "Open WebUI is `0/1 Running` for 5+ minutes"

It is in startup-probe land. The probe budget is 5 min by design (Alembic +
langchain takes that long on `Standard_DS2_v2`). If it's been 6+ min:

```bash
kubectl -n ai-platform describe pod -l app.kubernetes.io/name=open-webui
kubectl -n ai-platform logs       -l app.kubernetes.io/name=open-webui --tail=200
```

If the log is stuck on Alembic, give it another minute. If it's looping on the
same error, that's a real bug and you need to roll back the image.

### Zombie pod stuck in Terminating

```bash
kubectl -n ai-platform delete pod <pod-name> --grace-period=0 --force
```

Happens occasionally after a node drain.

---

## Verify the egress lockdown actually works

This is **the** proof that prompts can't leak. Test it from inside Open WebUI:

```bash
# Should FAIL (timeout):
kubectl -n ai-platform exec deploy/open-webui -- python -c "
import urllib.request
try:
    urllib.request.urlopen('https://management.azure.com/', timeout=5).read()
    print('UNEXPECTED: egress to azure.com succeeded')
except Exception as e:
    print('expected failure:', type(e).__name__, e)
"

# Should SUCCEED (DNS allowed):
kubectl -n ai-platform exec deploy/open-webui -- python -c "
import socket; print(socket.gethostbyname('mcp-server.ai-platform.svc.cluster.local'))
"

# Should SUCCEED (same-namespace allowed):
kubectl -n ai-platform exec deploy/open-webui -- python -c "
import urllib.request
print(urllib.request.urlopen('http://mcp-server.ai-platform.svc.cluster.local/health',
                              timeout=5).read())
"
```

Egress NetworkPolicy is defined in `aks-ai-openwebui.ts` (line ~344). If
someone widens it, this smoke test is the canary.

---

## Verify the workload identity binding

```bash
POD=$(kubectl -n ai-platform get pod -l app.kubernetes.io/name=mcp-server \
       -o jsonpath='{.items[0].metadata.name}')

# Env injected by the workload-identity webhook
kubectl -n ai-platform exec "$POD" -- env | grep -E '^AZURE_'
# Expect: AZURE_CLIENT_ID, AZURE_TENANT_ID, AZURE_FEDERATED_TOKEN_FILE,
#         AZURE_SUBSCRIPTION_ID, AZURE_AUTHORITY_HOST

# Projected SA token file exists and is mounted
kubectl -n ai-platform exec "$POD" -- ls -la /var/run/secrets/azure/tokens/

# End-to-end: hit a tool that actually calls ARM
kubectl -n ai-platform exec "$POD" -- python -c "
import urllib.request, json
r = urllib.request.urlopen('http://127.0.0.1:8080/tools/account/info', timeout=15)
print(json.loads(r.read())['summary'])
"
```

If the trio of env vars is missing → the SA isn't labelled
`azure.workload.identity/use: true` or the mutating webhook isn't installed.
Check that the AKS cluster has `oidcIssuerProfile.enabled = true` and the
workload-identity addon is on.

---

## Tear-down options

Smallest blast radius first.

| Goal | How | What it leaves |
|---|---|---|
| Stop the MCP pod | Comment out `aiPlatformMcpImage` in `Pulumi.eap-dev.yaml`, `pulumi up`. | UAMI + RBAC + SA stay. Placeholder route restored. |
| Stop the chat entirely (keep cluster) | Set `enableAiPlatformOpenWebUi=false` and `enableAiPlatformOllamaCpu=false`, `pulumi up`. | Cluster, AGW, Envoy all stay. |
| Wipe just chat user data | `kubectl -n ai-platform delete pvc open-webui-data` then restart. | New SQLite on next start. |
| Remove the whole AI namespace | Set `enableAiPlatform=false`, `pulumi up`. | UAMI + RBAC + namespace go. |
| Tear down the AKS cluster | `pulumi destroy` in `pulumi-azure-infra`. | Don't do this casually. |

After any tear-down, check `https://ai-mcp.learnmecm.in/health` reports
something sane — AppGW backend health probes flip very quickly.

---

## Files this runbook references

| Reference | Purpose |
|---|---|
| `pulumi-azure-infra/aks-ai-mcp.ts` | MCP Deployment + UAMI + RBAC |
| `pulumi-azure-infra/aks-ai-openwebui.ts` | Open WebUI + egress NetworkPolicy |
| `pulumi-azure-infra/aks-ai-ollama-cpu.ts` | Ollama PVC + Deployment |
| `mcp-server/Makefile` | `make ci`, `make docker-push` |
| `mcp-server/Dockerfile` | Image build (python:3.12-slim, non-root) |
| `pulumi-azure-infra/Pulumi.eap-dev.yaml` | Every Pulumi knob mentioned above |
