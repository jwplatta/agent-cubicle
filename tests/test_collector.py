import json
import uuid
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from cubicle import collector, store, legacy_schema


def test_supervisor_hook_collection_is_idempotent(monkeypatch, tmp_path):
    url = f"sqlite:///{tmp_path / 'state.db'}"
    monkeypatch.setenv("CUBICLE_HOME", str(tmp_path))
    monkeypatch.setenv("CUBICLE_DATABASE_URL", url)
    monkeypatch.setenv("SYNTHETIC_API_KEY", "synthetic-collector-secret-xyz")
    engine = create_engine(url)
    store.initialize_database(engine)
    supervisor_id, event_id = str(uuid.uuid4()), str(uuid.uuid4())
    directory = tmp_path / "supervisors" / supervisor_id / "hooks"
    directory.mkdir(parents=True)
    path = directory / (event_id + ".json")
    path.write_text(
        json.dumps(
            {
                "event_id": event_id,
                "event_type": "session_start",
                "payload": {"message": "synthetic-collector-secret-xyz"},
            }
        )
    )
    collector.collect(path)
    collector.collect(path)
    with Session(engine) as db:
        rows = list(db.scalars(select(store.HookEvent)))
        assert len(rows) == 1
        assert rows[0].owner_id == supervisor_id
        assert rows[0].payload["message"] == "[REDACTED]"


def test_worker_hook_collection_and_replay_are_idempotent(monkeypatch, tmp_path):
    url = f"sqlite:///{tmp_path / 'state.db'}"
    monkeypatch.setenv("CUBICLE_HOME", str(tmp_path))
    monkeypatch.setenv("CUBICLE_DATABASE_URL", url)
    engine = create_engine(url)
    store.initialize_database(engine)
    legacy_schema.LegacyBase.metadata.create_all(engine)
    with Session(engine) as db, db.begin():
        task = legacy_schema.Task(
            title="Test", objective="Test collection", project="test", kind="other"
        )
        db.add(task)
        db.flush()
        node = legacy_schema.Node(task_id=task.id, title="Node", objective="Check")
        db.add(node)
        db.flush()
        task_id, node_id = task.id, node.id
    with Session(engine) as db, db.begin():
        session = legacy_schema.WorkerSession(task_id=task_id, backend="codex")
        db.add(session)
        db.flush()
        run = legacy_schema.Run(node_id=node_id, worker_session_id=session.id, status="running")
        db.add(run)
        db.flush()
        run_id = run.id
    event_id = str(uuid.uuid4())
    directory = tmp_path / "runs" / run_id / "hooks"
    directory.mkdir(parents=True)
    path = directory / (event_id + ".json")
    path.write_text(json.dumps({"event_id": event_id, "event_type": "tool", "payload": {}}))
    collector.collect(path)
    assert collector.collect_pending(tmp_path) == 0
    with Session(engine) as db:
        rows = list(db.scalars(select(store.HookEvent)))
        assert len(rows) == 1
        assert rows[0].owner_id == run_id
