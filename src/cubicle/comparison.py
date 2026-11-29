"""Side-by-side attempt evidence and explicit limits on comparability."""

import hashlib
import json

from cubicle import delegation


def compare(engine, home, attempt_ids):
    if len(attempt_ids) < 2:
        raise ValueError("Comparison requires at least two attempts")
    rows = []
    fingerprints = []
    for attempt_id in attempt_ids:
        attempt = delegation.reconcile(engine, home, attempt_id)
        assignment, result = attempt["assignment"], attempt["result"]
        path = delegation.directory(home, attempt_id) / "context.json"
        context = json.loads(path.read_text()) if path.exists() else {}
        environment = context.get("environment", {})
        conditions = {
            key: assignment[key]
            for key in ("objective", "context", "outputs", "completion_criteria")
        }
        conditions["rubric"] = assignment.get("rubric")
        conditions["repository"] = {
            key: environment.get(key)
            for key in ("revision", "working_tree", "tracked_diff", "instructions")
        }
        fingerprints.append(
            hashlib.sha256(json.dumps(conditions, sort_keys=True).encode()).hexdigest()
        )
        caveats = []
        if not environment.get("revision"):
            caveats.append("Repository revision is unavailable")
        if "??" in (environment.get("working_tree") or ""):
            caveats.append("Untracked file contents were not snapshotted")
        if assignment["config"].get("session_id"):
            caveats.append("Worker session was resumed")
        from cubicle.evaluation import grading_status

        rows.append(
            {
                "attempt_id": attempt_id,
                "status": attempt["status"],
                "task_name": assignment.get("task_name"),
                "category": assignment.get("category"),
                "grading": grading_status(attempt),
                "backend": assignment["config"]["backend"],
                "requested_model": assignment["config"].get("model"),
                "reasoning_effort": assignment["config"].get("reasoning_effort"),
                "observed_model": result.get("observed_model"),
                "usage": result.get("usage"),
                "evaluations": result.get("evaluations", []),
                "mlflow_trace_id": result.get("mlflow_trace_id"),
                "caveats": caveats,
            }
        )
    return {
        "attempts": rows,
        "matching_recorded_inputs": len(set(fingerprints)) == 1,
        "comparison_limit": "Recorded inputs do not establish equality of external data or "
        "hidden CLI context; compare the model together with its CLI harness.",
    }
