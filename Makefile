VENV := .venv
PYTHON := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
PYTEST := $(VENV)/bin/pytest
RUFF := $(VENV)/bin/ruff
MYPY := $(VENV)/bin/mypy

.PHONY: help venv install install-dev lint format typecheck test test-unit test-integration test-e2e run-stdio run-sse docker-build clean

help:
	@echo "Available targets: install, install-dev, lint, typecheck, test, run-stdio, run-sse, docker-build, clean"

venv:
	python3 -m venv $(VENV)

install:
	$(PIP) install -e .

install-dev:
	$(PIP) install -e ".[dev]"

lint:
	$(RUFF) check src tests examples

format:
	$(RUFF) format src tests examples

typecheck:
	$(MYPY) src

test-unit:
	$(PYTEST) tests/unit

test-integration:
	$(PYTEST) tests/integration

test-e2e:
	$(PYTEST) tests/e2e

test:
	$(PYTEST) tests

run-stdio:
	$(PYTHON) -m mcp_server.cli run-stdio

run-sse:
	$(PYTHON) -m mcp_server.cli run-sse --host 0.0.0.0 --port 8000

docker-build:
	docker build -t mcp-bridge:latest .

clean:
	rm -rf .pytest_cache .ruff_cache .mypy_cache build dist src/*.egg-info
