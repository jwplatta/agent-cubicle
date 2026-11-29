import json
import os
import signal
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cubicle import orchestration, orchestrator_lifecycle as lifecycle, store


@pytest.mark.parametrize(
    "code,status",
    [(0, "ended"), (1, "failed"), (-11, "failed"), (130, "interrupted"), (143, "interrupted")],
)
def test_supervisor_records_native_exit(monkeypatch, tmp_path, code, status):
    monkeypatch.setenv("CUBICLE_DATABASE_URL", f"sqlite:///{tmp_path / 'state.db'}")
    monkeypatch.setattr(lifecycle, "start_monitor", lambda *args: None)
    assert orchestration.launch(tmp_path, lambda *args: code) == code
    directory = next((tmp_path / "orchestrators").iterdir())
    terminal = json.loads((directory / "terminal.json").read_text())
    assert terminal["status"] == status
    assert terminal["exit_code"] == code
    engine = store.engine_from_env()
    with Session(engine) as db:
        assert db.get(store.OrchestratorSession, directory.name).status == status
    # A late end hook or monitor cannot overwrite the actual exit code.
    lifecycle.finish(engine, directory, directory.name, "interrupted")
    assert json.loads((directory / "terminal.json").read_text()) == terminal


def test_launcher_failure_retains_session(monkeypatch, tmp_path):
    monkeypatch.setenv("CUBICLE_DATABASE_URL", f"sqlite:///{tmp_path / 'state.db'}")
    monkeypatch.setattr(lifecycle, "start_monitor", lambda *args: None)

    def fail(*args):
        raise FileNotFoundError("missing CLI")

    with pytest.raises(FileNotFoundError):
        orchestration.launch(tmp_path, fail)
    directory = next((tmp_path / "orchestrators").iterdir())
    assert json.loads((directory / "terminal.json").read_text())["status"] == "launch_failed"


def test_recovery_repairs_lost_supervisor_and_retries_export(monkeypatch, tmp_path):
    from cubicle import orchestrator_telemetry

    engine = create_engine(f"sqlite:///{tmp_path / 'state.db'}")
    store.initialize_database(engine)
    directory = tmp_path / "orchestrators/lost"
    directory.mkdir(parents=True)
    (directory / "owner.json").write_text(json.dumps({"pid": 999999, "identity": "old start"}))
    with Session(engine) as db, db.begin():
        db.add(store.OrchestratorSession(id="lost", backend="codex", config={}))
    monkeypatch.setattr(lifecycle, "owner_alive", lambda directory: False)
    exports = []
    monkeypatch.setattr(
        orchestrator_telemetry, "export_session", lambda *args: exports.append(args[-1])
    )
    lifecycle.recover(tmp_path, engine)
    terminal = json.loads((directory / "terminal.json").read_text())
    assert terminal["status"] == "interrupted"
    assert terminal["exit_code"] is None
    assert exports == ["lost"]


def test_monitor_detects_supervisor_loss(monkeypatch, tmp_path):
    from cubicle import orchestrator_telemetry

    engine = create_engine(f"sqlite:///{tmp_path / 'state.db'}")
    store.initialize_database(engine)
    directory = tmp_path / "orchestrators/lost"
    directory.mkdir(parents=True)
    (directory / "owner.json").write_text(json.dumps({"pid": 999999, "identity": "old start"}))
    with Session(engine) as db, db.begin():
        db.add(store.OrchestratorSession(id="lost", backend="codex", config={}))
    monkeypatch.setattr(store, "engine_from_env", lambda: engine)
    monkeypatch.setattr(lifecycle, "recover", lambda *args: None)
    monkeypatch.setattr(lifecycle, "owner_alive", lambda directory: False)
    monkeypatch.setattr(lifecycle.time, "sleep", lambda value: None)
    exports = []
    monkeypatch.setattr(
        orchestrator_telemetry, "export_session", lambda *args: exports.append(args[-1])
    )
    lifecycle.monitor(tmp_path, "lost")
    assert json.loads((directory / "terminal.json").read_text())["status"] == "interrupted"
    assert exports == ["lost"]


def test_supervised_child_returns_real_exit_code():
    assert (
        lifecycle.wait_for_cli(sys.executable, ["-c", "raise SystemExit(7)"], os.environ.copy())
        == 7
    )
    assert (
        lifecycle.wait_for_cli(
            sys.executable,
            ["-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"],
            os.environ.copy(),
        )
        == -signal.SIGTERM
    )


def test_kernel_lock_detects_owner_without_process_inspection(tmp_path):
    import fcntl

    with (tmp_path / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert lifecycle.owner_alive(tmp_path)
    assert not lifecycle.owner_alive(tmp_path)


def test_separate_monitor_records_hard_killed_supervisor(tmp_path):
    import subprocess
    import time

    environment = {
        **os.environ,
        "CUBICLE_DATABASE_URL": f"sqlite:///{tmp_path / 'state.db'}",
        "MLFLOW_TRACKING_URI": "invalid://",
        "CUBICLE_HOME": str(tmp_path),
    }
    script = """
import sys, time
from pathlib import Path
from cubicle import orchestration
orchestration.launch(Path(sys.argv[1]), lambda *args: time.sleep(30))
"""
    with (tmp_path / "supervisor.log").open("w") as log:
        parent = subprocess.Popen(
            [sys.executable, "-c", script, str(tmp_path)], env=environment, stdout=log, stderr=log
        )
    try:
        deadline = time.monotonic() + 10
        directory = None
        while time.monotonic() < deadline:
            directories = list((tmp_path / "orchestrators").glob("*/monitor.log"))
            if directories:
                directory = directories[0].parent
                break
            if parent.poll() is not None:
                pytest.fail((tmp_path / "supervisor.log").read_text())
            time.sleep(0.05)
        assert directory is not None
        parent.kill()
        parent.wait(timeout=5)
        while time.monotonic() < deadline:
            path = directory / "terminal.json"
            if path.exists() and (directory / "export.json").exists():
                break
            time.sleep(0.05)
        record = json.loads((directory / "terminal.json").read_text())
        assert record["status"] == "interrupted"
        assert record["exit_code"] is None
        assert "supervisor" in record["reason"].lower()
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)


def test_recovery_handles_crash_before_database_insert(monkeypatch, tmp_path):
    from cubicle import orchestrator_telemetry

    engine = create_engine(f"sqlite:///{tmp_path / 'state.db'}")
    store.initialize_database(engine)
    directory = tmp_path / "orchestrators/early-crash"
    directory.mkdir(parents=True)
    (directory / "session.json").write_text(
        json.dumps(
            {
                "lifecycle_version": 1,
                "agent": {"backend": "codex"},
                "started_at": store.now().isoformat(),
            }
        )
    )
    monkeypatch.setattr(orchestrator_telemetry, "export_session", lambda *args: None)
    lifecycle.recover(tmp_path, engine)
    assert json.loads((directory / "terminal.json").read_text())["status"] == "interrupted"
    with Session(engine) as db:
        assert db.get(store.OrchestratorSession, directory.name).status == "interrupted"
