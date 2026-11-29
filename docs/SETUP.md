# Setup

Follow the [README setup](../README.md#setup) and
[MLflow quickstart](agent-mlflow-quickstart.md#setup).

Cubicle needs Python 3.11+, installed/authenticated native CLIs, a Cubicle operational
database configured through `CUBICLE_DATABASE_URL`, and MLflow for managed exports.
Direct and managed CLI hooks share the same capture database; there is no separate
SQLite telemetry service or dashboard to initialize. Preserve existing database
files when upgrading, run `cubicle db-init`, and refresh the registered native hooks.

The local orchestrator uses stdio MCP. The optional Compose HTTP service does not
launch host workers and is not required for `cubicle orchestrate`.
