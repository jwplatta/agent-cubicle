# Orchestrator and worker interaction

![Cubicle orchestrator and worker interaction](orchestrator-workers.svg)

`cubicle orchestrate` launches the configured native CLI with the standing role in
`agents/orchestrator.md`. The prompt and launch configuration are saved under a
new orchestrator session ID. Codex receives developer instructions; Claude receives
a system-prompt extension; the installed agy CLI receives an initial interactive
message because it has no supported system-prompt flag.

The orchestrator uses Cubicle's delegation tool or shell wrapper. Cubicle launches
a separate manager/worker process tree, assigns an attempt ID, selects explicit
model/effort settings, and replaces inherited routing variables. A separate parent
reference links the worker back to its orchestrator. Bare native CLI launches do
not establish that boundary and should not be used for managed workers.

The same registered hooks route by owner: orchestrator hooks go under
`orchestrators/SESSION_ID/hooks`; worker hooks go under `attempts/ATTEMPT_ID/hooks`.
All hooks use the same `hook_events` table, with distinct owner IDs and roles.
Direct CLI sessions use this same capture path under `sessions/ID/hooks`, without
automatic MLflow export.
Missing/conflicting worker identities fail closed. Provider conversation IDs stay
in native payloads; they do not choose Cubicle hook ownership. Fresh Claude workers
get a preassigned native UUID; Codex and agy IDs are captured from their output.

Workers have separate processes and conversations. They still share your user
account and native CLI tool configuration; use separate folders/worktrees to avoid
concurrent file edits. There is no operating-system security isolation implied.

Worker streams, hooks, outputs, artifacts, and measurements are exported to MLflow.
Orchestrator prompt/configuration and observed hooks are also exported in its own
MLflow run and trace. A supervisor records exits and crashes; an independent monitor
records lost supervisors, and the next startup recovers sessions after a machine
restart. Observed hooks provide partial conversation coverage. Human evaluation uses one
shared rubric and each assignment's completion criteria, independent of category.
Graph management and LLM judges are excluded from the normal orchestrator toolset.

The current CLI commands bypass native approval checks. There is no approval relay
from a worker to the orchestrator or user; permission hooks are observations, not
an interactive approval mechanism. Removing bypass flags alone does not implement
that relay.
