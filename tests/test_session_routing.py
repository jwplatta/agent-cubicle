import importlib
import json
from pathlib import Path
import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from cubicle import collector, store
from cubicle.session_context import hook_owner, orchestrator_environment, worker_environment


def test_worker_has_own_identity_and_keeps_parent_only_as_link():
    parent, previous, child = (str(uuid.uuid4()) for _ in range(3))
    env = worker_environment(
        {
            "CUBICLE_AGENT_ROLE": "orchestrator",
            "CUBICLE_ORCHESTRATOR_ID": parent,
            "CUBICLE_SUPERVISOR_ID": parent,
            "CUBICLE_RUN_ID": previous,
            "CLAUDECODE": "1",
            "CODEX_THREAD_ID": "old-provider-session",
            "ANTHROPIC_API_KEY": "keep-auth",
        },
        child,
        parent,
    )
    assert hook_owner(env) == ("attempts", child, "worker")
    assert env["CUBICLE_PARENT_ORCHESTRATOR_ID"] == parent
    assert "CUBICLE_ORCHESTRATOR_ID" not in env and "CUBICLE_SUPERVISOR_ID" not in env
    assert "CLAUDECODE" not in env and "CODEX_THREAD_ID" not in env
    assert env["ANTHROPIC_API_KEY"] == "keep-auth"
    orchestration = orchestrator_environment(env, parent)
    assert hook_owner(orchestration) == ("orchestrators", parent, "orchestrator")
    assert "CUBICLE_ATTEMPT_ID" not in orchestration


def test_invalid_worker_context_cannot_fall_back_to_orchestrator():
    identity = str(uuid.uuid4())
    with pytest.raises(ValueError, match="missing"):
        hook_owner({"CUBICLE_AGENT_ROLE": "worker", "CUBICLE_SUPERVISOR_ID": identity})
    with pytest.raises(ValueError, match="Conflicting"):
        hook_owner({"CUBICLE_AGENT_ROLE": "orchestrator", "CUBICLE_ATTEMPT_ID": identity})


def test_worker_and_orchestrator_hooks_are_spooled_and_collected_separately(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(store.__file__).parent))
    hooks = importlib.import_module("cubicle.hook_events")
    url = f"sqlite:///{tmp_path / 'routing.db'}"
    monkeypatch.setenv("CUBICLE_HOME", str(tmp_path))
    monkeypatch.setenv("CUBICLE_DATABASE_URL", url)
    monkeypatch.delenv("CUBICLE_PYTHON", raising=False)
    engine = create_engine(url)
    store.initialize_database(engine)
    parent = str(uuid.uuid4())
    with Session(engine) as db, db.begin():
        attempt = store.Attempt(assignment={}, result={})
        db.add(attempt)
        db.add(store.OrchestratorSession(id=parent, backend="claude", config={}))
        db.flush()
        child = attempt.id
    (tmp_path / "attempts" / child).mkdir(parents=True)
    monkeypatch.setenv("CUBICLE_AGENT_ROLE", "worker")
    monkeypatch.setenv("CUBICLE_ATTEMPT_ID", child)
    # Regression: even a legacy inherited parent ID cannot steal the worker hook.
    monkeypatch.setenv("CUBICLE_SUPERVISOR_ID", parent)
    hooks.capture("post_tool_use", {"session_id": "native-worker", "tool": "Read"})
    monkeypatch.delenv("CUBICLE_ATTEMPT_ID")
    monkeypatch.setenv("CUBICLE_AGENT_ROLE", "orchestrator")
    monkeypatch.setenv("CUBICLE_ORCHESTRATOR_ID", parent)
    hooks.capture("session_end", {"session_id": "native-orchestrator"})
    assert collector.collect_pending(tmp_path) == 0
    assert collector.collect_pending(tmp_path) == 0
    with Session(engine) as db:
        workers = list(
            db.scalars(select(store.HookEvent).where(store.HookEvent.owner_role == "worker"))
        )
        parents = list(
            db.scalars(select(store.HookEvent).where(store.HookEvent.owner_role == "orchestrator"))
        )
        assert len(workers) == len(parents) == 1
        assert workers[0].owner_id == child
        assert workers[0].payload["session_id"] == "native-worker"
        assert parents[0].owner_id == parent
        assert parents[0].payload["session_id"] == "native-orchestrator"
        assert db.get(store.OrchestratorSession, parent).status == "ended"
    path = next((tmp_path / "attempts" / child / "hooks").glob("*.json"))
    record = json.loads(path.read_text())
    record["owner_id"] = parent
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="owner metadata"):
        collector.collect(path)
