# Agent and MLflow prototype

Cubicle launches the installed Codex, Claude Code, and agy CLIs as worker
subprocesses. The orchestrator delegates through MCP or the Cubicle CLI. Each
assignment has durable execution evidence, a separate correctness assessment,
and a retryable MLflow export. No task graph is required.

## Setup

From this checkout, install the telemetry extra and initialize the database:

```bash
make install
make dev  # project environment for this guide's demo and tests
export PATH="$PWD/.venv/bin:$PATH"
export MLFLOW_TRACKING_URI=http://localhost:5005
export CUBICLE_MLFLOW_EXPERIMENT=cubicle
# Set CUBICLE_DATABASE_URL to your existing Cubicle database if it is not
# already configured in ~/.cubicle/.env.
cubicle db-init
```

Schema version 10 uses one `hook_events` table for direct CLI, worker, and
orchestrator observations. Historical graph records are retained, but graph
execution is removed. Direct sessions use the same capture pipeline without
automatic MLflow export. See [hook capture](AGENT_HOOKS.md).
The SDK is optional for capture: missing dependencies or a server outage mark
export as failed without rerunning work or changing execution success.

Shared settings can be persisted using `cubicle set-env MLFLOW_TRACKING_URI
http://localhost:5005` and `cubicle set-env CUBICLE_MLFLOW_EXPERIMENT cubicle`.
Cubicle runs on the host, so localhost refers to the machine running the native
CLIs. Database and MLflow services are configured separately.

## Orchestrator workflow

Approved model IDs and effort levels are maintained in
`src/cubicle/worker_models.yaml`. Inspect them with `cubicle worker-models` or the
MCP tool `list_worker_models`. Defaults are resolved and persisted before launch:

| Backend | Model passed to CLI | Default effort |
| --- | --- | --- |
| Claude | `claude-sonnet-4-6` | `low` |
| agy | `gemini-4-carbon` | `low` |
| Codex | `gpt-6.1-terra` | `low` |

Set `config.reasoning_effort` or the MCP `reasoning_effort` argument to override
effort. The demo accepts `--effort`. Unsupported model/effort combinations fail
before launch. Haiku 4.5 has no supported effort flag, so it receives none.
The 1M Claude variants require explicit selection and may incur extra usage charges.
The same effort label across providers does not mean the same amount of compute.
Live account access and agy per-model effort behavior still depend on the CLI.
For a private catalog, set `CUBICLE_WORKER_MODELS` to an alternate YAML file.

Model aliases such as `sonnet`, `opus`, `carbon`, and `terra` resolve to the pinned
IDs in that file. New runs record `cubicle.reasoning_effort` on both the MLflow run
and trace. Re-exporting historical attempts does not infer an effort setting that
was never recorded.

Launch `cubicle orchestrate` to start the configured interactive orchestrator.
Its canonical standing prompt is `agents/orchestrator.md`, bundled with the CLI
and deployed as a versioned copy. No additional skill is required. Codex is the
default orchestrator backend; select another with `cubicle orchestrate claude` or
`cubicle orchestrate agy`. Add an initial request as a quoted argument, or use
`--model` and `--effort` for a one-time override. `--backend` remains supported.
Set the default backend and each agent's preset in `~/.cubicle/config.yaml`:

```yaml
orchestrator:
  backend: codex
  agents:
    codex: {model: gpt-6.1-terra, reasoning_effort: low}
    claude: {model: claude-sonnet-4-6, reasoning_effort: low}
    agy: {model: gemini-4-carbon, reasoning_effort: low}
```

Existing configurations using `orchestrator.model` and `reasoning_effort` continue
to work for their configured backend. For other agents, missing settings use the
model catalog defaults. An explicit model without `--effort` uses that model's
catalog default effort.
The normal toolset excludes LLM judges; explicit optional review commands remain
available. The former graph-based supervisor workflow has been removed.
Native CLI authentication is reused.

`make install` registers native hooks for Claude, Codex, and agy. Other installation
methods register them on the first `cubicle orchestrate` launch. Codex may require
its native hook trust step; existing disabled-hook settings are preserved.
`cubicle orchestrate` refreshes the shared routing helpers on startup. Its initial session record contains the
prompt/hash, full redacted launch command, selected model/effort, and working path.
Use get_orchestrator_session/get_orchestrator_events to inspect available records.

Each new orchestrator session also gets its own MLflow run and trace in `cubicle`.
An independent monitor exports observed hooks about every 15 seconds, and again
when the CLI exits. Its trace uses its own session ID; worker runs remain separate.
These are observed hook records, not a complete native chat transcript or inferred
model calls. Hooks must be installed to capture conversation/tool evidence.

