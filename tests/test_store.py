import pytest
from sqlalchemy import create_engine

from cubicle import store, legacy_schema


def test_initialization_refuses_unversioned_tables(tmp_path):
    from sqlalchemy import text

    engine = create_engine(f"sqlite:///{tmp_path / 'existing.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE tasks (id TEXT PRIMARY KEY)"))
    with pytest.raises(ValueError, match="without a schema version"):
        store.initialize_database(engine)


def test_version_one_upgrades_without_losing_tasks(tmp_path):
    from sqlalchemy import inspect, text

    engine = create_engine(f"sqlite:///{tmp_path / 'upgrade.db'}")
    with engine.begin() as connection:
        tables = [
            table
            for name, table in legacy_schema.LegacyBase.metadata.tables.items()
            if name
            not in {
                "supervisor_events",
                "graph_changes",
                "graph_versions",
                "agent_attempts",
                "agent_attempt_events",
                "orchestrator_sessions",
                "hook_events",
            }
        ]
        legacy_schema.LegacyBase.metadata.create_all(connection, tables=tables)
        connection.execute(text("ALTER TABLE tasks DROP COLUMN completion"))
        connection.execute(text("ALTER TABLE tasks DROP COLUMN workspace"))
        connection.execute(text("ALTER TABLE nodes DROP COLUMN current_run_id"))
        connection.execute(text("CREATE TABLE cubicle_schema_version (version INTEGER NOT NULL)"))
        connection.execute(text("INSERT INTO cubicle_schema_version VALUES (1)"))
        connection.execute(
            text(
                "INSERT INTO tasks (id,title,objective,project,kind,status,acceptance,created_at) VALUES ('old','Keep','Existing','repo','other','draft','[]',CURRENT_TIMESTAMP)"
            )
        )
    store.initialize_database(engine)
    store.initialize_database(engine)
    assert "supervisor_events" in inspect(engine).get_table_names()
    with engine.connect() as connection:
        assert connection.execute(text("SELECT id FROM tasks")).scalar_one() == "old"


def test_fresh_database_has_one_hook_table_and_no_graph_tables(tmp_path):
    from sqlalchemy import inspect

    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    store.initialize_database(engine)
    assert set(inspect(engine).get_table_names()) == {
        "cubicle_schema_version",
        "hook_events",
        "agent_attempts",
        "orchestrator_sessions",
    }


def test_version_nine_migrates_worker_and_orchestrator_hooks_without_loss(tmp_path):
    from sqlalchemy import text, select
    from sqlalchemy.orm import Session
    import uuid

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    store.Attempt.__table__.create(engine)
    store.OrchestratorSession.__table__.create(engine)
    legacy_schema.SupervisorEvent.__table__.create(engine)
    legacy_schema.AttemptEvent.__table__.create(engine)
    parent, child, event = (str(uuid.uuid4()) for _ in range(3))
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE cubicle_schema_version (version INTEGER NOT NULL)"))
        connection.execute(text("INSERT INTO cubicle_schema_version VALUES (9)"))
    with Session(engine) as db, db.begin():
        db.add(store.Attempt(id=child, assignment={}))
        db.flush()
        db.add(
            legacy_schema.SupervisorEvent(
                id=event,
                supervisor_id=parent,
                event_type="pre_tool_use",
                payload={"session_id": "native-parent"},
            )
        )
        db.add(
            legacy_schema.AttemptEvent(
                id=f"{child}:hook:{event}",
                attempt_id=child,
                event_type="post_tool_use",
                payload={"session_id": "native-child"},
                observed_at="2026-11-29T10:00:00+00:00",
            )
        )
    store.initialize_database(engine)
    store.initialize_database(engine)
    with Session(engine) as db:
        rows = list(db.scalars(select(store.HookEvent)))
        assert len(rows) == 2
        assert {(row.owner_role, row.owner_id) for row in rows} == {
            ("worker", child),
            ("orchestrator", parent),
        }
        assert db.get(legacy_schema.SupervisorEvent, event).payload["session_id"] == "native-parent"
    with engine.connect() as connection:
        assert (
            connection.execute(text("SELECT version FROM cubicle_schema_version")).scalar_one()
            == 10
        )
