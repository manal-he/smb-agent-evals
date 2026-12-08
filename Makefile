# Developer shortcuts. On Windows without make, run the commands on the right directly.
PY ?= python
VENV ?= .venv
BIN := $(VENV)/bin
ifeq ($(OS),Windows_NT)
  BIN := $(VENV)/Scripts
endif
LLM ?= mock

.PHONY: help install dev test lint fmt typecheck eval eval-injection eval-baseline eval-llm prompts-check prompts-lock mcp mcp-http docker up up-n8n clean

help:
	@grep -E '^[a-z-]+:.*?##' $(MAKEFILE_LIST) | awk -F':.*?## ' '{printf "  %-16s %s\n", $$1, $$2}'

install: ## Create .venv and install the package with dev extras
	$(PY) -m venv $(VENV)
	$(BIN)/python -m pip install -U pip
	$(BIN)/pip install -e ".[dev]"

dev: ## API + demo UI on http://127.0.0.1:8080 (mock LLM, seeded demo data)
	$(BIN)/smb-agent serve --port 8080

test: ## Unit/integration tests (offline)
	$(BIN)/pytest -q

lint: ## Ruff lint + format check + mypy
	$(BIN)/ruff check src tests evals
	$(BIN)/ruff format --check src tests evals
	$(BIN)/mypy src

fmt: ## Auto-format
	$(BIN)/ruff format src tests evals
	$(BIN)/ruff check --fix src tests evals

typecheck: ## mypy only
	$(BIN)/mypy src

eval: ## Eval suite with the scripted mock, gated against evals/baselines/mock.json
	$(BIN)/pytest evals -q --llm mock

eval-injection: ## Eval with a mock that obeys injected instructions (guardrail test)
	$(BIN)/pytest evals -q --llm mock-injectable

eval-baseline: ## Re-record the mock baselines (commit them with the change that moved them)
	$(BIN)/pytest evals -q --llm mock --update-baseline
	$(BIN)/pytest evals -q --llm mock-injectable --update-baseline

eval-llm: ## Real model, report only unless a baseline exists: make eval-llm LLM=anthropic (costs money)
	SMB_LLM_PROVIDER=$(LLM) $(BIN)/pytest evals -q --llm $(LLM) --report evals/reports/$(LLM)-local.md

prompts-check: ## Fail if a prompt changed without a version bump
	$(BIN)/smb-agent prompts check

prompts-lock: ## Record prompt versions/hashes after an intentional, version-bumped change
	$(BIN)/smb-agent prompts lock

mcp: ## MCP server over stdio (what desktop MCP clients launch)
	$(BIN)/smb-agent mcp --transport stdio

mcp-http: ## MCP server over streamable HTTP on 127.0.0.1:8765/mcp
	$(BIN)/smb-agent mcp --transport http --port 8765

docker: ## Build the container image
	docker build -t smb-agent-evals:local .

up: ## docker compose stack (agent :8080, MCP :8765)
	docker compose up --build

up-n8n: ## ... plus n8n on :5678
	docker compose --profile n8n up --build

clean: ## Remove caches and build outputs
	rm -rf .pytest_cache .mypy_cache .ruff_cache build dist src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