Cubicle supervises the interactive CLI while keeping it attached to your terminal.
A zero exit ends the run; nonzero exits/crashes fail it; termination signals mark
it interrupted. Ctrl+C that only cancels a turn keeps the session open. Exit codes,
termination signals, and final timestamps are saved in local `terminal.json`.
If the supervisor is killed, a separate monitor records an interruption with an
unknown CLI exit code. After a machine shutdown or loss of both processes, the
next `cubicle orchestrate` startup recovers the session in the background. The
recovery timestamp is detection time, not a claimed exact crash time.

MLflow failures are recorded in `orchestrators/SESSION_ID/export.json`; local
capture continues and exports retry while active or on the next startup. No
process can write during a power loss: recovery relies on the saved session files.
Existing sessions created before this lifecycle monitor are not backfilled.

The CLI currently bypasses normal approval prompts, allowing workers to proceed
without per-command approval. OS permissions and service authentication still
apply; there is no interactive approval relay. See
`docs/notes/orchestrator-workers.svg` for the interaction diagram.

1. Call `delegate_assignment` with an objective, workspace, supplied context
   contents, expected outputs, completion criteria, orchestrator session reference,
   backend, optional model, and execution limits. The default hard elapsed limit
   is 600 seconds. `max_turns` is supported only by Claude.
2. Inspect `get_attempt` and `get_attempt_events` while work is running. The event
   cursor is a byte offset; use the returned `next_offset` to continue polling.
3. Review the final response and referenced output files. `succeeded` means a zero
   CLI exit code plus a provider completion marker; it does not grade correctness.
4. Use `run_attempt_check` with an executable argument list for task-specific checks.
   Use `record_attempt_evaluation` for attributed human or reviewer assessments.
   Provide a rubric version, rationale, and evidence. Label model reviews
   `LLM_JUDGE`; reserve `HUMAN` for actual human feedback.
5. Call `export_attempt` after adding evaluations or to retry a failed export.
   Inspect traces and assessments in the `cubicle` experiment. Each attempt also
   has an MLflow run containing its redacted native stream and context artifacts.

Use `cancel_attempt` to request process-group termination, after process identity
verification. A cancellation request does not establish that every descendant
stopped. Use `recover_attempt` to reconcile a terminal marker or mark an
unverifiable manager as `unknown`. Review side effects before dispatching a retry;
recovery never relaunches a worker.

## Task metadata, artifacts, and grading

Automatic measurements apply to all task categories, including non-programming
work. Each completed attempt exports elapsed_seconds, execution_status, exit_code,
and an explicit timed_out flag, plus reported token fields when supplied by the
CLI. They appear as CODE measurements on traces and numeric run metrics where
applicable; metrics.json preserves their context. Missing historical timeout flags
remain unknown: native exit code 124 alone does not prove a harness timeout.
Input/cache/output token accounting differs by provider; only reported fields are
exported, and no total is invented when the provider does not supply one.

File measurements compare workspace contents immediately before and after CLI
execution: files_changed, lines_added, lines_deleted, and non_text_files_changed.
They exclude pre-existing changes that the worker left unchanged and still work
when the worker commits changes. Renames count as removed/added paths. Line counts
use a text diff of UTF-8 files; binary/symlink changes have file counts only.
For Git workspaces the scope is tracked and nonignored files under the workspace;
for ordinary folders it excludes generated directories such as .git, .venv,
node_modules, and Python caches. Cubicle's current attempt spool is also excluded.
Only counts and scope metadata are persisted; before/after file contents used for
counting are held in memory. Scans are bounded to 5,000 files, 5 MiB per file, and
64 MiB per snapshot. Incomplete scans leave file counts unknown rather than zero.
Counts describe observed workspace changes; concurrent writers can affect them.
Older attempts cannot reconstruct these counts from the current workspace.

These measurements are independent of correctness assessments and require no
human or LLM judge. The demo's report_structure remains a separate format check.

Use `cubicle evaluation-config` or MCP `list_evaluation_config` to inspect the
category vocabulary and available dimensions. Edit `src/cubicle/evaluation_config.yaml`
or set `CUBICLE_EVALUATION_CONFIG` to a private YAML configuration. Normalize
categories to `implementation`, `debugging`, `refactoring`, `research`, `review`,
`documentation`, or `other`; configured aliases such as `bugfix` resolve before
dispatch. Unknown categories are rejected. A missing task name falls back to a
short form of the objective.

Add these fields to an assignment JSON or supply their MCP equivalents:

```json
{
  "task_name": "Fix duplicate ingestion events",
  "category": "debugging",
  "grading_dimensions": ["goal_met", "completeness", "scope_adherence", "intervention"],
  "artifact_files": ["reports/findings.md", "tests/results.json"]
}
```

