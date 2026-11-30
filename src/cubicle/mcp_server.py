"""Local MCP interface for bounded worker assignments and evaluation."""

import os
from mcp.server.fastmcp import FastMCP

from cubicle import delegation, evaluation, store
from cubicle.agents import AgentConfig, Assignment

mcp = FastMCP(
    "Cubicle",
    host=os.environ.get("CUBICLE_MCP_HOST", "127.0.0.1"),
    port=int(os.environ.get("CUBICLE_MCP_PORT", "8765")),
)
_engine = None


def get_engine():
    global _engine
    if _engine is None:
        _engine = store.engine_from_env()
    return _engine


@mcp.tool()
def delegate_assignment(
    objective: str,
    workspace: str,
    context: list[str],
    outputs: list[str],
    completion_criteria: list[str],
    orchestrator_session: str,
    backend: str,
    model: str | None = None,
    max_turns: int | None = None,
    session_id: str | None = None,
    comparison_case: str | None = None,
    previous_attempt: str | None = None,
    max_seconds: int = 600,
    reasoning_effort: str | None = None,
    task_name: str | None = None,
    category: str = "other",
    grading_dimensions: list[str] | None = None,
    artifact_files: list[str] | None = None,
) -> dict:
    """Launch one bounded worker assignment without creating a task graph.

    Context entries are supplied contents, not automatically loaded file paths.
    Leave session_id unset for fresh baseline comparisons.
    """
    if os.environ.get("CUBICLE_ENABLE_WORKERS") != "1":
        raise ValueError("Host worker execution is disabled for this MCP server")
    assignment = Assignment(
        objective,
        workspace,
        tuple(context),
        tuple(outputs),
        tuple(completion_criteria),
        orchestrator_session,
        AgentConfig(backend, model, max_turns, session_id, max_seconds, reasoning_effort),
        comparison_case,
        previous_attempt,
        task_name=task_name,
        category=category,
        grading_dimensions=(tuple(grading_dimensions) if grading_dimensions is not None else None),
        artifact_files=tuple(artifact_files or ()),
    )
    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    return delegation.delegate(get_engine(), home, assignment)


@mcp.tool()
def list_worker_models() -> dict:
    """List approved worker models, aliases, supported efforts, and explicit defaults."""
    from cubicle.worker_models import catalog

    return catalog()


@mcp.tool()
def list_evaluation_config() -> dict:
    """List normalized task categories, available dimensions, and default grading selections."""
    from cubicle.rubrics import catalog

    return catalog()


@mcp.tool()
def get_orchestrator_session(session_id: str | None = None) -> dict:
    """Inspect this orchestrator's saved prompt/configuration and linked worker attempts."""
    from cubicle.orchestration import inspect_session

    identity = session_id or os.environ.get("CUBICLE_ORCHESTRATOR_ID")
    if not identity:
        raise ValueError("No orchestrator session ID supplied")
    return inspect_session(get_engine(), identity)


@mcp.tool()
def get_orchestrator_events(session_id: str | None = None, limit: int = 50) -> list[dict]:
    """Read available orchestrator hooks; worker-owned hooks are not included."""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    identity = session_id or os.environ.get("CUBICLE_ORCHESTRATOR_ID")
    if not identity or not 1 <= limit <= 100:
        raise ValueError("Supply a session ID and limit between 1 and 100")
    with Session(get_engine()) as db:
        rows = list(
            db.scalars(
                select(store.HookEvent)
                .where(
                    store.HookEvent.owner_id == identity,
                    store.HookEvent.owner_role == "orchestrator",
                )
                .order_by(store.HookEvent.created_at.desc())
                .limit(limit)
            )
        )
        return [
            {
                "id": row.id,
                "type": row.event_type,
                "payload": row.payload,
                "recorded_at": row.created_at.isoformat(),
            }
            for row in reversed(rows)
        ]


@mcp.tool()
def get_attempt(attempt_id: str) -> dict:
    """Inspect status and a compact result; full evidence remains on disk."""
    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    result = delegation.reconcile(get_engine(), home, attempt_id)
    if os.environ.get("CUBICLE_ORCHESTRATOR_MODE") == "1":
        return delegation.orchestrator_result(home, result)
    result["grading"] = evaluation.grading_status(result)
    return result


