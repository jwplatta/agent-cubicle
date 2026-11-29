"""Schema compatibility for historical graph records, not an execution workflow.

No graph API or worker dispatcher remains. These definitions support upgrading
existing installations and replaying their old hook spools without dropping data.
"""

from datetime import datetime

from sqlalchemy import ForeignKey, String, Text, DateTime, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from cubicle.store import JSON_TYPE, Attempt, new_id, now


class LegacyBase(DeclarativeBase):
    pass


class Task(LegacyBase):
    __tablename__ = "tasks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    backlog_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    title: Mapped[str] = mapped_column(String(300))
    objective: Mapped[str] = mapped_column(Text)
    project: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(30), default="draft")
    acceptance: Mapped[list] = mapped_column(JSON_TYPE, default=list)
    completion: Mapped[dict | None] = mapped_column(JSON_TYPE, nullable=True)
    workspace: Mapped[dict | None] = mapped_column(JSON_TYPE, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Node(LegacyBase):
    __tablename__ = "nodes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    objective: Mapped[str] = mapped_column(Text)
    inputs: Mapped[list] = mapped_column(JSON_TYPE, default=list)
    scope: Mapped[list] = mapped_column(JSON_TYPE, default=list)
    outputs: Mapped[list] = mapped_column(JSON_TYPE, default=list)
    checks: Mapped[list] = mapped_column(JSON_TYPE, default=list)
    status: Mapped[str] = mapped_column(String(30), default="pending")
    current_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class Edge(LegacyBase):
    __tablename__ = "node_edges"
    __table_args__ = (UniqueConstraint("from_id", "to_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    from_id: Mapped[str] = mapped_column(ForeignKey("nodes.id"))
    to_id: Mapped[str] = mapped_column(ForeignKey("nodes.id"))


class GraphVersion(LegacyBase):
    __tablename__ = "graph_versions"
    __table_args__ = (UniqueConstraint("task_id", "version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    version: Mapped[int] = mapped_column()
    reason: Mapped[str] = mapped_column(Text)
    snapshot: Mapped[dict] = mapped_column(JSON_TYPE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class GraphChange(LegacyBase):
    __tablename__ = "graph_changes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    node_id: Mapped[str] = mapped_column(ForeignKey("nodes.id"))
    reason: Mapped[str] = mapped_column(Text)
    affected: Mapped[list] = mapped_column(JSON_TYPE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class WorkerSession(LegacyBase):
    __tablename__ = "worker_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    backend: Mapped[str] = mapped_column(String(30))
    provider_session_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="ready")


class Run(LegacyBase):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    node_id: Mapped[str] = mapped_column(ForeignKey("nodes.id"), index=True)
    worker_session_id: Mapped[str] = mapped_column(ForeignKey("worker_sessions.id"))
    status: Mapped[str] = mapped_column(String(30), default="starting")
    pid: Mapped[int | None] = mapped_column(nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON_TYPE, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Event(LegacyBase):
    __tablename__ = "events"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    source: Mapped[str] = mapped_column(String(30))
    event_type: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSON_TYPE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupervisorEvent(LegacyBase):
    __tablename__ = "supervisor_events"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    supervisor_id: Mapped[str] = mapped_column(String(36), index=True)
    event_type: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSON_TYPE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AttemptEvent(LegacyBase):
    __tablename__ = "agent_attempt_events"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    attempt_id: Mapped[str] = mapped_column(ForeignKey(Attempt.id), index=True)
    event_type: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSON_TYPE)
    observed_at: Mapped[str | None] = mapped_column(String(50), nullable=True)