These are additional fields; the objective, workspace, context, outputs, completion
criteria, orchestrator session, and agent configuration are still required.
The shared human rubric (v1) asks goal_met (yes/partially/no), completeness (boolean),
scope_adherence (boolean), and intervention (none/minor/major). Rationale supplies
notes. Categories organize tasks; task-specific completion criteria define success.
Legacy correctness/is_concise dimensions remain selectable, but LLM judging is not
part of the normal orchestrator workflow. An empty list opts out. Definitions,
value types, and rubric version are frozen at dispatch. Changing the catalog later
does not change an existing assignment's rubric. Custom dimensions support boolean,
integer, number, or string values, optional numeric min/max, choices, and allowed
sources (`HUMAN`, `CODE`, `LLM_JUDGE`). Bump the version when changing a rubric.

New attempts capture a redacted assignment, rubric, final response, before/after
tracked working-tree patches, and selected output files in an artifact manifest.
The patches are each against HEAD; compare them to distinguish pre-existing changes
from worker changes. They exclude untracked files. Select output files explicitly
using workspace-relative paths. Missing files, paths resolving outside the workspace,
binary files, and files over 10 MiB are listed with a capture status rather than
silently treated as captured. This version snapshots UTF-8 text outputs only.
Snapshots are preserved on replay; artifact/export errors do not change execution
success. MLflow stores these under the run's `artifacts` directory, and check
results under `checks`. Task name/category and rubric metadata are run/trace tags.

The optional legacy CLI-judge commands remain available outside the normal
orchestrator workflow. Human review is the default; no reviewer is launched
automatically. If explicitly opting into a CLI judge for a compatible rubric:

```bash
cubicle attempt review TARGET_ATTEMPT_ID --backend claude
cubicle attempt get REVIEW_ATTEMPT_ID
# When the reviewer succeeds:
cubicle attempt import-review TARGET_ATTEMPT_ID REVIEW_ATTEMPT_ID
cubicle attempt export TARGET_ATTEMPT_ID
```

MCP equivalents are `start_attempt_review`, `get_attempt`, `import_attempt_review`,
and `export_attempt`. Reviewer model and effort can be overridden using the normal
approved model settings (`--model` / `--effort` from the CLI). The reviewer operates
on a copied evidence bundle and produces a captured `review.json`; no API judge is
needed. Scores are validated and imported atomically with reviewer identity, model,
effort, rationale, evidence, and saved dimension definitions. Re-importing the same
review does not duplicate assessments. Reviewers are never launched automatically.

Human or orchestrator-provided assessments can use `record_attempt_evaluation` or:

```bash
cubicle attempt grade TARGET_ATTEMPT_ID --name goal_met --value '"yes"' \
  --evaluator Joe --rubric-version v1 --rationale 'Reviewed the result and evidence' \
  --evidence artifacts/outputs/reports/findings.md
cubicle attempt export TARGET_ATTEMPT_ID
```

Use `--source LLM_JUDGE` for model reviews; do not label them HUMAN. Code checks
remain independent assessments and do not automatically grade a selected dimension.
`get_attempt` and the run's `grading.json` show locally recorded grading coverage.
Dimensions without an assessment remain ungraded, with no synthetic pass value.
Human feedback added directly in MLflow remains in MLflow; it is not mirrored into
the local grading-status file. After export, select the assessment names as columns
on the MLflow traces page to compare correctness, is_concise, or custom dimensions.

## Assignment JSON

Save an assignment as JSON. Context entries are actual supplied text, not paths
automatically read by Cubicle; instruct the worker explicitly to read any needed
data or source files.

```json
{
  "objective": "Inspect the repository and report the existing data ingestion entry points.",
  "workspace": "/absolute/path/to/repository",
  "context": ["Read-only investigation. Cite file paths and functions."],
  "outputs": ["A concise report in the final response"],
  "completion_criteria": ["Identify the entry points and cite supporting source files"],
  "orchestrator_session": "prototype-demo-1",
  "comparison_case": "ingestion-entry-points-v1",
  "config": {"backend": "claude", "max_turns": 10, "max_seconds": 600}
}
```

```bash
cubicle attempt delegate assignment.json
cubicle attempt get ATTEMPT_ID
cubicle attempt events ATTEMPT_ID --offset 0
cubicle attempt export ATTEMPT_ID
cubicle attempt cancel ATTEMPT_ID
```

The delegate command returns immediately. Python manages a detached worker
manager that launches the native CLI; a Bash script can call these commands.

## Comparisons and evidence

A prepared two-worker demonstration uses equivalent clean Git fixtures and a
small backtest review task. Run it from your terminal:

```bash
.venv/bin/python scripts/demo_agent_mlflow.py --agent claude --agent codex
```

To exercise the actual orchestrator instead of direct Python dispatch:

```bash
.venv/bin/python scripts/demo_agent_mlflow.py --orchestrate --agent claude --agent codex
```

