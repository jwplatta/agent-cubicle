"""Operational records and non-destructive historical schema migrations."""

import os
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, String, create_engine, inspect, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


def now():
    return datetime.now(timezone.utc)


def new_id():
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class Attempt(Base):
    """A bounded delegation, independent of task graphs and acceptance state."""

    __tablename__ = "agent_attempts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    assignment: Mapped[dict] = mapped_column(JSON_TYPE)
    status: Mapped[str] = mapped_column(String(30), default="starting")
    result: Mapped[dict] = mapped_column(JSON_TYPE, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class OrchestratorSession(Base):
    __tablename__ = "orchestrator_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    backend: Mapped[str] = mapped_column(String(30))
    config: Mapped[dict] = mapped_column(JSON_TYPE)
    status: Mapped[str] = mapped_column(String(30), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class HookEvent(Base):
    """One capture schema for native hooks from every CLI session."""

    __tablename__ = "hook_events"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_role: Mapped[str] = mapped_column(String(30), index=True)
    backend: Mapped[str | None] = mapped_column(String(30), nullable=True)
    native_session_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    event_type: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSON_TYPE)
    observed_at: Mapped[str | None] = mapped_column(String(50), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


def engine_from_env():
    url = os.environ.get("CUBICLE_DATABASE_URL")
    if not url:
        raise ValueError("Set CUBICLE_DATABASE_URL to the Cubicle PostgreSQL connection URL")
    return create_engine(url, pool_pre_ping=True)


def initialize_database(engine):
    """Apply initial schema once; refuse unknown or unversioned existing tables."""
    from cubicle import legacy_schema

    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(532604923)"))
        tables = set(inspect(connection).get_table_names())
        if "cubicle_schema_version" in tables:
            version = connection.execute(
                text("SELECT version FROM cubicle_schema_version")
            ).scalar_one()
            if version == 1:
                legacy_schema.SupervisorEvent.__table__.create(connection, checkfirst=False)
                version = 2
                connection.execute(text("UPDATE cubicle_schema_version SET version = 2"))
            if version == 2:
                connection.execute(text("ALTER TABLE tasks ADD COLUMN completion JSONB"))
                version = 3
                connection.execute(text("UPDATE cubicle_schema_version SET version = 3"))
            if version == 3:
                legacy_schema.GraphChange.__table__.create(connection, checkfirst=False)
                version = 4
                connection.execute(text("UPDATE cubicle_schema_version SET version = 4"))
            if version == 4:
                connection.execute(text("ALTER TABLE nodes ADD COLUMN current_run_id VARCHAR(36)"))
                connection.execute(
                    text(
                        "UPDATE nodes SET current_run_id = (SELECT id FROM runs WHERE runs.node_id = nodes.id ORDER BY created_at DESC, id DESC LIMIT 1)"
                    )
                )
                version = 5
                connection.execute(text("UPDATE cubicle_schema_version SET version = 5"))
            if version == 5:
                legacy_schema.GraphVersion.__table__.create(connection, checkfirst=False)
                version = 6
                connection.execute(text("UPDATE cubicle_schema_version SET version = 6"))
            if version == 6:
                connection.execute(text("ALTER TABLE tasks ADD COLUMN workspace JSONB"))
                version = 7
                connection.execute(text("UPDATE cubicle_schema_version SET version = 7"))
            if version == 7:
                Attempt.__table__.create(connection, checkfirst=False)
                version = 8
                connection.execute(text("UPDATE cubicle_schema_version SET version = 8"))
            if version == 8:
                legacy_schema.AttemptEvent.__table__.create(connection, checkfirst=False)
                OrchestratorSession.__table__.create(connection, checkfirst=False)
                version = 9
                connection.execute(text("UPDATE cubicle_schema_version SET version = 9"))
            if version == 9:
                HookEvent.__table__.create(connection, checkfirst=False)
                _migrate_hook_events(connection, tables)
                version = 10
                connection.execute(text("UPDATE cubicle_schema_version SET version = 10"))
            if version != 10:
                raise ValueError(f"Unsupported database schema version: {version}")
            return
        if tables.intersection(
            set(Base.metadata.tables) | set(legacy_schema.LegacyBase.metadata.tables)
        ):
            raise ValueError(
                "Cubicle tables exist without a schema version; refusing to modify them"
            )
        Base.metadata.create_all(connection)
        connection.execute(text("CREATE TABLE cubicle_schema_version (version INTEGER NOT NULL)"))
        connection.execute(text("INSERT INTO cubicle_schema_version (version) VALUES (10)"))


def _migrate_hook_events(connection, original_tables):
    """Copy historical hooks once; keep old tables as immutable history."""
    from cubicle import legacy_schema

    sources = [
        (
            "supervisor_events",
            legacy_schema.SupervisorEvent.__table__,
            "orchestrator",
            "supervisor_id",
        ),
        ("agent_attempt_events", legacy_schema.AttemptEvent.__table__, "worker", "attempt_id"),
        ("events", legacy_schema.Event.__table__, "worker", "run_id"),
    ]
    for name, table, role, owner_field in sources:
        if name not in original_tables:
            continue
        query = table.select()
        if name == "events":
            query = query.where(table.c.source == "hook")
        for row in connection.execute(query).mappings():
            owner = row[owner_field]
            event_id = row["id"] if ":hook:" in row["id"] else f"{owner}:hook:{row['id']}"
            observed = row.get("observed_at")
            created = row.get("created_at")
            payload = row["payload"]
            native = payload.get("session_id") or payload.get("conversationId")
            connection.execute(
                HookEvent.__table__.insert().values(
                    id=event_id,
                    owner_id=owner,
                    owner_role=role,
                    native_session_id=native,
                    event_type=row["event_type"],
                    payload=payload,
                    observed_at=observed or (created.isoformat() if created else None),
                )
            )
