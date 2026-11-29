# Setup

Follow the [README setup](../README.md#setup) and
[MLflow quickstart](agent-mlflow-quickstart.md#setup).

Cubicle needs Python 3.11+, installed/authenticated native CLIs, a Cubicle operational
database configured through `CUBICLE_DATABASE_URL`, and MLflow for managed exports.
Direct and managed CLI hooks share the same capture database; there is no separate
SQLite telemetry service or dashboard to initialize. Preserve existing database
files when upgrading, run `cubicle db-init`, and refresh the registered native hooks.

Run `make install` from the checkout to install the editable `cubicle` command
with MLflow support. Run `make dev` separately for the project virtual environment
used by tests and the demo script. Neither install starts services or registers
hooks automatically.

The local orchestrator uses stdio MCP and launches native CLIs on the host. Cubicle
no longer ships a Dockerfile or Compose stack; configure the database and MLflow
through your existing infrastructure.
