"""Idempotently ingest managed hook events, including historical spool replay."""

import json
import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from cubicle import redaction, store


def collect(path, *, engine=None, home=None):
    path = Path(path)
    home = Path(home or os.environ.get("CUBICLE_HOME", Path.home() / ".cubicle")).resolve()
    path = path.resolve()
    if path.parent.name != "hooks" or path.suffix != ".json":
        raise ValueError("Invalid hook event path")
    owner = path.parent.parent
    if owner.parent not in tuple(
        home / name for name in ("supervisors", "orchestrators", "runs", "attempts", "sessions")
    ):
        raise ValueError("Invalid event owner")
    identity = owner.name
    record = json.loads(path.read_text())
    role = (
        "cli"
        if owner.parent.name == "sessions"
        else "worker"
        if owner.parent.name in {"runs", "attempts"}
        else "orchestrator"
    )
    if record.get("owner_role", role) != role or record.get("owner_id", identity) != identity:
        raise ValueError("Hook owner metadata does not match spool path")
    for key, value in dotenv_values(home / ".env").items():
        if value is not None:
            os.environ.setdefault(key, value)
    record["payload"] = redaction.redact(record["payload"])
    engine = engine if engine is not None else store.engine_from_env()
    insert = {"postgresql": pg_insert, "sqlite": sqlite_insert}.get(engine.dialect.name)
    if insert is None:
        raise ValueError("Unsupported database dialect")
    store.initialize_database(engine)
    statement = insert(store.HookEvent).values(
        id=f"{identity}:hook:{record['event_id']}",
        owner_id=identity,
        owner_role=role,
        backend=record.get("backend"),
        native_session_id=record.get("native_session_id")
        or record["payload"].get("session_id")
        or record["payload"].get("conversationId"),
        event_type=record["event_type"],
        payload=record["payload"],
        observed_at=record.get("observed_at"),
    )
    statement = statement.on_conflict_do_nothing(index_elements=["id"])
    with engine.begin() as connection:
        connection.execute(statement)
        if (
            owner.parent.name == "orchestrators"
            and record["event_type"] == "session_end"
            and not (owner / "owner.json").exists()
        ):
            from sqlalchemy import update

            connection.execute(
                update(store.OrchestratorSession)
                .where(
                    store.OrchestratorSession.id == identity,
                    store.OrchestratorSession.status == "active",
                )
                .values(status="ended")
            )


def collect_pending(home):
    """Retry hook spool files after a previous collector failure."""
    failures = 0
    paths = (
        path
        for root in ("supervisors", "orchestrators", "runs", "attempts", "sessions")
        for path in (Path(home) / root).glob("*/hooks/*.json")
    )
    for path in paths:
        try:
            collect(path)
        except Exception as exc:
            failures += 1
            print(f"Hook event replay failed: {type(exc).__name__}", file=sys.stderr)
    return failures


def main():
    try:
        collect(sys.argv[1])
    except Exception as exc:
        home = Path(os.environ.get("CUBICLE_HOME", Path.home() / ".cubicle"))
        try:
            (home / "logs").mkdir(mode=0o700, parents=True, exist_ok=True)
            with (home / "logs" / "collector.log").open("a") as stream:
                stream.write(f"Hook event ingestion failed: {type(exc).__name__}\n")
        except OSError:
            pass
        raise


if __name__ == "__main__":
    main()
