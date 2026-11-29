"""Replayable MLflow export. Telemetry failures never relaunch an agent."""

import fcntl
import hashlib
import json
import os
import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from cubicle import execution_metrics, redaction, store


def _update(engine, attempt_id, **values):
    with Session(engine) as db, db.begin():
        attempt = db.get(store.Attempt, attempt_id, with_for_update=True)
        attempt.result = {**attempt.result, **values}


def model_identity(config, result):
    """Keep a requested model distinguishable from provider-reported identity."""
    requested = config.get("model") or "unknown"
    observed = result.get("observed_model") or "unknown"
    source = (
        "reported"
        if observed != "unknown"
        else ("requested" if requested != "unknown" else "unknown")
    )
    model = observed if source == "reported" else requested
    label = f"{config['backend']} / {model} ({source})"
    return {
        "cubicle.backend": config["backend"],
        "cubicle.requested_model": requested,
        "cubicle.observed_model": observed,
        "cubicle.model": model,
        "cubicle.model_source": source,
        "cubicle.reasoning_effort": config.get("reasoning_effort") or "unspecified",
    }, label


def export_attempt(engine, home, attempt_id, tracking_uri=None):
    """Export or retry one completed attempt under a per-attempt interprocess lock."""
    from cubicle.delegation import directory

    run_dir = directory(home, attempt_id)
    try:
        with (run_dir / "export.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return _export(engine, run_dir, attempt_id, tracking_uri)
    except Exception as exc:
        error = redaction.redact_text(f"{type(exc).__name__}: {exc}")
        _update(engine, attempt_id, export_status="failed", export_error=error)
        return {"attempt_id": attempt_id, "export_status": "failed", "error": error}


def workspace_identity(assignment, run_dir):
    """Use launch-time evidence only; never reconstruct old state from a live repo."""
    context_path = run_dir / "context.json"
    context = json.loads(context_path.read_text()) if context_path.exists() else {}
    environment = context.get("environment", {})
    values = {
        "cubicle.workspace": assignment["workspace"],
        "cubicle.repo_root": environment.get("repository_root"),
        "cubicle.repo_branch": environment.get("branch"),
        "cubicle.repo_commit": environment.get("revision"),
    }
    return redaction.redact(
        {
            key: value.strip() if isinstance(value, str) and value.strip() else "unknown"
            for key, value in values.items()
        }
    )


def _export(engine, run_dir, attempt_id, tracking_uri):
    # Lazy imports allow worker capture to run even when the optional SDK is absent.
    from mlflow import MlflowClient
    from mlflow.entities import AssessmentSource, Feedback, Span, TraceInfo, TraceState
    from mlflow.entities.trace_location import MlflowExperimentLocation, TraceLocation
    from mlflow.tracing.client import TracingClient

    from cubicle.delegation import inspect_attempt

    attempt = inspect_attempt(engine, attempt_id)
    if attempt["status"] not in {"succeeded", "failed"}:
        raise ValueError("Only terminal attempts can be exported")
    result = attempt["result"]
    if not (run_dir / "terminal.json").exists():
        raise ValueError("No terminal execution evidence to export")
    uri = tracking_uri or os.environ.get("MLFLOW_TRACKING_URI", "http://localhost:5005")
    # Do not silently send the same attempt to a different tracking store on retry.
    if result.get("tracking_uri") and result["tracking_uri"] != uri:
        raise ValueError("Attempt is already associated with another tracking URI")
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "5")
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")
    client = MlflowClient(tracking_uri=uri)
    tracing = TracingClient(tracking_uri=uri)
    name = os.environ.get("CUBICLE_MLFLOW_EXPERIMENT", "cubicle")
    experiment = client.get_experiment_by_name(name)
    if not experiment:
        try:
            experiment_id = client.create_experiment(name)
        except Exception:
            experiment = client.get_experiment_by_name(name)
            if not experiment:
                raise
            experiment_id = experiment.experiment_id
    else:
        experiment_id = experiment.experiment_id
    config = attempt["assignment"]["config"]
    identity, label = model_identity(config, result)
    workspace = workspace_identity(attempt["assignment"], run_dir)
    tags = {
        **identity,
        **workspace,
        "cubicle.attempt_id": attempt_id,
        "mlflow.traceName": label,
        "cubicle.task_name": attempt["assignment"].get("task_name")
        or (attempt["assignment"]["objective"].splitlines()[0][:120]),
        "cubicle.task_category": attempt["assignment"].get("category", "other"),
        "cubicle.orchestrator_session": attempt["assignment"]["orchestrator_session"],
    }
    rubric = attempt["assignment"].get("rubric")
    if rubric is not None:
        tags["cubicle.rubric_version"] = rubric["version"]
        tags["cubicle.grading_dimensions"] = ",".join(rubric["dimensions"])
    if attempt["assignment"].get("review_of"):
        tags["cubicle.review_of"] = attempt["assignment"]["review_of"]
    if attempt["assignment"].get("comparison_case"):
        tags["cubicle.comparison_case"] = attempt["assignment"]["comparison_case"]
    run_id = result.get("mlflow_run_id")
    if not run_id:
        existing = client.search_runs(
            [experiment_id], f"tags.`cubicle.attempt_id` = '{attempt_id}'", max_results=1
        )
        run_id = (
            existing[0].info.run_id
            if existing
            else client.create_run(experiment_id, tags=tags).info.run_id
        )
        _update(engine, attempt_id, mlflow_run_id=run_id, tracking_uri=uri)
    # Refresh existing runs as well as new ones when metadata is improved or corrected.
    for key, value in {**tags, "mlflow.runName": f"{label} / {attempt_id[:8]}"}.items():
        client.set_tag(run_id, key, value)
    trace_id = "tr-" + attempt_id.replace("-", "")
    terminal = json.loads((run_dir / "terminal.json").read_text())
    measurements = execution_metrics.measurements(attempt, terminal)
    for key in ("execution_status", "exit_code", "timed_out"):
        if measurements.get(key) is not None:
            tags["cubicle." + key] = str(measurements[key]).lower()
            client.set_tag(run_id, "cubicle." + key, tags["cubicle." + key])
    start = datetime.fromisoformat(result["started_at"])
    end = datetime.fromisoformat(terminal["finished_at"])
    start_ns, end_ns = int(start.timestamp() * 1e9), int(end.timestamp() * 1e9)
    normalized_path = run_dir / "normalized.jsonl"
    rows = [json.loads(line) for line in normalized_path.read_text().splitlines()]
    for path in sorted((run_dir / "hooks").glob("*.json")):
        hook = redaction.redact(json.loads(path.read_text()))
        if (
            hook.get("owner_id", attempt_id) != attempt_id
            or hook.get("owner_role", "worker") != "worker"
        ):
            raise ValueError("Hook ownership does not match exported worker")
        rows.append(
            {
                "kind": "hook",
                "payload": hook,
                "source": "hook",
                "timestamp": hook.get("observed_at"),
                "timestamp_provenance": "observed" if hook.get("observed_at") else "unavailable",
            }
        )

    # Stable IDs make a retry an upsert rather than a second trace or second set of spans.
    def span(index, event=None):
        at = event.get("timestamp") if event else None
        instant = int(datetime.fromisoformat(at).timestamp() * 1e9) if at else start_ns
        span_id = hashlib.sha256(f"{attempt_id}:{index}".encode()).hexdigest()[:16]
        attributes = {
            "mlflow.traceRequestId": json.dumps(trace_id),
            "mlflow.spanType": json.dumps("UNKNOWN" if event else "AGENT"),
            "mlflow.spanInputs": json.dumps(event or attempt["assignment"]),
            "mlflow.spanOutputs": json.dumps(event["payload"] if event else result),
            "cubicle.timing_provenance": json.dumps(
                event["timestamp_provenance"] if event else "execution_wall_clock"
            ),
        }
        if event is None:
            attributes.update(
                {key: json.dumps(value) for key, value in {**identity, **workspace}.items()}
            )
            if identity["cubicle.model_source"] == "reported":
                attributes["mlflow.llm.model"] = json.dumps(identity["cubicle.observed_model"])
        return Span.from_dict(
            {
                "name": f"observed.{event['kind']}" if event else label,
                "trace_id": trace_id,
                "span_id": "0x" + span_id,
                "parent_span_id": "0x" + root_id if event else "",
                "start_time_unix_nano": instant if event else start_ns,
                "end_time_unix_nano": instant if event else end_ns,
                "status": {"code": "OK" if event or attempt["status"] == "succeeded" else "ERROR"},
                "attributes": attributes,
            }
        )

    root_id = hashlib.sha256(f"{attempt_id}:root".encode()).hexdigest()[:16]
    spans = [
        span("root"),
        *(
            span(
                "hook:" + event["payload"]["event_id"] if event.get("source") == "hook" else index,
                event,
            )
            for index, event in enumerate(rows)
        ),
    ]
    assessments = []
    for key, value in measurements.items():
        if value is None:
            continue
        feedback = Feedback(
            name=key,
            value=value,
            source=AssessmentSource("CODE", "cubicle.execution_metrics.v1"),
            trace_id=trace_id,
            create_time_ms=int(end.timestamp() * 1000),
            rationale="Observed execution measurement, not an outcome grade. See metrics.json "
            "for file scope and provider-reported token accounting.",
            metadata={"assessment_kind": "measurement", "evidence": "metrics.json"},
        )
        feedback.assessment_id = (
            "a-" + uuid.uuid5(uuid.NAMESPACE_URL, f"{attempt_id}/measurement/v1/{key}").hex
        )
        assessments.append(feedback)
    for item in result.get("evaluations", []):
        feedback = Feedback(
            name=item["name"],
            value=item["value"],
            rationale=item["rationale"],
            source=AssessmentSource(item["source_type"], item["evaluator"]),
            trace_id=trace_id,
            create_time_ms=item["created_at_ms"],
            metadata={
                "rubric_version": item["rubric_version"],
                "assessment_kind": item.get("kind", "dimension"),
                "dimension_definition": json.dumps(item.get("definition")),
                "review_attempt_id": item.get("review_attempt_id", ""),
                "reviewer_config": json.dumps(item.get("reviewer_config")),
                "evidence": json.dumps(item["evidence"]),
            },
        )
        feedback.assessment_id = item["id"]
        assessments.append(feedback)
    # MLflow expands a session into turns across runs. Sharing the orchestrator ID
    # here can navigate from one worker run to a different worker's first trace.
    metadata = {
        "mlflow.sourceRun": run_id,
        "mlflow.trace.session": attempt_id,
        "cubicle.orchestrator_session": tags["cubicle.orchestrator_session"],
        "cubicle.exported_at": store.now().isoformat(),
    }
    if result.get("usage"):
        metadata["mlflow.trace.tokenUsage"] = json.dumps(result["usage"])
    info = TraceInfo(
        trace_id=trace_id,
        trace_location=TraceLocation.from_dict(
            {
                "type": "MLFLOW_EXPERIMENT",
                "mlflow_experiment": MlflowExperimentLocation(experiment_id).to_dict(),
            }
        ),
        request_time=int(start.timestamp() * 1000),
        execution_duration=max(0, int((end - start).total_seconds() * 1000)),
        state=TraceState.OK if attempt["status"] == "succeeded" else TraceState.ERROR,
        client_request_id=attempt_id,
        tags=tags,
        trace_metadata=metadata,
        request_preview=attempt["assignment"]["objective"][:1000],
        response_preview=(result.get("final_response") or "")[:1000],
        assessments=assessments,
    )
    tracing.log_spans(experiment_id, spans)
    tracing.start_trace(info)
    # Explicitly update mutable tags so replay also relabels already-exported traces.
    tracing.set_trace_tags(trace_id, tags)
    client.log_dict(run_id, attempt, "attempt.json")
    from cubicle.evaluation import grading_status

    client.log_dict(run_id, grading_status(attempt), "grading.json")
    client.log_dict(
        run_id,
        {
            "measurements": measurements,
            "file_measurement": result.get("file_metrics", {}).get("file_measurement"),
            "raw_reported_usage": result.get("usage"),
            "exit_code_source": terminal.get("exit_code_source", "unknown"),
        },
        "metrics.json",
    )
    for filename in (
        "context.json",
        "launch.json",
        "normalized.jsonl",
        "stdout.jsonl",
        "stderr.log",
    ):
        path = run_dir / filename
        if path.exists():
            client.log_artifact(run_id, str(path), "evidence")
    if (run_dir / "hooks").exists():
        client.log_artifacts(run_id, str(run_dir / "hooks"), "evidence/hooks")
    for path in run_dir.glob("check-*.json"):
        client.log_artifact(run_id, str(path), "checks")
    artifact_dir = run_dir / "artifacts"
    if artifact_dir.exists():
        client.log_artifacts(run_id, str(artifact_dir), "artifacts")
    for key, value in measurements.items():
        if isinstance(value, (int, float)):
            client.log_metric(
                run_id,
                key,
                int(value) if isinstance(value, bool) else value,
                timestamp=int(end.timestamp() * 1000),
                step=0,
            )
    client.set_terminated(run_id, "FINISHED" if attempt["status"] == "succeeded" else "FAILED")
    _update(
        engine,
        attempt_id,
        export_status="exported",
        export_error=None,
        mlflow_trace_id=trace_id,
        mlflow_run_id=run_id,
        tracking_uri=uri,
    )
    return {
        "attempt_id": attempt_id,
        "export_status": "exported",
        "trace_id": trace_id,
        "run_id": run_id,
        "tracking_uri": uri,
    }