@mcp.tool()
def start_attempt_review(
    attempt_id: str,
    backend: str,
    model: str | None = None,
    reasoning_effort: str | None = None,
    max_seconds: int = 600,
) -> dict:
    """Launch an optional CLI reviewer against frozen artifacts and the saved task rubric."""
    if os.environ.get("CUBICLE_ENABLE_WORKERS") != "1":
        raise ValueError("Host worker execution is disabled for this MCP server")
    from cubicle import reviews

    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    return reviews.start(
        get_engine(), home, attempt_id, backend, model, reasoning_effort, max_seconds
    )


@mcp.tool()
def import_attempt_review(attempt_id: str, review_attempt_id: str) -> dict:
    """Validate captured reviewer scores and attach them to the target without rerunning workers."""
    from cubicle import reviews

    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    return reviews.import_assessments(get_engine(), home, attempt_id, review_attempt_id)


@mcp.tool()
def get_attempt_events(attempt_id: str, offset: int = 0, limit: int = 50) -> dict:
    """Read normalized observable events, including while a worker is running."""
    delegation.inspect_attempt(get_engine(), attempt_id)
    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    return delegation.events(home, attempt_id, offset, limit)


@mcp.tool()
def get_attempt_transcript(
    attempt_id: str, stream: str = "stdout", offset: int = 0, max_bytes: int = 4096
) -> dict:
    """Inspect a page of captured redacted native output when investigating an issue.

    Choose stdout or stderr; continue with next_offset until eof. Output may still
    grow while a worker runs. Capture is partial evidence, not guaranteed history.
    """
    delegation.inspect_attempt(get_engine(), attempt_id)
    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    return delegation.transcript(home, attempt_id, stream, offset, max_bytes)


@mcp.tool()
def cancel_attempt(attempt_id: str) -> dict:
    """Request cancellation of an identified worker manager process group."""
    if os.environ.get("CUBICLE_ENABLE_WORKERS") != "1":
        raise ValueError("Host worker execution is disabled for this MCP server")
    return delegation.cancel(get_engine(), attempt_id)


@mcp.tool()
def recover_attempt(attempt_id: str) -> dict:
    """Recover a terminal assignment or conservatively inspect a missing manager."""
    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    result = delegation.recover(get_engine(), home, attempt_id)
    if os.environ.get("CUBICLE_ORCHESTRATOR_MODE") == "1":
        return delegation.orchestrator_result(home, result)
    return result


@mcp.tool()
def export_attempt(attempt_id: str) -> dict:
    """Export or retry completed telemetry without rerunning the worker."""
    from cubicle import telemetry

    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    return telemetry.export_attempt(get_engine(), home, attempt_id)


@mcp.tool()
def record_attempt_evaluation(
    attempt_id: str,
    name: str,
    value: bool | str | float,
    evaluator: str,
    rubric_version: str,
    rationale: str,
    evidence: list[str],
    source_type: str = "HUMAN",
) -> dict:
    """Record an attributed assessment; use HUMAN only for actual human feedback."""
    return evaluation.record(
        get_engine(),
        attempt_id,
        name,
        value,
        evaluator,
        rubric_version,
        rationale,
        evidence,
        source_type,
    )


@mcp.tool()
def run_attempt_check(attempt_id: str, name: str, argv: list[str], rubric_version: str) -> dict:
    """Run a task-specific executable check and record its evidence and verdict."""
    if os.environ.get("CUBICLE_ENABLE_WORKERS") != "1":
        raise ValueError("Host execution is disabled for this MCP server")
    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    return evaluation.check(get_engine(), home, attempt_id, name, argv, rubric_version)


@mcp.tool()
def compare_attempts(attempt_ids: list[str]) -> dict:
    """Compare recorded inputs, reported usage, and evaluations across attempts."""
    from cubicle import comparison

    home = os.environ.get("CUBICLE_HOME", os.path.expanduser("~/.cubicle"))
    return comparison.compare(get_engine(), home, attempt_ids)


async def configure_orchestrator_tools():
    """Keep the normal orchestrator's toolbox focused; judging remains opt-in."""
    allowed = {
        "delegate_assignment",
        "list_worker_models",
        "list_evaluation_config",
        "get_orchestrator_session",
        "get_orchestrator_events",
        "get_attempt",
        "get_attempt_transcript",
        "cancel_attempt",
        "recover_attempt",
        "export_attempt",
        "run_attempt_check",
        "compare_attempts",
    }
    for tool in await mcp.list_tools():
        if tool.name not in allowed:
            mcp.remove_tool(tool.name)


def main():
    mcp.run(transport=os.environ.get("CUBICLE_MCP_TRANSPORT", "stdio"))


if __name__ == "__main__":
    main()
