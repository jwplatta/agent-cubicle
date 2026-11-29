UV ?= uv
PYTHON ?= 3.11
VENV ?= .venv

.PHONY: help install install-local dev test lint

help:
	@echo "make install        Install the editable cubicle CLI with MLflow support"
	@echo "make install-local  Alias for make install"
	@echo "make dev            Set up the project environment for tests and demos"
	@echo "make test           Run tests in the project environment"
	@echo "make lint           Check Python source and tests"

install:
	$(UV) tool install --python "$(PYTHON)" --editable --force '.[telemetry]'

install-local: install

dev: $(VENV)/bin/python
	$(UV) pip install --python "$(VENV)/bin/python" -e '.[dev,telemetry]'

$(VENV)/bin/python:
	$(UV) venv --python "$(PYTHON)" "$(VENV)"

test:
	PATH="$(abspath $(VENV))/bin:$$PATH" "$(VENV)/bin/python" -m pytest -q

lint:
	"$(VENV)/bin/python" -m ruff check src tests
