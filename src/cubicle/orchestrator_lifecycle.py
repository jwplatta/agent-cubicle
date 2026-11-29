"""Durable orchestrator termination evidence and an independent export monitor."""

from datetime import datetime
import fcntl
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

from sqlalchemy.orm import Session

from cubicle import redaction, store


def owner_alive(directory):
    """The kernel releases this lock even after SIGKILL or a machine restart."""
    with (Path(directory) / "owner.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def finish(engine, directory, session_id, status, exit_code=None, reason=None):
    """First terminal evidence wins, including when hooks arrive late."""
    directory = Path(directory)
    with (directory / "lifecycle.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = directory / "terminal.json"
        if path.exists():
            record = json.loads(path.read_text())
        else:
            record = {
                "status": status,
                "exit_code": exit_code,
                "reason": reason,
                "finished_at": store.now().isoformat(),
            }
            temporary = directory / "terminal.tmp"
            temporary.write_text(json.dumps(redaction.redact(record), indent=2))
            temporary.replace(path)
        with Session(engine) as db, db.begin():
            session = db.get(store.OrchestratorSession, session_id)
            session.status = record["status"]
        return record


def start_monitor(home, session_id):
    directory = Path(home) / "orchestrators" / session_id
    with (directory / "monitor.log").open("a") as log:
        subprocess.Popen(
            [sys.executable, "-m", __name__, str(home), session_id],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )


def monitor(home, session_id):
    from cubicle.orchestrator_telemetry import export_session

    directory = Path(home) / "orchestrators" / session_id
    engine = store.engine_from_env()
    recover(home, engine)
    last_export = 0
    while True:
        terminal = (directory / "terminal.json").exists()
        if not terminal and not owner_alive(directory):
            finish(
                engine,
                directory,
                session_id,
                "interrupted",
                reason="Supervisor disappeared; exact CLI exit status unavailable",
            )
            terminal = True
        if terminal:
            finish(engine, directory, session_id, "interrupted")
            # Let final hook writers finish; replay remains safe if they arrive later.
            time.sleep(1)
        if terminal or time.monotonic() - last_export >= 15:
            export_session(engine, home, session_id)
            last_export = time.monotonic()
        if terminal:
            return
        time.sleep(1)


def recover(home, engine):
    """Repair sessions after a machine restart or loss of the independent monitor."""
    from cubicle.orchestrator_telemetry import export_session

    for directory in (Path(home) / "orchestrators").glob("*"):
        owner_path = directory / "owner.json"
        manifest_path = directory / "session.json"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
        if not owner_path.exists() and manifest.get("lifecycle_version") != 1:
            continue
        if owner_alive(directory):
            continue
        # A crash between the durable manifest and DB insert is recoverable too.
        with Session(engine) as db, db.begin():
            if db.get(store.OrchestratorSession, directory.name) is None:
                if not manifest:
                    continue
                db.add(
                    store.OrchestratorSession(
                        id=directory.name,
                        backend=manifest["agent"]["backend"],
                        config=manifest,
                        created_at=datetime.fromisoformat(manifest["started_at"]),
                    )
                )
        if not (directory / "terminal.json").exists():
            if owner_alive(directory):
                continue
            finish(
                engine,
                directory,
                directory.name,
                "interrupted",
                reason="Recovered session whose supervisor is no longer running",
            )
        finish(engine, directory, directory.name, "interrupted")
        export_path = directory / "export.json"
        exported = json.loads(export_path.read_text()) if export_path.exists() else {}
        if exported.get("status") != "exported" or not exported.get("terminal"):
            export_session(engine, home, directory.name)


def wait_for_cli(executable, argv, env):
    """Keep terminal input/output attached while retaining a supervising process."""
    child = subprocess.Popen([executable, *argv], env=env)
    previous = {}

    def forward(number, frame):
        child.send_signal(number)

    for number in (signal.SIGTERM, signal.SIGHUP):
        previous[number] = signal.signal(number, forward)
    try:
        while True:
            try:
                return child.wait()
            except KeyboardInterrupt:
                # Both processes share the foreground terminal process group. The
                # CLI receives Ctrl+C itself and may use it to cancel just a turn.
                continue
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    monitor(Path(sys.argv[1]), sys.argv[2])
