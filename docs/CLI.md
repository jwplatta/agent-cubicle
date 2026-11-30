# CLI reference

Use `cubicle --help` and `cubicle COMMAND --help` for current arguments.

| Command | Purpose |
| --- | --- |
| `orchestrate [AGENT] [PROMPT] [--backend BACKEND] [--model MODEL] [--effort EFFORT]` | Start a managed interactive orchestrator. |
| `init` | Create local directories/configuration and deploy the orchestrator prompt. |
| `init-hooks [--agent BACKEND]` / `del-hooks --agent BACKEND` | Register or refresh native hooks (all three by default), or unregister a backend. |
| `db-init` | Initialize/migrate the operational schema and replay spooled hooks. |
| `worker-models` / `evaluation-config` | Inspect accepted models/efforts and task categories/rubrics. |
| `attempt delegate ASSIGNMENT.json` | Dispatch a bounded assignment through Cubicle. |
| `attempt get ID` / `events ID` / `cancel ID` | Inspect or cancel a worker attempt. |
| `attempt export ID` | Retry a completed worker's MLflow export without rerunning it. |
| `attempt grade ID ...` | Record an attributed human/code/judge assessment. |
| `attempt review ID ...` / `import-review ID REVIEW_ID` | Explicitly use the optional CLI LLM judge. |
| `mcp [--enable-workers] [--orchestrator-mode]` | Run the local tool server. Normal orchestration excludes judges and human-feedback writing. |
| `set-env NAME VALUE` / `unset-env NAME` / `list-env` | Manage local shared environment settings. |
| `claude ...` / `codex ...` / `agy ...` | Launch a CLI with shared environment settings. These wrappers do not create orchestrator runs. |

The graph-based `supervisor` command and SQLite dashboard commands have been
removed. Native hook capture is common to direct and managed sessions. See
[the quickstart](agent-mlflow-quickstart.md) for the current workflow.
