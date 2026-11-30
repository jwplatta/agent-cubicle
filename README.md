# Cubicle

Cubicle runs an interactive orchestrator that delegates bounded tasks to separate
Claude Code, Codex, and agy CLI processes. It records task context, commands,
outputs, artifacts, execution measurements, and human assessments in MLflow.

## Setup

Use Python 3.11+ and your existing native CLI authentication:

```bash
make install
cubicle init
cubicle set-env CUBICLE_DATABASE_URL 'postgresql+psycopg://USER:PASSWORD@localhost:5432/cubicle'
cubicle set-env MLFLOW_TRACKING_URI http://localhost:5005
cubicle set-env CUBICLE_MLFLOW_EXPERIMENT cubicle
cubicle db-init
```

`make install` uses uv to install an editable user-level `cubicle` command with
MLflow support. No virtual-environment activation is required; source edits take
effect immediately. Run it again after changing dependencies. `make install-local`
is an alias. If uv reports its executable directory is missing from PATH, run
`uv tool update-shell` and open a new terminal. Override Python with
`make install PYTHON=3.12` if needed.

Keep credentials local. Native hook trust/enablement may require a step in the
agent CLI. Installation registers hooks for Claude, Codex, and agy; an installation
made by another method registers them on the first `cubicle orchestrate` launch.
Existing explicit hook-disable settings are preserved. Run `cubicle init-hooks` to
register or repair all three manually.

## Use

```bash
cubicle orchestrate
# Or select an orchestrator explicitly:
cubicle orchestrate claude
# Demo with an actual orchestrator and two separate workers:
make dev  # once, to prepare the demo/test environment
.venv/bin/python scripts/demo_agent_mlflow.py --orchestrate --agent agy --agent claude
```

Default models are Codex GPT 6.1 Terra, Claude Sonnet, and agy Carbon, with low
effort where supported. `cubicle worker-models` lists accepted settings.
The standing orchestrator prompt is `agents/orchestrator.md`.

The orchestrator gets its own MLflow run and observed-hook trace; each worker has
a separate linked run and trace. Exiting the orchestrator CLI ends its session.
Crashes and interruptions retain local evidence; a separate monitor detects a lost
supervisor, and a later startup recovers sessions after a machine shutdown.
Workers use native CLI permission-bypass modes and share your OS account.

## One hook pipeline

Every registered native CLI hook uses the same normalization, redaction, durable
file spool, collector, and `hook_events` table in the Cubicle operational database.
This applies whether you run the CLI directly or through `cubicle orchestrate`.

A direct session is identified by backend/native session ID and stored under
`~/.cubicle/sessions/ID/hooks`. Orchestrator hooks live under
`orchestrators/ID/hooks`; worker hooks under `attempts/ID/hooks`. These directories
separate owners, not capture implementations. The common table records owner ID,
role, backend, native session ID, event type, payload, and observation time.

Direct CLI sessions do not automatically create MLflow runs. Managed orchestration
adds launch/task metadata and MLflow export to that common evidence. Missing
provider observations remain unknown; hooks are not a complete native transcript.
When the database is unavailable, the same local spool retains events for replay.
`cubicle db-init` and MCP startup replay pending events.

The former standalone SQLite hook database and Streamlit dashboard are retired.
Existing SQLite files and historical graph tables are left untouched. Schema
migration copies old managed hooks into the common table without deleting history;
old standalone SQLite history is not automatically imported. MLflow's database is
separate from Cubicle's operational database.

## Evaluation and commands

Human grading is the default, using normalized task categories and a common rubric.
Automatic duration, reported tokens, exit/timeout, and file-change measurements are
execution evidence rather than quality grades. The optional CLI LLM judge remains
available through `cubicle attempt review` and `import-review`, outside the normal
orchestrator toolset. Ollama and OpenRouter dependencies are retained for future use.

See [the quickstart](docs/agent-mlflow-quickstart.md) for assignment, artifact,
comparison, and grading examples; [CLI reference](docs/CLI.md) for commands; and
[hook capture](docs/AGENT_HOOKS.md) for the common storage pipeline.

Reusable skills live in `~/repos/agent-skills`; Cubicle no longer publishes a
Claude plugin marketplace. Optional command/coding prompts are under `prompts/`
and are not automatically injected. `AGENTS.md` is the repository development guide.

## Development

```bash
make dev
make check      # lint + format-check + typecheck + tests
make format     # apply formatting when needed
```

Individual targets are `make lint`, `make format-check`, `make typecheck`, and
`make test`; `make check-all` aliases `make check`. The combined check does not
rewrite files. Type checking is gradual: mypy checks annotated source/script
functions; unannotated function bodies are not fully checked yet. Run `make dev`
after updating development dependencies.

MLflow SQL-store integration tests require its full store dependencies, in addition
to the skinny telemetry client. Cubicle runs directly on the host; its Dockerfile
and Compose configuration have been removed. Configure the operational database
and MLflow endpoints from your infrastructure separately. Normal orchestration uses
local stdio MCP and enables worker execution for its own tool server.
