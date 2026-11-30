"""Durable, graph-independent worker delegation."""

import codecs
import json
import os
import signal
import shlex
import subprocess
import sys
import uuid
from dataclasses import asdict, replace
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from cubicle import agent_events, execution_metrics, redaction, store, usage, execution
from cubicle.agents import AgentConfig, Assignment, adapter_for
from cubicle.session_context import worker_environment


def assignment_from_dict(value):
    return Assignment(**{**value, "config": AgentConfig(**value["config"])})


def directory(home, attempt_id):
    # IDs are generated UUIDs; reject paths supplied by callers.
    import uuid

    return Path(home) / "attempts" / str(uuid.UUID(attempt_id))


def inspect_attempt(engine, attempt_id):
    with Session(engine) as db:
        attempt = db.get(store.Attempt, attempt_id)
        if attempt is None:
            raise ValueError("Attempt not found")
        return {
            "id": attempt.id,
            "status": attempt.status,
            "assignment": attempt.assignment,
            "result": attempt.result,
        }


def events(home, attempt_id, offset=0, limit=50):
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("Invalid event cursor or limit")
    path = directory(home, attempt_id) / "normalized.jsonl"
    if not path.exists():
        return {"events": [], "next_offset": offset}
    rows = []
    with path.open("rb") as stream:
        stream.seek(offset)
        while len(rows) < limit:
            start = stream.tell()
            line = stream.readline()
            if not line or not line.endswith(b"\n"):
                stream.seek(start)
                break
            rows.append(json.loads(line))
        return {"events": rows, "next_offset": stream.tell()}


def transcript(home, attempt_id, stream="stdout", offset=0, max_bytes=4096):
    """Read a bounded page of the captured redacted native stream."""
    if stream not in {"stdout", "stderr"} or offset < 0 or not 4 <= max_bytes <= 8192:
        raise ValueError("Invalid transcript stream, offset, or page size")
    path = directory(home, attempt_id) / ("stdout.jsonl" if stream == "stdout" else "stderr.log")
    if not path.exists():
        return {
            "stream": stream,
            "text": "",
            "next_offset": offset,
            "eof": True,
            "available": False,
        }
    with path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        if offset > size:
            raise ValueError("Transcript offset exceeds available bytes")
        source.seek(offset)
        data = source.read(max_bytes)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    text = decoder.decode(data, final=offset + len(data) >= size)
    pending = len(decoder.getstate()[0])
    next_offset = offset + len(data) - pending
    return {
        "stream": stream,
        "text": text,
        "next_offset": next_offset,
        "eof": next_offset >= size,
        "available": True,
    }


