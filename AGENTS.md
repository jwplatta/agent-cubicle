# Working on Cubicle

## Purpose and current scope

Cubicle launches a configured orchestrator through `cubicle orchestrate`. The
orchestrator delegates bounded tasks to separate Claude, Codex, or agy CLI worker
processes. Cubicle records execution evidence locally and exports orchestrator and
worker runs and traces to MLflow for human evaluation.

Keep the normal workflow focused on orchestration, worker execution, recovery,
and observability. Graph scheduling, backlog management, automated pull-request
management, and LLM judges are outside the default workflow. The old graph workflow
and dashboard have been removed. Historical schema definitions remain only for
non-destructive migration; optional judging remains
available explicitly, alongside retained Ollama and OpenRouter dependencies.

## Development and commands

Use Python 3.11+ and the project virtual environment. Install with:

```bash
make install  # editable user-level CLI with MLflow support
make dev      # project environment for development and demos
```

Useful commands:

```bash
cubicle orchestrate
cubicle init-hooks --agent codex  # also claude or agy
cubicle worker-models
cubicle evaluation-config
.venv/bin/python scripts/demo_agent_mlflow.py --orchestrate --agent agy --agent claude
make check   # lint, formatting check, gradual type checking, tests
make format  # apply formatting separately
```

Use the virtual environment on PATH for tests that invoke Python subprocesses.
MLflow SQL-store integration tests require the full MLflow store dependencies;
`mlflow-skinny` alone may cause those tests to skip. Some process-control tests
require process inspection that restricted execution environments may deny.

## Runtime and data ownership

- `agents/orchestrator.md` is the canonical orchestrator standing prompt. It is
  versioned by content hash and bundled with the package.
- Defaults are Codex `gpt-6.1-terra`, Claude Sonnet, and agy Carbon, with low effort
  where supported. `worker_models.yaml` defines accepted models and efforts.
- Launch managed workers through Cubicle delegation. A bare CLI launch does not
  establish a managed worker's identity or capture boundary.
- Each worker owns its attempt ID and hooks. Its parent orchestrator ID is only
  a link; worker events must never be attributed to the orchestrator.
- Each orchestrator CLI session owns a separate MLflow run and trace. Completing
  an individual task does not end the session. Record CLI exits, failures, and
  interruptions; recover lost supervisors without relaunching their tasks.
- Only Cubicle-managed sessions enter this MLflow workflow. Ordinary CLI/app
  sessions use the same capture pipeline without automatic MLflow export.
- Cubicle's SQL database stores operational state; MLflow is a separate analysis
  store. Keep export failures separate from execution failures. Retry exports
  against the same run/trace identities without rerunning agents.
- Evidence lives under `CUBICLE_HOME` (normally `~/.cubicle`). Native hooks provide
  partial observations, not guaranteed complete conversations or model internals.
- CLI permission bypass is intentional for managed execution. Separate processes
  are not filesystem isolation; preserve the existing identity and redaction rules.

Human evaluation uses the common rubric in `evaluation_config.yaml`, the task's
completion criteria, and normalized task categories. Missing grades stay ungraded.
Automatic duration, usage, exit/timeout, and file-change measurements are not task
quality grades. Do not enable an LLM judge by default.

## Code map

- `orchestration.py`, `orchestrator_lifecycle.py`, `orchestrator_telemetry.py`:
  interactive launch, termination/recovery, and orchestrator MLflow export.
- `agents.py`, `delegation.py`, `agent_events.py`: worker contracts, native CLI
  adapters, durable execution, and observable event normalization.
- `session_context.py`, `hook_events.py`, `collector.py`, `*_hook.py`: identity
  routing, local hook spooling, and ingestion.
- `store.py`: operational schema and migrations; `legacy_schema.py` preserves history.
- `execution.py`: shared redacted subprocess runner and process identity helper.
- `telemetry.py`, `artifacts.py`, `execution_metrics.py`: worker exports and evidence.
- `rubrics.py`, `evaluation.py`, `comparison.py`: human grading, checks, and analysis.
- `cli.py`, `mcp_server.py`, `bootstrap.py`: entry points, tools, and resource setup.

Follow `docs/agent-mlflow-quickstart.md` for the current workflow. Older setup,
supervisor, and graph documents may describe retired designs. Reusable skills live
in `~/repos/agent-skills`; optional coding and command prompts
are under `prompts/`. Only `agents/orchestrator.md` remains in the runtime agents
directory. All native hooks share the spool/collector and `hook_events` table.

## Working conventions

Keep dependencies for a worker's target project in that project. Cubicle should
not own its Python, Ruby, or Node dependency state. Keep credentials in local
configuration/environment variables; never commit secrets or captured private data.
Preserve unrelated working-tree changes and existing run evidence. When removing
legacy code, check shared helpers, imports, CLI/MCP registration, resource deployment,
and schema migrations before deleting files or tables.

Use small Conventional Commits (for example `refactor: unify hook capture`).
Commit subjects use lowercase imperative wording, stay under 72 characters, and
have no trailing period. Add a body when it explains the change. Do not add
Co-Authored-By or other attribution trailers.