This creates an isolated demo database/workspaces and opens `cubicle orchestrate`
with a prepared plan. The orchestrator must delegate the assignments, inspect
results, run the format checks, and export the traces. Model/effort defaults remain
explicit; human grades stay unfilled. Worker traces appear while the session runs.
Once the orchestrator says the tasks are ready, exit its interactive CLI to let the
script print its audit and comparison. `orchestrator-audit.json` records session and
worker IDs, owner/parent links, hook event counts, and export status. Missing hook
evidence is reported as incomplete, not proof that hook routing was exercised.
Use `--orchestrator-backend`, `--orchestrator-model`, and `--orchestrator-effort` to
override the configured orchestrator independently from the worker selections.

To select models, use `--agent claude=MODEL --agent codex=MODEL`. The script creates
an isolated demo database and workspaces under `~/.cubicle/prototype-demos`, checks
report structure, exports both attempts to `cubicle`, and writes `comparison.json`.
Research correctness still requires review. Existing account quota guards apply.

Runs and traces expose `cubicle.backend`, `cubicle.requested_model`, and
`cubicle.observed_model` tags. `cubicle.model` prefers reported identity, then an
explicit request; `cubicle.model_source` records `reported`, `requested`, or
`unknown`. Run names and trace names include that distinction. A CLI default is
not inferred from mutable configuration when the stream does not report it.
Each attempt has its own MLflow session ID so run-to-trace navigation stays with
that worker. `cubicle.orchestrator_session` retains the shared orchestration ID
as a tag; it is deliberately separate from MLflow's session/turn grouping.
Refresh existing metadata without rerunning workers:

```bash
.venv/bin/python scripts/demo_agent_mlflow.py --reexport /absolute/path/to/demo-folder
```

Run the same bounded task from equivalent repository/data states with a second
model and the same rubric. Keep `config.session_id` unset for fresh sessions;
reuse a session only for follow-up work and record that decision. Share a
`comparison_case` across the attempts, then call `compare_attempts` to inspect
models, usage, evaluations, recorded-input matching, and comparison caveats.

Runs and traces expose `cubicle.workspace`, `cubicle.repo_root`,
`cubicle.repo_branch`, and `cubicle.repo_commit` tags, also available as root-span
attributes. Repository fields come from the snapshot taken before worker execution.
Non-repository folders and missing historical fields remain `unknown`; detached
HEAD has an unknown branch but still records its commit. Re-export does not read
the repository's current state to fill missing historical fields.

Cubicle saves the supplied assignment, rendered prompt, ancestor instruction
files, CLI version, Git revision, tracked diff, and working-tree status before
worker execution. Existing orchestrator hook events matching the supplied session
reference are included as a dispatch-time snapshot. This is partial orchestrator
evidence. Untracked file contents, hidden model contexts, and external data are
not automatically snapshotted: use immutable data references or prepared clean
workspaces for comparisons. Model identity is reported separately from the
requested model, and may be unavailable.

Native streams are redacted before writing. Normalized events retain observable
payloads and observation timestamps; trace event spans are instantaneous evidence
records, not inferred model calls or tool durations. Missing usage remains unknown.
Worker-owned hooks are stored separately from orchestrator hooks and included in
worker trace exports. Provider-native conversation IDs do not select hook owners.
Backtest runs remain separate; record their MLflow IDs as evidence references.

Exports use stable attempt-derived trace/span IDs, stable assessment IDs, a
per-attempt export lock, and a tagged MLflow run. A retry updates the same records.
Do not run concurrent exporters on different hosts against the same attempt spool.

## Custom Python agents

Set `CUBICLE_AGENT_ADAPTER_MODULE` to an importable module exposing
`create_adapter(backend)`. Its adapter implements `AgentAdapter`: a `capabilities`
set and `command(prompt, config)` returning an executable argument list. It may
launch a Python agent that uses a model API, while Cubicle owns process lifecycle,
capture, persistence, and export. This keeps provider implementations replaceable.

Custom agents emit JSON lines to stdout. They can emit arbitrary observable
records, followed by a completion record:

```json
{"type":"result","status":"succeeded","final_response":"Report...","usage":{"input_tokens":12,"output_tokens":5}}
```

Exit zero as well as emit the completion record for successful execution. The
module must be importable by the interpreter running Cubicle and its manager
subprocess. Custom factory support is an extension point; no model API agent or
API authentication is bundled.

## Current validation limits

The implementation is tested with deterministic worker processes and a real local
MLflow SQL store, including replay, redaction, trace/span/run deduplication, and
assessment updates. Live provider execution and the user's server on port 5005
remain unverified from the restricted development session. CLI normalization for
Claude and agy requires live-output confirmation before treating it as complete.
