from dataclasses import asdict
import json
import subprocess

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cubicle import delegation, execution_metrics, store
from cubicle.agents import AgentConfig, Assignment


def test_nonprogramming_folder_counts_actual_changes(tmp_path):
    (tmp_path / "notes.txt").write_text("first\nsecond\n")
    (tmp_path / "image.bin").write_bytes(b"before\0")
    before = execution_metrics.file_snapshot(tmp_path)
    (tmp_path / "notes.txt").write_text("first\nreplacement\nthird\n")
    (tmp_path / "report.md").write_text("new report\n")
    (tmp_path / "image.bin").write_bytes(b"after\0")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__/generated").write_text("do not count")
    counts = execution_metrics.file_changes(before, execution_metrics.file_snapshot(tmp_path))
    assert counts["files_changed"] == 3
    assert counts["lines_added"] == 3
    assert counts["lines_deleted"] == 1
    assert counts["non_text_files_changed"] == 1


def test_existing_dirty_changes_and_worker_commits_do_not_distort_counts(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init")
    (tmp_path / "notes.txt").write_text("original\n")
    git("add", "notes.txt")
    commit = (
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@localhost",
        "commit",
        "-m",
        "Snapshot",
    )
    git(*commit)
    (tmp_path / "notes.txt").write_text("pre-existing edit\n")
    before = execution_metrics.file_snapshot(tmp_path)
    (tmp_path / "notes.txt").write_text("pre-existing edit\nworker addition\n")
    (tmp_path / "report.md").write_text("report\n")
    git("add", ".")
    git(*commit)
    counts = execution_metrics.file_changes(before, execution_metrics.file_snapshot(tmp_path))
    assert counts["files_changed"] == 2
    assert counts["lines_added"] == 2
    assert counts["lines_deleted"] == 0


def test_incomplete_scan_remains_unknown_and_spool_is_excluded(tmp_path, monkeypatch):
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "stream.jsonl").write_text("ignored")
    empty = execution_metrics.file_snapshot(tmp_path, excluded_paths=(spool,))
    assert not empty["files"]
    monkeypatch.setattr(execution_metrics, "MAX_FILE_BYTES", 2)
    (tmp_path / "large.txt").write_text("too large")
    partial = execution_metrics.file_snapshot(tmp_path, excluded_paths=(spool,))
    counts = execution_metrics.file_changes(empty, partial)
    assert counts["files_changed"] is None
    assert counts["lines_added"] is None


def test_only_reported_token_fields_are_exported():
    attempt = {
        "status": "failed",
        "result": {
            "started_at": "2026-11-29T12:00:00+00:00",
            "usage": {"input_tokens": 5, "output_tokens": 2, "cache_read_input_tokens": 10},
        },
    }
    values = execution_metrics.measurements(
        attempt, {"exit_code": 124, "finished_at": "2026-11-29T12:00:02+00:00"}
    )
    assert values["elapsed_seconds"] == 2
    assert values["reported_input_tokens"] == 5
    assert values["reported_cache_read_input_tokens"] == 10
    assert "reported_total_tokens" not in values
    assert values["timed_out"] is None
    assert values["files_changed"] is None


@pytest.mark.parametrize("timeout", [True, False])
def test_timeout_is_distinct_from_native_exit_124(tmp_path, monkeypatch, timeout):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    engine = create_engine(f"sqlite:///{tmp_path / 'attempts.db'}")
    store.initialize_database(engine)
    assignment = Assignment(
        "inspect",
        str(workspace),
        (),
        ("response",),
        ("evidence",),
        "session",
        AgentConfig("claude"),
    )
    with Session(engine) as db, db.begin():
        attempt = store.Attempt(assignment=asdict(assignment))
        db.add(attempt)
        db.flush()
        aid = attempt.id
    directory = delegation.directory(tmp_path, aid)
    directory.mkdir(parents=True)

    def fake_run(args, cwd, run_dir, env, **kwargs):
        (run_dir / "stdout.jsonl").write_text("")
        if timeout:
            raise subprocess.TimeoutExpired("claude", 1)
        return 124

    monkeypatch.setattr(delegation.execution, "run_redacted", fake_run)
    from cubicle import telemetry

    monkeypatch.setattr(telemetry, "export_attempt", lambda *args: {})
    result = delegation.execute(engine, tmp_path, aid)
    marker = json.loads((directory / "terminal.json").read_text())
    assert result["status"] == "failed"
    assert marker["timed_out"] is timeout
    assert marker["exit_code_source"] == ("harness_timeout" if timeout else "process")
    assert result["result"]["automatic_metrics"]["timed_out"] is timeout
    assert result["result"]["automatic_metrics"]["files_changed"] == 0
