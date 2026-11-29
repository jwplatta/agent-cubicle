.PHONY: help install-local test

help:
	@echo "make install-local  Install editable Cubicle with development and telemetry extras"
	@echo "make test           Run tests using the project virtual environment"

install-local:
	uv pip install --python .venv/bin/python -e '.[dev,telemetry]'

test:
	PATH="$(CURDIR)/.venv/bin:$$PATH" .venv/bin/python -m pytest -q
