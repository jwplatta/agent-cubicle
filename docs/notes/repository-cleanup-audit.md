# Repository cleanup audit and changes

Updated 2026-11-29 after the user's cleanup decisions. The initial audit's proposals
to remove Ollama, OpenRouter, and the optional judge were rejected; all are retained.

## Removed

- Graph-based `cubicle supervisor`, graph/backlog/worktree MCP tools, old node/run
  worker implementation, backlog/PR-completion logic, and their retired tests.
- The SQLite Streamlit dashboard and its Streamlit/Plotly/Pandas dependencies.
- `chatmodes/`, old agent personas (only `agents/orchestrator.md` remains), plugin
  installation machinery, and `.claude-plugin/marketplace.json`.
- Separate SQLite hook writer `db.py`. This was replaced by unified capture, not
  by disabling hook capture for direct CLI sessions.

The old marketplace was this repository's local `jwplatta-claude-tools` marketplace,
listing `rubyist`, `pythonic`, `obsidian-plugin-builder`, and `quant-tutor`. No live
marketplace service is required by Cubicle orchestration. Existing external plugin
installations/caches were not modified.

## Preserved or consolidated

- Optional LLM judge CLI/MCP APIs, human grading, and automatic measurements.
- Ollama/OpenRouter dependencies, requests (used by the artifact repair script),
  account quota checks, hook redaction, native hooks, and all current lifecycle/export
  modules.
- Shared subprocess helpers were extracted from old `worker.py` into `execution.py`
  before removing the graph dispatcher.
- All 13 substantive plugin skills and their support files were compared against
  `~/repos/agent-skills/skills`. Files match exactly except seven SKILL.md files
  where agent-skills adds metadata; their instruction bodies are identical.
- Nonempty instruction documents are plain prompts under `prompts/coding/`, with
  provider-specific applyTo rules removed and cross-references updated. Unique
  non-template plugin command prompts remain in provider-independent subfolders
  under `prompts/`; they do not register slash commands or hooks.
- `AGENTS.md` replaces the previous repository `CLAUDE.md`/`AGY.md` guidance. Target
  repositories can still use those filenames: worker context snapshots support all
  three for compatibility.
- Original personal libraries, including untracked templates/notes, were backed up
  before removal to `/tmp/cubicle-library-before-cleanup.tar.gz`. That is a temporary
  recovery archive, not an installed runtime dependency.

## One hook pipeline

All direct CLI sessions, orchestrators, and workers now use `hook_events.capture`,
the same redacted/atomic spool format, the same collector, and the same SQL
`hook_events` table. Owner roles and IDs separate attribution without separate
capture implementations. Direct sessions do not automatically export to MLflow;
managed orchestration adds run/task context and MLflow reporting.

Schema version 10 copies existing managed hook rows into the common table.
`legacy_schema.py` contains schema-only definitions needed to migrate/read old
records. No graph execution APIs remain. Old tables, spool files, standalone
SQLite history, and MLflow records are not deleted. Old standalone SQLite history
is not automatically imported into the new table.

Fresh databases create only `agent_attempts`, `orchestrator_sessions`, `hook_events`,
and the schema-version table. The separate MLflow database remains unchanged.

## Documentation and packaging

README, setup, CLI reference, and hook documentation now describe the current
workflow. Older graph design documents are labeled historical. Makefile help no
longer advertises absent entrypoints/targets. The optional Docker build now includes
the canonical orchestrator prompt needed by wheel packaging; no Docker service was
started or production database changed during cleanup.

## Validation and rollout

Automated checks cover all three native backends in direct/orchestrator/worker
roles, native response contracts, redaction, idempotent collection, schema migration,
absence of graph tools, optional judge availability, lifecycle recovery, execution
metrics, and MLflow export retries. The native CLI agents were not launched for a
new paid demo as part of cleanup.

Run `cubicle db-init` and refresh installed hooks for all three backends after
upgrading; then restart any already running native CLI sessions as needed. This
session cannot write installed hook copies outside the repository.

Small Conventional Commits with no attribution were requested. Git staging was
attempted but failed: `.git/index.lock` could not be created (`Operation not
permitted`). No commit or index mutation succeeded. The working tree also contained
substantial earlier uncommitted prototype work; it has not been discarded or
silently bundled into a commit.
