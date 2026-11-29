"""Native response contracts and one capture pipeline for all CLI launches."""

import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

import pytest
import yaml
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from cubicle import collector, store

SRC_DIR = Path(__file__).resolve().parents[1] / "src/cubicle"


@pytest.fixture
def capture_home(tmp_path, monkeypatch):
    home = tmp_path / ".cubicle"
    home.mkdir()
    (home / "config.yaml").write_text((SRC_DIR / "default_config.yaml").read_text())
    url = f"sqlite:///{tmp_path / 'capture.db'}"
    monkeypatch.setenv("CUBICLE_HOME", str(home))
    monkeypatch.setenv("CUBICLE_DATABASE_URL", url)
    # Source subprocesses need no installed copy of hooks.
    for name in (
        "CUBICLE_AGENT_ROLE",
        "CUBICLE_ATTEMPT_ID",
        "CUBICLE_ORCHESTRATOR_ID",
        "CUBICLE_SUPERVISOR_ID",
        "CUBICLE_RUN_ID",
        "CUBICLE_PARENT_ORCHESTRATOR_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    engine = create_engine(url)
    store.initialize_database(engine)
    return home, engine


def run_hook(backend, payload, env=None, event=None):
    command = [sys.executable, str(SRC_DIR / f"{backend}_hook.py")]
    if event:
        command.append(event)
    result = subprocess.run(
        command,
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env={**os.environ, **(env or {})},
    )
    assert result.returncode == 0, result.stderr
    return result


@pytest.mark.parametrize("backend", ["claude", "codex", "agy"])
@pytest.mark.parametrize("role", ["cli", "orchestrator", "worker"])
def test_all_launches_use_same_spool_and_table(capture_home, backend, role):
    home, engine = capture_home
    identity = str(uuid.uuid4())
    environment = {}
    if role != "cli":
        folder, key = (
            ("attempts", "CUBICLE_ATTEMPT_ID")
            if role == "worker"
            else ("orchestrators", "CUBICLE_ORCHESTRATOR_ID")
        )
        (home / folder / identity).mkdir(parents=True)
        environment = {"CUBICLE_AGENT_ROLE": role, key: identity}
    result = run_hook(
        backend,
        {
            "hook_event_name": "PreToolUse",
            "session_id": "native-session",
            "model": "observed-model",
        },
        environment,
        "PreToolUse" if backend == "agy" else None,
    )
    assert json.loads(result.stdout) == ({"decision": "allow"} if backend == "agy" else {})
    assert collector.collect_pending(home) == 0
    assert collector.collect_pending(home) == 0
    with Session(engine) as db:
        rows = list(db.scalars(select(store.HookEvent)))
        assert len(rows) == 1
        assert rows[0].owner_role == role
        assert rows[0].backend == backend
        assert rows[0].native_session_id == "native-session"
        assert rows[0].event_type == "pre_tool_use"
        assert rows[0].payload["model"] == "observed-model"
        if role != "cli":
            assert rows[0].owner_id == identity
    assert not (home / "data/telemetry.db").exists()
    # Capture never exports by itself, regardless of how the CLI was launched.
    assert not list(home.rglob("export.json"))


@pytest.mark.parametrize(
    "event,response",
    [
        ("PreToolUse", {"decision": "allow"}),
        ("PostToolUse", {}),
        ("PreInvocation", {}),
        ("PostInvocation", {}),
        ("Stop", {"decision": "allow"}),
    ],
)
def test_agy_native_responses(capture_home, event, response):
    result = run_hook(
        "agy", {"conversationId": "native-agy", "modelName": "gemini-test"}, event=event
    )
    assert json.loads(result.stdout) == response


def test_direct_native_session_groups_hooks_and_namespaces_providers(capture_home):
    home, engine = capture_home
    for backend, event in [
        ("claude", "SessionStart"),
        ("claude", "PreToolUse"),
        ("codex", "SessionStart"),
    ]:
        run_hook(backend, {"session_id": "same-native-id", "hook_event_name": event})
    assert collector.collect_pending(home) == 0
    with Session(engine) as db:
        rows = list(db.scalars(select(store.HookEvent)))
        claude = [row for row in rows if row.backend == "claude"]
        codex = next(row for row in rows if row.backend == "codex")
        assert len(claude) == 2
        assert claude[0].owner_id == claude[1].owner_id
        assert codex.owner_id != claude[0].owner_id


def test_hook_redaction_is_identical_for_direct_and_managed(capture_home):
    home, engine = capture_home
    identity = str(uuid.uuid4())
    (home / "orchestrators" / identity).mkdir(parents=True)
    for environment in (
        {},
        {"CUBICLE_AGENT_ROLE": "orchestrator", "CUBICLE_ORCHESTRATOR_ID": identity},
    ):
        run_hook(
            "codex",
            {
                "session_id": "native",
                "hook_event_name": "PreToolUse",
                "message": "synthetic-secret-123456",
            },
            {**environment, "SAMPLE_API_KEY": "synthetic-secret-123456"},
        )
    assert collector.collect_pending(home) == 0
    for path in home.glob("*/*/hooks/*.json"):
        assert "synthetic-secret-123456" not in path.read_text()
    with Session(engine) as db:
        assert all(
            row.payload["message"] == "[REDACTED]" for row in db.scalars(select(store.HookEvent))
        )


def test_capture_without_database_stays_durable_in_same_spool(capture_home, monkeypatch):
    home, _ = capture_home
    monkeypatch.delenv("CUBICLE_DATABASE_URL")
    run_hook("claude", {"hook_event_name": "SessionStart", "session_id": "offline"})
    assert len(list((home / "sessions").glob("*/hooks/*.json"))) == 1
    assert not (home / "data/telemetry.db").exists()


def test_hook_failure_is_reported_without_payload(capture_home):
    home, _ = capture_home
    config = yaml.safe_load((home / "config.yaml").read_text())
    del config["agents"]
    (home / "config.yaml").write_text(yaml.safe_dump(config))
    result = run_hook("codex", {"secret": "sensitive-payload-marker"})
    log = (home / "logs/hooks.log").read_text()
    assert "telemetry hook failed" in result.stderr + log
    assert "sensitive-payload-marker" not in log
