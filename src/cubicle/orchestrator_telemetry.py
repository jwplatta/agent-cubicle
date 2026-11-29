"""Retryable MLflow runs and observed-hook traces for orchestrator sessions."""

from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path

from sqlalchemy.orm import Session

from cubicle import redaction, store
from cubicle.telemetry import model_identity


def export_session(engine, home, session_id, tracking_uri=None):
    directory = Path(home) / "orchestrators" / session_id
    with (directory / "export.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = directory / "export.json"
        record = json.loads(path.read_text()) if path.exists() else {}
        try:
            _export(engine, directory, session_id, tracking_uri, record)
            record.update(
                status="exported", error=None, terminal=(directory / "terminal.json").exists()
            )
        except Exception as exc:
            record.update(
                status="failed", error=redaction.redact_text(f"{type(exc).__name__}: {exc}")
            )
        temporary = directory / "export.tmp"
        temporary.write_text(json.dumps(record, indent=2))
        temporary.replace(path)
        return record


def _export(engine, directory, session_id, tracking_uri, record):
    from mlflow import MlflowClient
    from mlflow.entities import Span, TraceInfo, TraceState
    from mlflow.entities.trace_location import MlflowExperimentLocation, TraceLocation
    from mlflow.tracing.client import TracingClient

    uri = tracking_uri or os.environ.get("MLFLOW_TRACKING_URI", "http://localhost:5005")
    if record.get("tracking_uri", uri) != uri:
        raise ValueError("Session already belongs to another MLflow tracking store")
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "5")
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")
    client, tracing = MlflowClient(tracking_uri=uri), TracingClient(tracking_uri=uri)
    name = os.environ.get("CUBICLE_MLFLOW_EXPERIMENT", "cubicle")
    experiment = client.get_experiment_by_name(name)
    if experiment is None:
        try:
            experiment_id = client.create_experiment(name)
        except Exception:
            experiment = client.get_experiment_by_name(name)
            if experiment is None:
                raise
            experiment_id = experiment.experiment_id
    else:
        experiment_id = experiment.experiment_id
    with Session(engine) as db:
        session = db.get(store.OrchestratorSession, session_id)
        manifest = session.config
        start = session.created_at
        workers = [
            worker.id
            for worker in db.query(store.Attempt).all()
            if worker.assignment.get("orchestrator_session") == session_id
        ]
    terminal_path = directory / "terminal.json"
    terminal = json.loads(terminal_path.read_text()) if terminal_path.exists() else None
    end = datetime.fromisoformat(terminal["finished_at"]) if terminal else store.now()
    # SQLite drops timezone information from SQLAlchemy DateTime columns.
    if start.tzinfo is None:
        from datetime import timezone

        start = start.replace(tzinfo=timezone.utc)
    identity, label = model_identity(manifest["agent"], {})
    status = terminal["status"] if terminal else "active"
    tags = {
        **identity,
        "cubicle.role": "orchestrator",
        "cubicle.orchestrator_session": session_id,
        "cubicle.workspace": manifest["cwd"],
        "cubicle.execution_status": status,
        "mlflow.runName": f"orchestrator / {label} / {session_id[:8]}",
        "mlflow.traceName": f"orchestrator / {label}",
    }
    run_id = record.get("run_id")
    if not run_id:
        runs = client.search_runs(
            [experiment_id],
            f"tags.`cubicle.orchestrator_session` = '{session_id}' AND tags.`cubicle.role` = 'orchestrator'",
            max_results=1,
        )
        run_id = (
            runs[0].info.run_id
            if runs
            else client.create_run(
                experiment_id, start_time=int(start.timestamp() * 1000), tags=tags
            ).info.run_id
        )
    record.update(run_id=run_id, tracking_uri=uri)
    for key, value in tags.items():
        client.set_tag(run_id, key, value)
    trace_id = "tr-" + session_id.replace("-", "")
    root_id = hashlib.sha256(f"{session_id}:root".encode()).hexdigest()[:16]
    start_ns, end_ns = int(start.timestamp() * 1e9), int(end.timestamp() * 1e9)

    def span(key, payload, event=None):
        instant = (
            int(datetime.fromisoformat(event["observed_at"]).timestamp() * 1e9)
            if event
            else start_ns
        )
        return Span.from_dict(
            {
                "name": f"observed.{event['event_type']}" if event else tags["mlflow.traceName"],
                "trace_id": trace_id,
                "span_id": "0x" + hashlib.sha256(f"{session_id}:{key}".encode()).hexdigest()[:16],
                "parent_span_id": "0x" + root_id if event else "",
                "start_time_unix_nano": instant,
                "end_time_unix_nano": instant if event else end_ns,
                "status": {
                    "code": "ERROR" if terminal and status != "ended" and not event else "OK"
                },
                "attributes": {
                    "mlflow.traceRequestId": json.dumps(trace_id),
                    "mlflow.spanType": json.dumps("UNKNOWN" if event else "AGENT"),
                    "mlflow.spanInputs": json.dumps(payload),
                    "mlflow.spanOutputs": json.dumps(
                        event["payload"]
                        if event
                        else {"terminal": terminal, "worker_attempt_ids": workers}
                    ),
                    "cubicle.timing_provenance": json.dumps(
                        "observed_hook" if event else "supervisor_wall_clock"
                    ),
                },
            }
        )

    hooks = []
    for path in sorted((directory / "hooks").glob("*.json")):
        event = redaction.redact(json.loads(path.read_text()))
        if event.get("owner_id") != session_id or event.get("owner_role") != "orchestrator":
            raise ValueError("Orchestrator hook ownership mismatch")
        if event.get("observed_at"):
            hooks.append(event)
    spans = [
        span("root", manifest),
        *(span(event["event_id"], event["payload"], event) for event in hooks),
    ]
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
        state=(TraceState.OK if status == "ended" else TraceState.ERROR)
        if terminal
        else TraceState.IN_PROGRESS,
        client_request_id=session_id,
        tags=tags,
        trace_metadata={"mlflow.sourceRun": run_id, "mlflow.trace.session": session_id},
        request_preview=(manifest.get("initial_message") or "Interactive orchestrator session")[
            :1000
        ],
        response_preview=status,
    )
    tracing.log_spans(experiment_id, spans)
    tracing.start_trace(info)
    tracing.set_trace_tags(trace_id, tags)
    client.log_dict(run_id, manifest, "session.json")
    client.log_dict(
        run_id,
        {
            "terminal": terminal,
            "worker_attempt_ids": workers,
            "hook_events": len(hooks),
            "coverage": "observed hooks; not a full native transcript",
        },
        "lifecycle.json",
    )
    if (directory / "hooks").exists():
        client.log_artifacts(run_id, str(directory / "hooks"), "hooks")
    if terminal:
        client.log_metric(run_id, "duration_seconds", max(0, (end - start).total_seconds()))
        if terminal.get("exit_code") is not None:
            client.log_metric(run_id, "exit_code", terminal["exit_code"])
        client.set_terminated(
            run_id,
            "FINISHED" if status == "ended" else "KILLED" if status == "interrupted" else "FAILED",
            end_time=int(end.timestamp() * 1000),
        )
    record["trace_id"] = trace_id
