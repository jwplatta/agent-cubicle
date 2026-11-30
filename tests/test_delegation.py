import json
import os
import sys
import time
from dataclasses import asdict

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cubicle import delegation, store
from cubicle.agents import AgentConfig, Assignment


def test_transcript_pages_preserve_unicode_and_allow_complete_review(tmp_path):
    import uuid

    attempt_id = str(uuid.uuid4())
    run_dir = delegation.directory(tmp_path, attempt_id)
    run_dir.mkdir(parents=True)
    original = "abc😀def\n" * 10
    (run_dir / "stdout.jsonl").write_text(original)
    (run_dir / "stderr.log").write_text("failure details")
    offset, chunks = 0, []
    while True:
        page = delegation.transcript(tmp_path, attempt_id, offset=offset, max_bytes=5)
        chunks.append(page["text"])
        assert page["next_offset"] > offset
        offset = page["next_offset"]
        if page["eof"]:
            break
    assert "".join(chunks) == original
    assert delegation.transcript(tmp_path, attempt_id, "stderr")["text"] == "failure details"
    with pytest.raises(ValueError):
        delegation.transcript(tmp_path, attempt_id, stream="../context.json")
    with pytest.raises(ValueError):
        delegation.transcript(tmp_path, attempt_id, max_bytes=8193)


def test_orchestrator_result_bounds_worker_text_and_keeps_evidence(tmp_path):
    import uuid

    attempt_id = str(uuid.uuid4())
    response = {key: ["x" * 500] * 20 for key in ("completed", "checks", "issues", "paths")}
    attempt = {
        "id": attempt_id,
        "status": "succeeded",
        "assignment": {"context": "secret"},
        "result": {"final_response": json.dumps(response), "prompt": "transcript"},
    }
    summary = delegation.orchestrator_result(tmp_path, attempt)
    assert summary["summary_format"] == "structured"
    assert len(summary["summary"]["completed"]) == 8
    assert len(summary["summary"]["completed"][0]) == 400
    assert "transcript" not in json.dumps(summary)
    assert summary["evidence_directory"] == str(tmp_path / "attempts" / attempt_id)
    attempt["result"]["final_response"] = "y" * 10000
    fallback = delegation.orchestrator_result(tmp_path, attempt)
    assert fallback["summary_format"] == "unavailable"
    assert fallback["response_truncated"] is True
    assert len(fallback["response_excerpt"]) == 1200


def test_graph_independent_execution_is_replayable(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'attempts.db'}")
    store.initialize_database(engine)
    assignment = Assignment(
        "inspect",
        str(tmp_path),
        ("supplied context",),
        ("report",),
        ("cite evidence",),
        "orchestrator",
        AgentConfig("codex"),
    )
    with Session(engine) as db, db.begin():
        attempt = store.Attempt(assignment=asdict(assignment))
        db.add(attempt)
        db.flush()
        attempt_id = attempt.id
    run_dir = delegation.directory(tmp_path, attempt_id)
    run_dir.mkdir(parents=True)

    def fake_run(args, cwd, directory, env, **kwargs):
        assert "supplied context" in args[-1]
        assert env["CUBICLE_ATTEMPT_ID"] == attempt_id
        (directory / "stdout.jsonl").write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "Evidence and report"},
                }
            )
            + "\n"
            + json.dumps({"type": "turn.completed", "usage": {"input_tokens": 3}})
            + "\n"
        )
        return 0

    monkeypatch.setattr(delegation.execution, "run_redacted", fake_run)
    result = delegation.execute(engine, tmp_path, attempt_id)
    assert result["status"] == "succeeded"
    assert result["result"]["final_response"] == "Evidence and report"
    assert result["result"]["evaluation"] is None
    assert delegation.reconcile(engine, tmp_path, attempt_id) == result
    with Session(engine) as db:
        from sqlalchemy import inspect

        assert not {"tasks", "nodes"}.intersection(inspect(engine).get_table_names())
    with pytest.raises(ValueError, match="awaiting execution"):
        delegation.execute(engine, tmp_path, attempt_id)


def test_exit_zero_without_completion_is_not_success():
    result = delegation.summarize("codex", [], 0)
    assert result["status"] == "failed"
    assert result["usage"] is None


def test_terminal_error_overrides_completion():
    result = delegation.summarize("claude", [{"type": "result", "is_error": True}], 0)
    assert result["status"] == "failed"


def test_attempt_path_rejects_traversal(tmp_path):
    with pytest.raises(ValueError):
        delegation.directory(tmp_path, "../outside")


def test_delegation_launches_cli_and_captures_redacted_observations(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'attempts.db'}")
    store.initialize_database(engine)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable = bin_dir / "claude"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "if '--version' in sys.argv:\n"
        "    print('fake-claude 1.0'); sys.exit(0)\n"
        "print(json.dumps({'type':'result','result':os.environ['TEST_API_KEY'],"
        "'usage':{'input_tokens':2},'is_error':False}))\n"
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TEST_API_KEY", "worker-test-secret-9876")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:1")
    assignment = Assignment(
        "inspect",
        str(tmp_path),
        ("context",),
        ("report",),
        ("evidence",),
        "supervisor",
        AgentConfig("claude", max_turns=2),
    )
    result = delegation.delegate(engine, tmp_path, assignment)
    attempt_id = result["attempt_id"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = delegation.inspect_attempt(engine, attempt_id)
        if state["result"].get("export_status") == "failed":
            break
        time.sleep(0.05)
    assert state["status"] == "succeeded", state
    assert state["assignment"]["config"]["model"] == "claude-sonnet-4-6"
    assert state["assignment"]["config"]["reasoning_effort"] == "low"
    assert state["result"]["final_response"] == "[REDACTED]"
    assert state["result"]["export_status"] == "failed"
    observed = delegation.events(tmp_path, attempt_id)["events"]
    assert observed[0]["timestamp_provenance"] == "observed"
    directory = delegation.directory(tmp_path, attempt_id)
    for path in directory.glob("*.json*"):
        assert "worker-test-secret-9876" not in path.read_text()
