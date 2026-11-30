UV ?= uv
PYTHON ?= 3.11
VENV ?= .venv
MYPY ?= "$(VENV)/bin/python" -m mypy

.PHONY: help install install-local dev test lint format format-check typecheck check check-all

help:
	@echo "make install        Install the editable cubicle CLI with MLflow support"
	@echo "make install-local  Alias for make install"
	@echo "make dev            Set up the project environment for tests and demos"
	@echo "make test           Run tests in the project environment"
	@echo "make lint           Lint Python source, scripts, and tests"
	@echo "make format         Apply Ruff formatting"
	@echo "make format-check   Check formatting without changing files"
	@echo "make typecheck      Run gradual mypy checks on source and scripts"
	@echo "make check          Run lint, format-check, typecheck, and tests"
	@echo "make check-all      Alias for make check"

install:
	$(UV) tool install --python "$(PYTHON)" --editable --force '.[telemetry]'
	"$$($(UV) tool dir --bin)/cubicle" init-hooks

install-local: install

dev: $(VENV)/bin/python
	$(UV) pip install --python "$(VENV)/bin/python" -e '.[dev,telemetry]'

$(VENV)/bin/python:
	$(UV) venv --python "$(PYTHON)" "$(VENV)"

test:
	PATH="$(abspath $(VENV))/bin:$$PATH" "$(VENV)/bin/python" -m pytest -q

lint:
	"$(VENV)/bin/python" -m ruff check src tests scripts

format:
	"$(VENV)/bin/python" -m ruff format src tests scripts

format-check:
	"$(VENV)/bin/python" -m ruff format --check src tests scripts

typecheck:
	$(MYPY)

check: lint format-check typecheck test

check-all: check
