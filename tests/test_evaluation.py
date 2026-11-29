from dataclasses import asdict
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cubicle import delegation, evaluation, store
from cubicle.agents import AgentConfig, Assignment


def test_failed_check_does_not_change_worker_success(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'evaluation.db'}")
    store.initialize_database(engine)
    assignment = Assignment(
        "Task", str(tmp_path), (), ("out",), ("check",), "session", AgentConfig("claude")
    )
    with Session(engine) as db, db.begin():
        attempt = store.Attempt(assignment=asdict(assignment), status="succeeded", result={})
        db.add(attempt)
        db.flush()
        attempt_id = attempt.id
    delegation.directory(tmp_path, attempt_id).mkdir(parents=True)
    assessment = evaluation.check(
        engine,
        tmp_path,
        attempt_id,
        "task_check",
        [sys.executable, "-c", "raise SystemExit(2)"],
        "v1",
    )
    assert assessment["value"] is False
    state = delegation.inspect_attempt(engine, attempt_id)
    assert state["status"] == "succeeded"
    assert state["result"]["evaluations"][0]["source_type"] == "CODE"
    assert state["result"]["export_status"] == "pending"
    with pytest.raises(ValueError, match="evidence"):
        evaluation.record(engine, attempt_id, "usefulness", True, "human", "v1", "Reviewed", [])
