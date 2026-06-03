# Skyfleet MCP — developer shortcuts.
#
# Goal: every change to this server must pass `make ci` *before* it can be
# pushed to Docker Hub and rolled into AKS. `make ci` is fast (<10 s) and
# covers the four bug classes we've hit in production so far:
#
#   1. Cost Management column renames (`PreTaxCost` vs `Cost`) → 500 → 502.
#   2. Cost Management 429 throttling → was 502, now propagates as 429.
#   3. Open WebUI tool-server URL split → was `/openapi.json/tools/...` → 404.
#   4. Docker image cached on the node → kubectl rollout restart kept the
#      old code; the smoke target ensures the *current* image actually
#      serves the *current* /openapi.json.
#
# Targets are written so they all work both inside this directory
# (`cd mcp-server && make test`) and from the repo root (`make -C mcp-server test`).

PYTHON ?= python3.12
VENV   ?= .venv
PIP    := $(VENV)/bin/pip
PYTHON_BIN := $(VENV)/bin/python
PYTEST := $(VENV)/bin/pytest
UVICORN := $(VENV)/bin/uvicorn

IMAGE       ?= jithincm/skyfleet-mcp
TAG         ?= 0.1.0
PLATFORM    ?= linux/amd64
SMOKE_PORT  ?= 18080
SMOKE_NAME  := skyfleet-mcp-smoke
SUBSCRIPTION_ID ?= $(shell az account show --query id -o tsv 2>/dev/null)

.PHONY: help venv install test test-cov dev run smoke docker-build docker-push ci clean

help:  ## Show this help.
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z_-]+:.*?## / { printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

$(VENV)/bin/activate:  ## Create a Python 3.12 venv.
	$(PYTHON) -m venv $(VENV)
	$(PIP) install --upgrade pip

venv: $(VENV)/bin/activate  ## Create the venv (if missing).

install: venv  ## Install the package + dev extras into the venv.
	$(PIP) install -e .[dev]

test: install  ## Run the offline test suite (no Azure required).
	$(PYTEST) -v

test-cov: install  ## Run tests with a coverage report on the `app/` package.
	$(PYTEST) -v --cov=app --cov-report=term-missing

run: install  ## Run uvicorn locally with auto-reload (requires `az login`).
	@if [ -z "$(SUBSCRIPTION_ID)" ]; then \
		echo "error: AZURE_SUBSCRIPTION_ID could not be derived from az login. Run 'az login' first."; \
		exit 1; \
	fi
	@echo "Starting uvicorn with subscription $(SUBSCRIPTION_ID) on port 8080..."
	AZURE_SUBSCRIPTION_ID=$(SUBSCRIPTION_ID) \
		$(UVICORN) app.main:app --reload --host 0.0.0.0 --port 8080

dev: run  ## Alias for `run`.

docker-build:  ## Build the container image for AKS (linux/amd64).
	docker buildx build --platform $(PLATFORM) -t $(IMAGE):$(TAG) --load .

docker-push:  ## Build and push the container image to Docker Hub.
	docker buildx build --platform $(PLATFORM) -t $(IMAGE):$(TAG) --push .

smoke: docker-build  ## Run the built image, hit /health + /openapi.json, tear down.
	@echo "Starting container $(SMOKE_NAME) on host port $(SMOKE_PORT)..."
	@# AZURE_SUBSCRIPTION_ID just has to be set — no Azure calls are made
	@# on the smoke endpoints. Using a sentinel UUID makes that explicit.
	@docker rm -f $(SMOKE_NAME) >/dev/null 2>&1 || true
	@docker run -d --rm --name $(SMOKE_NAME) \
		-p $(SMOKE_PORT):8080 \
		-e AZURE_SUBSCRIPTION_ID=00000000-0000-0000-0000-000000000000 \
		$(IMAGE):$(TAG) >/dev/null
	@# Wait for /health to start serving. 30s ceiling because the container
	@# is supposed to boot in ~3s; anything longer means the entrypoint is
	@# broken in a way we want to know about.
	@for i in $$(seq 1 30); do \
		if curl -fsS http://localhost:$(SMOKE_PORT)/health >/dev/null 2>&1; then \
			echo "  /health OK after $${i}s"; break; \
		fi; \
		sleep 1; \
	done || (echo "container failed to come up"; docker logs $(SMOKE_NAME); exit 1)
	@echo "  /openapi.json paths:"
	@curl -fsS http://localhost:$(SMOKE_PORT)/openapi.json | python3 -c 'import sys,json; [print("    "+p) for p in sorted(json.load(sys.stdin)["paths"].keys())]'
	@docker rm -f $(SMOKE_NAME) >/dev/null
	@echo "  container smoke test passed."

ci: test smoke  ## Run the full pre-push gate: unit/ASGI tests + container smoke.
	@echo
	@echo "All checks passed — safe to 'make docker-push' and 'pulumi up'."

clean:  ## Wipe the venv and pytest caches.
	rm -rf $(VENV) .pytest_cache .coverage htmlcov tests/__pycache__ app/__pycache__ app/tools/__pycache__
