> Historical design document. The graph workflow is retired; see
> [the current quickstart](agent-mlflow-quickstart.md) and
> the hook-capture documentation for the implemented workflow.

# Orchestrator–worker and MLflow prototype

## Goal

Establish Cubicle as a backend-independent orchestrator–worker harness that captures execution evidence in MLflow and supports comparing agents on bounded research tasks.

## Acceptance criteria

1. The user asks an orchestrator to delegate a bounded research task with explicit context, expected outputs, and completion criteria.
2. Cubicle launches a worker, captures its exposed activity, and returns its result to the orchestrator for review.
3. MLflow records the supplied context, agent configuration, captured activity, outputs, and evaluation.
4. The same task runs with a second model from equivalent starting conditions, using the same evaluation criteria.
5. The user can inspect and compare both attempts in MLflow.

## Scope and principles

- Start with existing Codex, Claude Code, and agy CLI agents, using their existing internal agent loops and subscription authentication.
- Design the agent interface from the outset for custom Python agents using model APIs. Both orchestrator and worker roles must be replaceable.
- Capture the evidence each backend exposes. Complete visibility into model requests, internal context, reasoning, or nested agents is not a requirement.
- Defer DAG tracking, dependency scheduling, and graph review.
- Keep backtests and model experiments in separate MLflow records linked to their initiating agent attempts. Do not instrument their internal steps as agent activity.
- Refactor or remove existing Cubicle code when it obstructs this design. Backward compatibility is unnecessary.

## Architecture

### Agent interface

Define a common interface for agent configuration, task/context input, execution events, results, and lifecycle control. CLI adapters implement this interface today; custom Python agents implement it later. Keep optional capabilities explicit rather than requiring every backend to expose identical information.

The orchestrator is an agent role that interacts with the user and invokes Cubicle delegation operations. The execution manager is ordinary software that launches workers, persists execution evidence, and returns results. These responsibilities remain separate.

### Assignment contract

Each assignment contains an objective, repository/workspace, supplied context, expected outputs, completion criteria, backend/model selection, and execution limits. Each attempt has a unique ID and an orchestrator-session reference. Corrections reference earlier attempts without requiring a DAG.

Use fresh worker sessions for baseline comparisons. Allow resumed sessions for ordinary follow-up work and record that choice.

### Execution evidence

Preserve redacted native event streams and normalize observable messages, tool calls, arguments, results/errors, lifecycle events, and reported usage. Record timestamps or observation times with their provenance; do not invent missing tool durations or model-call boundaries.

Save the rendered assignment, relevant instruction snapshots, backend/CLI version, requested and observed model where available, repository revision and working-tree state, and data/context references. Store actual supplied contents or immutable snapshots where practical, rather than relying exclusively on mutable paths.

Return a common worker result containing execution status, final response, artifact references, checks, and blockers. Keep execution success separate from evaluated task success.

### MLflow

Use an agent experiment with one trace per worker attempt and metadata linking attempts to their orchestrator session and comparison case. Capture the orchestrator's available evidence without claiming a complete transcript.

Export normalized observable steps, context, results, usage, and evaluations. Retain original redacted event files as artifacts. Link separate research experiment records by IDs.

For the first prototype, exporting a completed trace after an assignment finishes is sufficient. Keep original event timing distinct from export timing. Local capture must survive MLflow outages; retry export without creating duplicate records. Never rerun an agent simply because telemetry export failed.

### Evaluation

Start with task-specific executable checks, human assessments of correctness/usefulness, intervention required, elapsed time, and available token usage. Store evaluator identity, rubric/version, rationale, and evidence references.

A reviewer CLI agent can later apply a saved rubric without requiring API-based judging. Automated grading is separate from the worker's own claims.

Compare equivalent starting conditions, task/context versions, repository/data state, and evaluation criteria. Initial comparisons measure the model together with its CLI harness. Missing usage or activity remains unknown rather than zero. Repeated trials follow the first successful two-model demonstration.

## Audit baseline — 2026-11-28

Existing implementation includes interactive supervisors for all three CLIs, MCP operations, bounded worker prompts, session resume, redacted stream capture, hook spooling, context manifests, status/event inspection, cancellation, and conservative recovery.

Current dispatch is coupled to tasks and nodes. The prototype should expose one delegation operation and avoid graph-facing bookkeeping. Existing storage can be reused internally where useful without adding graph behavior.

No MLflow integration or dependency currently exists in Cubicle. Existing acceptance records evidence but is not a model-comparison evaluation pipeline. Worker stdout is captured during execution and reconciled into the database after termination.

The audit test run reported 62 passed and 15 failed. Several failures came from interpreter resolution, sandbox restrictions, or inherited Git signing. Worker subprocess tests also stalled. Live end-to-end delegation is unverified; do not interpret this run as proof that the workflow works.

