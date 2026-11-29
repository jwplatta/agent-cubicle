"""Exercise growing and terminal orchestrator exports against the real MLflow store."""

import json
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cubicle import orchestrator_lifecycle, orchestrator_telemetry, store

pytest.importorskip("mlflow.store.tracking.sqlalchemy_store")


@pytest.mark.parametrize(
    "status,exit_code,run_status",
    [("ended", 0, "FINISHED"), ("failed", 1, "FAILED"), ("interrupted", None, "KILLED")],
)
def test_export_growing_session_then_terminal_without_duplicate_run(
    tmp_path, monkeypatch, status, exit_code, run_status
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MLFLOW_ENABLE_ASYNC_TRACE_LOGGING", "false")
    monkeypatch.setenv("MLFLOW_ENABLE_TELEMETRY", "false")
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    engine = create_engine(f"sqlite:///{tmp_path / 'cubicle.db'}")
    store.initialize_database(engine)
    session_id = str(uuid.uuid4())
    directory = tmp_path / "orchestrators" / session_id
    (directory / "hooks").mkdir(parents=True)
    manifest = {
        "agent": {"backend": "codex", "model": "gpt-6.1-terra", "reasoning_effort": "low"},
        "cwd": str(tmp_path),
        "initial_message": "Review data",
        "command": "codex ...",
    }
    with Session(engine) as db, db.begin():
        db.add(store.OrchestratorSession(id=session_id, backend="codex", config=manifest))
    first = orchestrator_telemetry.export_session(engine, tmp_path, session_id, uri)
    assert first["status"] == "exported", first
    from mlflow import MlflowClient
    from mlflow.tracing.client import TracingClient

    client = MlflowClient(tracking_uri=uri)
    assert client.get_run(first["run_id"]).info.status == "RUNNING"
    hook = {
        "event_id": "event1",
        "event_type": "user_prompt_submit",
        "payload": {"prompt": "Check"},
        "observed_at": store.now().isoformat(),
        "owner_id": session_id,
        "owner_role": "orchestrator",
    }
    (directory / "hooks/event1.json").write_text(json.dumps(hook))
    orchestrator_lifecycle.finish(engine, directory, session_id, status, exit_code)
    second = orchestrator_telemetry.export_session(engine, tmp_path, session_id, uri)
    assert second["status"] == "exported", second
    assert second["run_id"] == first["run_id"]
    assert second["trace_id"] == first["trace_id"]
    assert client.get_run(first["run_id"]).info.status == run_status
    experiment = client.get_experiment_by_name("cubicle")
    assert len(client.search_runs([experiment.experiment_id])) == 1
    trace = TracingClient(tracking_uri=uri).get_trace(first["trace_id"])
    assert len(trace.data.spans) == 2
    assert trace.info.state.value == ("OK" if status == "ended" else "ERROR")
    root = next(span for span in trace.data.spans if span.parent_id is None)
    assert root.outputs["terminal"]["status"] == status
    third = orchestrator_telemetry.export_session(engine, tmp_path, session_id, uri)
    assert third == second


def test_export_failure_is_saved_for_retry(tmp_path):
    session_id = str(uuid.uuid4())
    directory = tmp_path / "orchestrators" / session_id
    directory.mkdir(parents=True)
    # Invalid URI fails locally without a network call or any agent execution.
    result = orchestrator_telemetry.export_session(None, tmp_path, session_id, "invalid://")
    assert result["status"] == "failed"
    assert result["error"]
    assert json.loads((directory / "export.json").read_text()) == result