def snapshot(workspace, backend):
    workspace = Path(workspace).expanduser().resolve()

    def git(*args):
        try:
            result = subprocess.run(
                ["git", *args], cwd=workspace, capture_output=True, text=True, timeout=10
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return redaction.redact_text(result.stdout) if result.returncode == 0 else None

    try:
        version = subprocess.run(
            [backend, "--version"], capture_output=True, text=True, timeout=10
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        version = None
    instructions = {}
    for parent in [*reversed(workspace.parents), workspace]:
        for name in ("AGENTS.md", "CLAUDE.md", "AGY.md"):
            path = parent / name
            if path.is_file():
                instructions[str(path)] = redaction.redact_text(path.read_text())
    return {
        "repository_root": git("rev-parse", "--show-toplevel"),
        "branch": git("symbolic-ref", "--quiet", "--short", "HEAD"),
        "revision": git("rev-parse", "HEAD"),
        "working_tree": git("status", "--porcelain"),
        "tracked_diff": git("diff", "HEAD"),
        "instructions": instructions,
        "cli_version": version,
        "untracked_contents_captured": False,
    }


def delegate(engine, home, assignment):
    """Persist a bounded assignment before launching a fresh manager process."""
    from cubicle.worker_models import resolve
    from cubicle.rubrics import prepare

    active_orchestrator = os.environ.get("CUBICLE_ORCHESTRATOR_ID")
    if os.environ.get("CUBICLE_AGENT_ROLE") == "orchestrator" and active_orchestrator:
        assignment = replace(assignment, orchestrator_session=active_orchestrator)
    assignment = prepare(replace(assignment, config=resolve(assignment.config)))
    if (
        assignment.config.backend == "claude"
        and not assignment.config.session_id
        and not assignment.config.initial_session_id
    ):
        assignment = replace(
            assignment, config=replace(assignment.config, initial_session_id=str(uuid.uuid4()))
        )
    adapter = adapter_for(assignment.config.backend)
    adapter.command("validate", assignment.config)
    if assignment.config.backend == "codex":
        usage.check_codex(home)
    elif assignment.config.backend == "agy":
        usage.check_agy(home)
    safe = redaction.redact(
        {**asdict(assignment), "workspace": str(Path(assignment.workspace).expanduser().resolve())}
    )
    with Session(engine) as db, db.begin():
        if assignment.previous_attempt and not db.get(store.Attempt, assignment.previous_attempt):
            raise ValueError("Previous attempt not found")
        attempt = store.Attempt(assignment=safe)
        db.add(attempt)
        db.flush()
        attempt_id = attempt.id
    try:
        run_dir = directory(home, attempt_id)
        run_dir.mkdir(parents=True, mode=0o700)
        # The executed assignment is the exact redacted snapshot recorded for review.
        with (run_dir / "manager.log").open("w") as log:
            subprocess.Popen(
                [sys.executable, "-m", "cubicle.delegation", attempt_id],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                env={
                    **worker_environment(os.environ, attempt_id, assignment.orchestrator_session),
                    "CUBICLE_HOME": str(home),
                    "CUBICLE_DATABASE_URL": engine.url.render_as_string(hide_password=False),
                },
            )
    except Exception as exc:
        with Session(engine) as db, db.begin():
            attempt = db.get(store.Attempt, attempt_id)
            attempt.status = "failed"
            attempt.result = {"error": redaction.redact_text(str(exc))}
        raise
    return {"attempt_id": attempt_id, "status": "starting"}


def render(assignment):
    return (
        "Complete this bounded assignment. Your final response must be a concise JSON object "
        "with keys completed, checks, issues, and paths. Each value must be an array of "
        "short strings. Include relevant file paths and errors, not research transcripts, "
        "tool output, or file contents. Report uncertainty and incomplete work honestly.\n"
        + json.dumps(
            {key: value for key, value in asdict(assignment).items() if key != "config"},
            ensure_ascii=False,
            indent=2,
        )
    )


def orchestrator_result(home, attempt):
    """Provide bounded task evidence without returning the worker transcript or assignment."""
    result = attempt.get("result") or {}
    response = result.get("final_response")
    parsed = None
    if isinstance(response, str):
        candidate = response.strip()
        if candidate.startswith("```json\n") and candidate.endswith("```"):
            candidate = candidate[8:-3].strip()
        try:
            parsed = json.loads(candidate)
        except (ValueError, TypeError):
            pass
    fields = ("completed", "checks", "issues", "paths")
    structured = isinstance(parsed, dict) and all(
        isinstance(parsed.get(key), list) and all(isinstance(item, str) for item in parsed[key])
        for key in fields
    )
    summary = (
        {key: [item[:400] for item in parsed[key][:8]] for key in fields} if structured else None
    )
    run_dir = directory(home, attempt["id"])
    output = {
        "attempt_id": attempt["id"],
        "status": attempt["status"],
        "summary": summary,
        "summary_format": "structured" if structured else "unavailable",
        "evidence_directory": str(run_dir),
    }
    if not structured and isinstance(response, str):
        output["response_excerpt"] = response[:1200]
        output["response_truncated"] = len(response) > 1200
    for key in ("exit_code", "timed_out", "export_status"):
        if key in result and isinstance(result[key], (str, int, bool)):
            output[key] = result[key]
    for key in ("error", "recovery_detail", "artifact_error"):
        if isinstance(result.get(key), str):
            output[key] = result[key][:400]
    return output


def summarize(backend, records, exit_code):
    """Extract only provider-reported results; missing evidence remains unknown."""
    complete = False
    final = None
    session_id = None
    reported_usage = None
    observed_model = None
    for record in records:
        session_id = session_id or record.get("thread_id") or record.get("session_id")
        observed_model = record.get("model") or observed_model
        message = record.get("message")
        if isinstance(message, dict):
            observed_model = message.get("model") or observed_model
        if backend == "codex":
            if record.get("type") == "item.completed":
                item = record.get("item", {})
                if item.get("type") == "agent_message":
                    final = item.get("text")
            if record.get("type") == "turn.completed":
                complete = True
                reported_usage = record.get("usage")
        elif backend == "claude" and record.get("type") == "result":
            complete = not record.get("is_error", False)
            final = record.get("result")
            reported_usage = record.get("usage")
        elif backend == "agy" and record.get("event") == "result":
            result = record.get("result", {})
            complete = result.get("status") == "SUCCESS"
            session_id = session_id or result.get("conversation_id")
            final = result.get("response") or result.get("text")
            reported_usage = result.get("usage")
        elif backend not in {"codex", "claude", "agy"} and record.get("type") == "result":
            complete = record.get("status") == "succeeded"
            final = record.get("final_response")
            reported_usage = record.get("usage")
    return {
        "status": "succeeded" if complete and exit_code == 0 else "failed",
        "final_response": final,
        "session_id": session_id,
        "usage": reported_usage,
        "observed_model": observed_model,
        "exit_code": exit_code,
        "evaluation": None,
    }


def reconcile(engine, home, attempt_id):
    run_dir = directory(home, attempt_id)
    terminal = run_dir / "terminal.json"
    if not terminal.exists():
        return inspect_attempt(engine, attempt_id)
    records = []
    for line in (run_dir / "stdout.jsonl").read_text().splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    from cubicle import collector

    for path in sorted((run_dir / "hooks").glob("*.json")):
        collector.collect(path, engine=engine, home=home)
    with Session(engine) as db, db.begin():
        attempt = db.get(store.Attempt, attempt_id)
        if attempt is None:
            raise ValueError("Attempt not found")
        marker = json.loads(terminal.read_text())
        result = summarize(attempt.assignment["config"]["backend"], records, marker["exit_code"])
        attempt.status = result["status"]
        attempt.result = {
            **attempt.result,
            **marker,
            **result,
            "native_stream": str(run_dir / "stdout.jsonl"),
        }
        attempt.result = {
            **attempt.result,
            "automatic_metrics": execution_metrics.measurements(
                {"status": attempt.status, "result": attempt.result}, marker
            ),
        }
    return inspect_attempt(engine, attempt_id)


def execute(engine, home, attempt_id):
    run_dir = directory(home, attempt_id)
    with Session(engine) as db, db.begin():
        claimed = db.execute(
            update(store.Attempt)
            .where(store.Attempt.id == attempt_id, store.Attempt.status == "starting")
            .values(status="running")
        )
        if claimed.rowcount != 1:
            raise ValueError("Attempt is not awaiting execution")
        attempt = db.get(store.Attempt, attempt_id)
        assignment = assignment_from_dict(attempt.assignment)
        prompt = render(assignment)
        attempt.result = {
            "prompt": prompt,
            "started_at": store.now().isoformat(),
            "pid": os.getpid(),
            "process_start": execution.process_start(os.getpid()),
            "export_status": "pending",
        }
    try:
        manifest = snapshot(assignment.workspace, assignment.config.backend)
        with Session(engine) as db:
            supervisor_events = list(
                db.scalars(
                    select(store.HookEvent).where(
                        store.HookEvent.owner_role == "orchestrator",
                        store.HookEvent.owner_id == assignment.orchestrator_session,
                    )
                )
            )
            manifest["orchestrator_events_at_dispatch"] = [
                {"type": event.event_type, "payload": event.payload} for event in supervisor_events
            ]
        (run_dir / "context.json").write_text(
            json.dumps(
                redaction.redact(
                    {"assignment": asdict(assignment), "prompt": prompt, "environment": manifest}
                ),
                indent=2,
            )
        )
        before_files = execution_metrics.file_snapshot(
            assignment.workspace, excluded_paths=(run_dir,)
        )
        args = adapter_for(assignment.config.backend).command(prompt, assignment.config)
        environment = {
            **worker_environment(os.environ, attempt_id, assignment.orchestrator_session),
            "CUBICLE_HOME": str(home),
            "CUBICLE_PYTHON": sys.executable,
        }
        (run_dir / "launch.json").write_text(
            json.dumps(
                redaction.redact(
                    {
                        "argv": args,
                        "command": shlex.join(args),
                        "cwd": assignment.workspace,
                        "owner_role": "worker",
                        "attempt_id": attempt_id,
                        "parent_orchestrator_session": assignment.orchestrator_session,
                        "routing_environment": {
                            key: value
                            for key, value in environment.items()
                            if key
                            in {
                                "CUBICLE_AGENT_ROLE",
                                "CUBICLE_ATTEMPT_ID",
                                "CUBICLE_PARENT_ORCHESTRATOR_ID",
                            }
                        },
                    }
                ),
                indent=2,
            )
        )
        with (run_dir / "normalized.jsonl").open("w") as normalized:

            def observe(line):
                try:
                    record = json.loads(line)
                except ValueError:
                    record = {"type": "unparsed", "text": line}
                if isinstance(record, dict):
                    for event in agent_events.normalize_many(
                        assignment.config.backend, record, store.now().isoformat()
                    ):
                        normalized.write(json.dumps(event) + "\n")
                    normalized.flush()

            timed_out = False
            try:
                code = execution.run_redacted(
                    args,
                    str(Path(assignment.workspace).expanduser().resolve()),
                    run_dir,
                    environment,
                    max_seconds=assignment.config.max_seconds,
                    record_observer=observe,
                )
            except subprocess.TimeoutExpired:
                code = 124
                timed_out = True
        file_metrics = execution_metrics.file_changes(
            before_files,
            execution_metrics.file_snapshot(assignment.workspace, excluded_paths=(run_dir,)),
        )
        temp = run_dir / "terminal.tmp"
        temp.write_text(
            json.dumps(
                {
                    "exit_code": code,
                    "timed_out": timed_out,
                    "exit_code_source": "harness_timeout" if timed_out else "process",
                    "file_metrics": file_metrics,
                    "finished_at": store.now().isoformat(),
                }
            )
        )
        temp.replace(run_dir / "terminal.json")
        reconcile(engine, home, attempt_id)
    except Exception as exc:
        with Session(engine) as db, db.begin():
            attempt = db.get(store.Attempt, attempt_id)
            attempt.status = "unknown" if (run_dir / "stdout.jsonl").exists() else "failed"
            attempt.result = {**attempt.result, "error": redaction.redact_text(str(exc))}
        raise
    # Artifact failures are separate from worker execution, just like export failures.
    from cubicle import artifacts

    try:
        completed = inspect_attempt(engine, attempt_id)
        manifest = artifacts.capture(run_dir, assignment, completed["result"])
        artifact_result = {"artifact_status": "captured", "artifact_manifest": manifest}
    except Exception as exc:
        artifact_result = {
            "artifact_status": "failed",
            "artifact_error": redaction.redact_text(str(exc)),
        }
    with Session(engine) as db, db.begin():
        attempt = db.get(store.Attempt, attempt_id, with_for_update=True)
        attempt.result = {**attempt.result, **artifact_result}
    # Export errors must never turn a completed assignment into an execution failure.
    from cubicle import telemetry

    telemetry.export_attempt(engine, home, attempt_id)
    return inspect_attempt(engine, attempt_id)


def cancel(engine, attempt_id):
    with Session(engine) as db, db.begin():
        attempt = db.get(store.Attempt, attempt_id)
        if attempt is None or attempt.status != "running":
            raise ValueError("Attempt is not running")
        pid = attempt.result["pid"]
        identity = attempt.result.get("process_start")
        args = subprocess.run(["ps", "-p", str(pid), "-o", "args="], capture_output=True, text=True)
        if (
            not identity
            or execution.process_start(pid) != identity
            or os.getpgid(pid) != pid
            or f"cubicle.delegation {attempt_id}" not in args.stdout
        ):
            raise ValueError("Cannot verify manager process; no signal sent")
        attempt.status = "cancel_requested"
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    return {"attempt_id": attempt_id, "status": "cancel_requested"}


def recover(engine, home, attempt_id):
    """Reconcile terminal evidence or mark an unverifiable manager as unknown."""
    if (directory(home, attempt_id) / "terminal.json").exists():
        return reconcile(engine, home, attempt_id)
    with Session(engine) as db, db.begin():
        attempt = db.get(store.Attempt, attempt_id, with_for_update=True)
        if attempt is None:
            raise ValueError("Attempt not found")
        if attempt.status in {"starting", "running", "cancel_requested"}:
            pid = attempt.result.get("pid")
            identity = attempt.result.get("process_start")
            if not pid or not identity or execution.process_start(pid) != identity:
                attempt.status = "unknown"
                attempt.result = {
                    **attempt.result,
                    "recovery_detail": "No terminal evidence; manager identity unavailable. Review before retrying work.",
                }
    return inspect_attempt(engine, attempt_id)


if __name__ == "__main__":
    execute(store.engine_from_env(), os.environ["CUBICLE_HOME"], sys.argv[1])
