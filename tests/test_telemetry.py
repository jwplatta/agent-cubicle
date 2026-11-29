"""Integration checks using the real MLflow SQL store, without a running server."""

import json
import shutil
from dataclasses import asdict
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cubicle import artifacts, delegation, evaluation, rubrics, store, telemetry
from cubicle.agents import AgentConfig, Assignment

mlflow = pytest.importorskip("mlflow")
pytest.importorskip("mlflow.store.tracking.sqlalchemy_store")


def test_mlflow_retry_uses_same_trace_spans_and_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MLFLOW_ENABLE_ASYNC_TRACE_LOGGING", "false")
    monkeypatch.setenv("MLFLOW_ENABLE_TELEMETRY", "false")
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    engine = create_engine(f"sqlite:///{tmp_path / 'cubicle.db'}")
    store.initialize_database(engine)
    assignment = rubrics.prepare(
        Assignment(
            "Inspect",
            str(tmp_path),
            ("context",),
            ("report",),
            ("evidence",),
            "session",
            AgentConfig("codex", model="model-a", reasoning_effort="low"),
            task_name="Inspect ingestion",
            category="review",
            grading_dimensions=("correctness", "is_concise"),
            artifact_files=("report.md",),
        )
    )
    with Session(engine) as db, db.begin():
        attempt = store.Attempt(
            assignment=asdict(assignment),
            status="succeeded",
            result={
                "started_at": "2026-11-28T20:00:00+00:00",
                "final_response": "report",
                "usage": {"input_tokens": 3, "output_tokens": 2},
            },
        )
        db.add(attempt)
        db.flush()
        attempt_id = attempt.id
    path = delegation.directory(tmp_path, attempt_id)
    path.mkdir(parents=True)
    (path / "normalized.jsonl").write_text(
        json.dumps(
            {
                "kind": "message",
                "payload": {"text": "report"},
                "source": "codex",
                "timestamp": "2026-11-28T20:00:01+00:00",
                "timestamp_provenance": "observed",
            }
        )
        + "\n"
    )
    (path / "terminal.json").write_text(
        json.dumps({"exit_code": 0, "timed_out": False, "finished_at": "2026-11-28T20:00:02+00:00"})
    )
    (path / "stdout.jsonl").write_text('{"type":"turn.completed"}\n')
    (path / "context.json").write_text(
        json.dumps(
            {
                "environment": {
                    "repository_root": "/work/research\n",
                    "branch": "feature/review\n",
                    "revision": "a" * 40 + "\n",
                }
            }
        )
    )
    (tmp_path / "report.md").write_text("Source-backed findings")
    artifacts.capture(path, assignment, {"final_response": "report"})
    first = telemetry.export_attempt(engine, tmp_path, attempt_id, uri)
    assert first["export_status"] == "exported", first
    second = telemetry.export_attempt(engine, tmp_path, attempt_id, uri)
    assert second == first
    from mlflow import MlflowClient
    from mlflow.tracing.client import TracingClient

    client = MlflowClient(tracking_uri=uri)
    experiment = client.get_experiment_by_name("cubicle")
    assert len(client.search_runs([experiment.experiment_id])) == 1
    trace = TracingClient(tracking_uri=uri).get_trace(first["trace_id"])
    assert len(trace.data.spans) == 2
    root = next(span for span in trace.data.spans if span.parent_id is None)
    assert root.inputs["objective"] == "Inspect"
    assert root.outputs["final_response"] == "report"
    assert root.name == "codex / model-a (requested)"
    assert trace.info.tags["cubicle.requested_model"] == "model-a"
    assert trace.info.tags["cubicle.observed_model"] == "unknown"
    assert trace.info.tags["mlflow.traceName"] == root.name
    assert trace.info.trace_metadata["mlflow.trace.session"] == attempt_id
    assert trace.info.trace_metadata["mlflow.sourceRun"] == first["run_id"]
    assert trace.info.tags["cubicle.orchestrator_session"] == "session"
    run = client.get_run(first["run_id"])
    assert run.data.tags["cubicle.model_source"] == "requested"
    assert run.data.tags["cubicle.reasoning_effort"] == "low"
    assert trace.info.tags["cubicle.reasoning_effort"] == "low"
    for tags in (run.data.tags, trace.info.tags):
        assert tags["cubicle.task_name"] == "Inspect ingestion"
        assert tags["cubicle.task_category"] == "review"
        assert tags["cubicle.rubric_version"] == "v1"
    assert run.data.tags["mlflow.runName"].startswith(root.name)
    for tags in (run.data.tags, trace.info.tags):
        assert tags["cubicle.workspace"] == str(tmp_path)
        assert tags["cubicle.repo_root"] == "/work/research"
        assert tags["cubicle.repo_branch"] == "feature/review"
        assert tags["cubicle.repo_commit"] == "a" * 40
    assert root.get_attribute("cubicle.workspace") == str(tmp_path)
    assert root.get_attribute("cubicle.repo_commit") == "a" * 40
    artifact_path = client.download_artifacts(first["run_id"], "artifacts/outputs/report.md")
    assert Path(artifact_path).read_text() == "Source-backed findings"
    grading_path = client.download_artifacts(first["run_id"], "grading.json")
    assert (
        json.loads(Path(grading_path).read_text())["dimensions"]["correctness"]["status"]
        == "ungraded"
    )
    assert len(client.get_metric_history(first["run_id"], "elapsed_seconds")) == 1
    assessment = evaluation.record(
        engine, attempt_id, "correctness", True, "Joe", "v1", "Reviewed report", ["report"]
    )
    third = telemetry.export_attempt(engine, tmp_path, attempt_id, uri)
    fourth = telemetry.export_attempt(engine, tmp_path, attempt_id, uri)
    assert third == fourth == first
    trace = TracingClient(tracking_uri=uri).get_trace(first["trace_id"])
    dimensions = [
        item
        for item in trace.info.assessments
        if item.metadata.get("assessment_kind") == "dimension"
    ]
    assert len(dimensions) == 1
    assert dimensions[0].assessment_id == assessment["id"]
    assert dimensions[0].metadata["dimension_definition"]
    measured = {
        item.name: item
        for item in trace.info.assessments
        if item.metadata.get("assessment_kind") == "measurement"
    }
    assert measured["timed_out"].value is False
    assert measured["reported_input_tokens"].value == 3
    assert "files_changed" not in measured
    assert len(trace.info.assessments) == len(measured) + len(dimensions)
    assert client.get_run(first["run_id"]).data.metrics["reported_output_tokens"] == 2
    assert not any(item.name == "is_concise" for item in trace.info.assessments)
    assert len(trace.data.spans) == 2
    # An existing run/trace must receive revised model evidence on replay.
    with Session(engine) as db, db.begin():
        attempt = db.get(store.Attempt, attempt_id)
        attempt.result = {**attempt.result, "observed_model": "provider-model-b"}
    assert telemetry.export_attempt(engine, tmp_path, attempt_id, uri) == first
    run = client.get_run(first["run_id"])
    trace = TracingClient(tracking_uri=uri).get_trace(first["trace_id"])
    for tags in (run.data.tags, trace.info.tags):
        assert tags["cubicle.requested_model"] == "model-a"
        assert tags["cubicle.observed_model"] == "provider-model-b"
        assert tags["cubicle.model_source"] == "reported"
    root = next(span for span in trace.data.spans if span.parent_id is None)
    assert root.name == "codex / provider-model-b (reported)"
    assert root.get_attribute("mlflow.llm.model") == "provider-model-b"
    assert trace.info.tags["mlflow.traceName"] == root.name
    assert len(client.search_runs([experiment.experiment_id])) == 1
    # Different workers in the same orchestration must not become turns of one
    # MLflow session: the run UI can otherwise open the other worker's trace.
    second_assignment = asdict(assignment)
    second_assignment["config"]["backend"] = "claude"
    with Session(engine) as db, db.begin():
        other = store.Attempt(
            assignment=second_assignment,
            status="succeeded",
            result={
                "started_at": "2026-11-28T20:00:00+00:00",
                "final_response": "other report",
                "observed_model": "claude-opus-4-6",
            },
        )
        db.add(other)
        db.flush()
        other_id = other.id
    other_path = delegation.directory(tmp_path, other_id)
    shutil.copytree(path, other_path)
    exported = telemetry.export_attempt(engine, tmp_path, other_id, uri)
    assert exported["export_status"] == "exported", exported
    other_trace = TracingClient(tracking_uri=uri).get_trace(exported["trace_id"])
    assert other_trace.info.trace_metadata["mlflow.trace.session"] == other_id
    assert other_trace.info.trace_metadata["mlflow.sourceRun"] == exported["run_id"]
    assert other_trace.info.tags["cubicle.orchestrator_session"] == "session"
    assert (
        other_trace.info.trace_metadata["mlflow.trace.session"]
        != (trace.info.trace_metadata["mlflow.trace.session"])
    )


def test_export_failure_preserves_execution_status(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'cubicle.db'}")
    store.initialize_database(engine)
    with Session(engine) as db, db.begin():
        attempt = store.Attempt(assignment={}, status="succeeded", result={"final_response": "ok"})
        db.add(attempt)
        db.flush()
        attempt_id = attempt.id
    delegation.directory(tmp_path, attempt_id).mkdir(parents=True)

    def unavailable(*args):
        raise ConnectionError("server unavailable")

    monkeypatch.setattr(telemetry, "_export", unavailable)
    assert telemetry.export_attempt(engine, tmp_path, attempt_id)["export_status"] == "failed"
    result = delegation.inspect_attempt(engine, attempt_id)
    assert result["status"] == "succeeded"
    assert result["result"]["final_response"] == "ok"
