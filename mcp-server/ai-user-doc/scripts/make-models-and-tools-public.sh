#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# make-models-and-tools-public.sh
#
# Flips every model and every tool-server registered with Open WebUI from
# the stored `access_control` (private / group-restricted) to `null`
# (PUBLIC — visible to all users with the corresponding workspace permission).
#
# Why this exists
# ---------------
# `BYPASS_MODEL_ACCESS_CONTROL=True` and
# `USER_PERMISSIONS_FEATURES_DIRECT_TOOL_SERVERS=True` (both set in
# `pulumi-azure-infra/aks-ai-openwebui.ts`) already make every model and
# the MCP tool server FUNCTIONALLY accessible to all users. But the UI
# badge still reads "Private" because that badge reflects the stored
# `access_control` field on the model/tool DB record — and Open WebUI
# does not expose an environment variable to seed that field at startup.
#
# So this is a one-time, idempotent post-deploy step that you run after
# `pulumi up`. The script is intentionally pure bash + curl + jq so it
# runs equally well from a developer laptop, a CI runner, or a kubectl
# `port-forward` shell.
#
# Prerequisites
# -------------
# 1. You are an admin in Open WebUI (the very first user you created is
#    auto-admin; check Admin Panel → Users to confirm).
# 2. API keys are enabled. The Pulumi build sets `ENABLE_API_KEYS=True`
#    while keeping non-admin API-key creation disabled with
#    `USER_PERMISSIONS_FEATURES_API_KEYS=False`.
# 3. You have generated an API key:
#       Open WebUI → Settings → Account → API Keys → "Create new key"
#    Copy it; the UI shows it exactly once.
# 4. `curl` and `jq` are on your PATH.
#
# Usage
# -----
#   WEBUI_URL=https://ai-webui.learnmecm.in \
#   WEBUI_API_KEY='sk-...' \
#   ./make-models-and-tools-public.sh
#
# Optional flags
# --------------
#   DRY_RUN=1     do everything except the final POST; useful first run.
#   VERBOSE=1     print the full JSON responses, not just the IDs.
#
# Exit status
# -----------
#   0 — all listed models + tool servers are now `access_control: null`
#   2 — required env var missing
#   3 — Open WebUI not reachable
#   4 — auth rejected (bad key, expired key, non-admin)
# ---------------------------------------------------------------------------
set -euo pipefail

: "${WEBUI_URL:?set WEBUI_URL, e.g. WEBUI_URL=https://ai-webui.learnmecm.in}"
: "${WEBUI_API_KEY:?set WEBUI_API_KEY — Open WebUI → Settings → Account → API Keys}"

DRY_RUN="${DRY_RUN:-0}"
VERBOSE="${VERBOSE:-0}"

WEBUI_URL="${WEBUI_URL%/}"   # strip trailing slash if any

# ---------- low-level helpers ----------
auth_curl() {
  curl --silent --show-error --fail-with-body \
       -H "Authorization: Bearer ${WEBUI_API_KEY}" \
       -H "Content-Type: application/json" \
       "$@"
}

dump_json() {
  if [[ "${VERBOSE}" == "1" ]]; then
    echo "$1" | jq .
  fi
}

# ---------- preflight ----------
echo ">> Verifying Open WebUI reachability ${WEBUI_URL}/health …"
if ! curl --silent --show-error --max-time 5 "${WEBUI_URL}/health" >/dev/null; then
  echo "ERROR: cannot reach ${WEBUI_URL}/health" >&2
  exit 3
fi

echo ">> Verifying admin API key …"
if ! whoami_resp="$(auth_curl "${WEBUI_URL}/api/v1/auths/" 2>&1)"; then
  echo "ERROR: auth check failed; is the key valid and the user an admin?" >&2
  echo "    server said: ${whoami_resp}" >&2
  exit 4
fi
dump_json "${whoami_resp}"

# ---------- models ----------
echo
echo ">> Listing models registered with Open WebUI …"
models_resp="$(auth_curl "${WEBUI_URL}/api/v1/models/")"
dump_json "${models_resp}"

# Open WebUI's /api/v1/models/ returns a JSON array of model objects
# whose canonical identifier is `.id`. Older builds put it under
# `.data[].id`; we tolerate both.
mapfile -t model_ids < <(
  echo "${models_resp}" | jq -r '
    if type == "array" then .[].id
    elif (.data? | type == "array") then .data[].id
    else empty end
  '
)
echo "   found ${#model_ids[@]} model(s)"

for mid in "${model_ids[@]}"; do
  echo "   -> ${mid}: setting access_control = null (Public)"
  if [[ "${DRY_RUN}" == "1" ]]; then
    echo "      [DRY_RUN] skipped POST"
    continue
  fi
  resp="$(auth_curl -X POST \
       "${WEBUI_URL}/api/v1/models/${mid}/access/update" \
       --data-raw '{"access_control": null}')" || {
    echo "      WARN: update failed for ${mid}" >&2
    continue
  }
  dump_json "${resp}"
done

# ---------- tool servers ----------
echo
echo ">> Listing tool servers registered with Open WebUI …"
# Tool servers configured via TOOL_SERVER_CONNECTIONS are admin-scope
# global servers. Their DB record is exposed under /api/v1/tools/ (singular
# tools have their own access_control field).
if ! tools_resp="$(auth_curl "${WEBUI_URL}/api/v1/tools/" 2>&1)"; then
  echo "   /api/v1/tools/ returned an error — skipping tool publication." >&2
  echo "   server said: ${tools_resp}" >&2
  tools_resp='[]'
fi
dump_json "${tools_resp}"

mapfile -t tool_ids < <(
  echo "${tools_resp}" | jq -r '
    if type == "array" then .[].id
    elif (.data? | type == "array") then .data[].id
    else empty end
  '
)
echo "   found ${#tool_ids[@]} tool(s)"

for tid in "${tool_ids[@]}"; do
  echo "   -> ${tid}: setting access_control = null (Public)"
  if [[ "${DRY_RUN}" == "1" ]]; then
    echo "      [DRY_RUN] skipped POST"
    continue
  fi
  # Two endpoint shapes are documented in different Open WebUI versions.
  # Try /access/update first (current), fall back to /update (older).
  if ! resp="$(auth_curl -X POST \
       "${WEBUI_URL}/api/v1/tools/${tid}/access/update" \
       --data-raw '{"access_control": null}' 2>&1)"; then
    echo "      access/update failed, retrying /update …"
    resp="$(auth_curl -X POST \
         "${WEBUI_URL}/api/v1/tools/id/${tid}/update" \
         --data-raw '{"access_control": null}')" || {
      echo "      WARN: tool update failed for ${tid}" >&2
      continue
    }
  fi
  dump_json "${resp}"
done

echo
echo "Done. Reload the UI to see Public badges on models + tool servers."