## Implementation sequence

1. Establish a working branch and validate the execution environment. Preserve unrelated untracked files. The old claude/silly-brattain worktree directory is absent and its branch has no commits beyond feature/supervisor-orchestration; prune stale worktree metadata when write access permits.
2. Introduce the backend-independent agent contract and CLI adapters, reusing useful subprocess capture and recovery code.
3. Add a single delegation operation plus progress/result retrieval. Persist assignment, attempt, context, and orchestrator linkage without requiring DAG creation.
4. Normalize events and extract final results for one backend end to end, then support the other CLI formats.
5. Add MLflow configuration, trace/artifact export, export status, and retry handling against the server managed in quant-infra.
6. Add task checks and human evaluation recording in MLflow, followed by optional CLI reviewer support.
7. Demonstrate a bounded research task, then repeat from equivalent conditions with a second model and compare both in MLflow.
8. Document how to launch the supervisor, delegate work, inspect traces, evaluate results, retry telemetry export, and implement a custom agent adapter.

## Validation

- Verify the shared contract using a deterministic fake agent.
- Verify CLI normalization against representative success/failure event fixtures and observed live output.
- Confirm assignment failure and telemetry failure are represented separately.
- Confirm secrets are redacted before durable storage/export.
- Confirm exported context, tool results, final response, and evaluation are visible in MLflow.
- Confirm replay does not duplicate traces, usage, or assessments.
- Run a real orchestrator-to-worker assignment, then the same comparison task with a second model.

## Deferred

DAG tracking, automatic model routing, broad autonomous research scheduling, complete nested-agent observability, reconstruction of exact model contexts, and instrumentation inside backtest scripts.

## Current working-copy state

The plan is now maintained in `/Users/jplatta/repos/cubicle/docs/agent-mlflow-prototype.md`.
Implementation is on `feature/agent-mlflow-prototype`; the user created the branch
after this environment was unable to write Git references.
Existing unrelated untracked files have been preserved.
The earlier checkout in `/Users/jplatta/Documents/ChatGPT/Coding/cubicle-prototype`
is not the active implementation location.

### Implementation progress — 2026-11-28

- Added backend-independent assignment, configuration, observable event, and result
  contracts in `src/cubicle/agents.py`, plus an adapter protocol for future agents.
- Extracted all three CLI command builders into adapters with explicit capabilities;
  existing worker execution now uses those adapters.
- Validate bounded assignment outputs, completion criteria, workspace, and execution
  settings. Unsupported turn limits raise an error instead of being ignored.
- Added graph-independent delegation, streaming normalization, context capture,
  cancellation/recovery, executable checks, attributed assessments, and comparisons.
- Added `cubicle orchestrate` using the versioned standing role in
  `agents/orchestrator.md`, separate session/worker hook ownership, persisted launch
  commands, and a focused toolset without graph or LLM-judge operations. The v2
  common human rubric covers goal, completeness, scope, and intervention.
  Architecture graphic: `docs/notes/orchestrator-workers.svg`.
- Added normalized task names/categories, configurable frozen rubrics, typed named
  assessments, immutable text-output snapshots and before/after tracked diffs.
  Optional CLI reviewers grade copied evidence bundles; imports validate the saved
  rubric, preserve model/effort attribution, and avoid duplicate assessments.
  Missing dimensions remain ungraded. No additional live trial is required before use.
- Added replayable MLflow trace/run/artifact exports, model identity tags/names,
  separate per-attempt MLflow sessions, and requested effort metadata.
- Added a maintained worker model catalog. Defaults: Claude Sonnet 4.6, agy Gemini
  4 Carbon, Codex GPT-6.1 Terra; low effort wherever supported. Resolve and validate
  explicit model/effort before launch; do not infer historical model or effort.
- MLflow SDK is installed in this repo's venv. The endpoint is
  `http://localhost:5005`, experiment `cubicle`. This restricted session cannot reach
  the server; the user ran both real CLI workers and inspected their exported traces.
- Added a live demo, re-export support, and an artifact-proxy repair command.
  The user deleted the first demo records after a session-navigation issue;
  confirmation of fresh-run UI navigation is still pending.
- Validation: 107 regression tests passed with the venv on PATH and Git signing
  disabled for test fixtures; one MLflow-SQL integration module was skipped in this
  venv and one process-inspection test is blocked by the sandbox. The real MLflow
  SQL-store export/replay tests run separately in the research environment.
- Operational instructions: `docs/agent-mlflow-quickstart.md`. Full interactive
  orchestrator-to-worker behavior and live agy model/effort selection will be
  validated through ordinary use rather than an additional dedicated trial.
