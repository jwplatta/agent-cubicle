from dataclasses import asdict, replace
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cubicle import artifacts, delegation, evaluation, reviews, rubrics, store
from cubicle.agents import AgentConfig, Assignment
from cubicle.worker_models import resolve


@pytest.fixture
def target(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'attempts.db'}")
    store.initialize_database(engine)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    assignment = rubrics.prepare(
        Assignment(
            "Fix ingestion",
            str(workspace),
            (),
            ("report",),
            ("check",),
            "orchestrator",
            AgentConfig("claude"),
            task_name="Fix ingestion",
            category="bugfix",
            grading_dimensions=("correctness", "is_concise"),
            artifact_files=("report.md", "missing.txt", "binary.bin", "outside.txt"),
        )
    )
    with Session(engine) as db, db.begin():
        attempt = store.Attempt(
            assignment=asdict(assignment),
            status="succeeded",
            result={"final_response": "Finished", "started_at": "2026-11-29T12:00:00+00:00"},
        )
        db.add(attempt)
        db.flush()
        attempt_id = attempt.id
    directory = delegation.directory(tmp_path, attempt_id)
    directory.mkdir(parents=True)
    (directory / "context.json").write_text(json.dumps({"environment": {"tracked_diff": "before"}}))
    return engine, tmp_path, assignment, attempt_id, directory


def test_categories_and_rubric_snapshot_are_configurable(target, tmp_path, monkeypatch):
    _, _, assignment, _, _ = target
    assert assignment.category == "debugging"
    assert set(assignment.rubric["dimensions"]) == {"correctness", "is_concise"}
    config = tmp_path / "evaluation.yaml"
    config.write_text("""version: v3
categories: [research]
default_dimensions: [quality]
dimensions:
  quality: {description: Review the analysis, value_type: integer, min: 1, max: 5}
""")
    monkeypatch.setenv("CUBICLE_EVALUATION_CONFIG", str(config))
    custom = rubrics.prepare(replace(assignment, category="research", grading_dimensions=None))
    assert custom.rubric["version"] == "v3"
    assert assignment.rubric["version"] == "v1"
    rubrics.validate_value(custom.rubric["dimensions"]["quality"], 3)
    with pytest.raises(ValueError, match="bounds"):
        rubrics.validate_value(custom.rubric["dimensions"]["quality"], 6)
    with pytest.raises(ValueError, match="category"):
        rubrics.prepare(replace(assignment, category="made_up"))


def test_selected_dimensions_are_typed_and_ungraded_until_assessed(target):
    engine, _, _, aid, _ = target
    state = evaluation.grading_status(delegation.inspect_attempt(engine, aid))
    assert state["dimensions"]["correctness"] == {"status": "ungraded", "assessments": []}
    with pytest.raises(ValueError, match="type boolean"):
        evaluation.record(engine, aid, "correctness", "true", "Joe", "v1", "Reviewed", ["report"])
    with pytest.raises(ValueError, match="not selected"):
        evaluation.record(engine, aid, "completeness", True, "Joe", "v1", "Reviewed", ["report"])
    with pytest.raises(ValueError, match="version"):
        evaluation.record(
            engine, aid, "correctness", True, "Joe", "other-version", "Reviewed", ["report"]
        )
    evaluation.record(engine, aid, "correctness", False, "Joe", "v1", "Found a bug", ["report"])
    state = evaluation.grading_status(delegation.inspect_attempt(engine, aid))
    assert state["dimensions"]["correctness"]["assessments"][0]["value"] is False
    assert state["dimensions"]["is_concise"]["status"] == "ungraded"


def test_artifacts_are_redacted_frozen_and_confined_to_workspace(target, monkeypatch):
    engine, _, assignment, aid, directory = target
    workspace = Path(assignment.workspace)
    monkeypatch.setenv("TEST_API_KEY", "test-sensitive-12345")
    (workspace / "report.md").write_text("report test-sensitive-12345")
    (workspace / "binary.bin").write_bytes(b"binary\0data")
    outside = workspace.parent / "private.txt"
    outside.write_text("never copy this")
    (workspace / "outside.txt").symlink_to(outside)
    state = delegation.inspect_attempt(engine, aid)
    manifest = artifacts.capture(directory, assignment, state["result"])
    saved = directory / "artifacts" / "outputs" / "report.md"
    assert saved.read_text() == "report [REDACTED]"
    statuses = {item["requested_path"]: item["status"] for item in manifest["selected_outputs"]}
    assert statuses == {
        "report.md": "captured",
        "missing.txt": "missing_or_not_file",
        "binary.bin": "unsupported_binary",
        "outside.txt": "outside_workspace",
    }
    (workspace / "report.md").write_text("changed later")
    assert artifacts.capture(directory, assignment, state["result"]) == manifest
    assert saved.read_text() == "report [REDACTED]"


def test_reviewer_grades_frozen_evidence_and_import_is_idempotent(target, monkeypatch):
    engine, home, assignment, aid, directory = target
    artifacts.capture(directory, assignment, delegation.inspect_attempt(engine, aid)["result"])
    launched = {}

    def fake_delegate(engine, home, assignment):
        launched["assignment"] = rubrics.prepare(
            replace(assignment, config=resolve(assignment.config))
        )
        return {"attempt_id": "review"}

    monkeypatch.setattr(delegation, "delegate", fake_delegate)
    reviews.start(engine, home, aid, "claude")
    review_assignment = launched["assignment"]
    assert review_assignment.review_of == aid
    assert review_assignment.grading_dimensions == ()
    assert review_assignment.config.reasoning_effort == "low"
    assert (Path(review_assignment.workspace) / "evidence/artifacts/final_response.txt").exists()
    with Session(engine) as db, db.begin():
        review = store.Attempt(assignment=asdict(review_assignment), status="succeeded", result={})
        db.add(review)
        db.flush()
        review_id = review.id
    review_dir = delegation.directory(home, review_id)
    review_dir.mkdir(parents=True)
    (review_dir / "context.json").write_text('{"environment":{}}')
    output = Path(review_assignment.workspace) / "review.json"
    output.write_text(
        json.dumps(
            {
                "assessments": [
                    {
                        "name": "correctness",
                        "value": True,
                        "rationale": "Evidence supports the fix",
                        "evidence": ["evidence/artifacts/after.patch"],
                    }
                ]
            }
        )
    )
    artifacts.capture(review_dir, review_assignment, {})
    first = reviews.import_assessments(engine, home, aid, review_id)
    assert reviews.import_assessments(engine, home, aid, review_id) == first
    assessment = first["dimensions"]["correctness"]["assessments"][0]
    assert assessment["source_type"] == "LLM_JUDGE"
    assert assessment["review_attempt_id"] == review_id
    assert first["dimensions"]["is_concise"]["status"] == "ungraded"
    output.write_text("This later edit must not change the captured assessment")
    assert reviews.import_assessments(engine, home, aid, review_id) == first
