"""Prepare and launch a configured interactive orchestrator with a distinct owner."""

from dataclasses import asdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import sys
import uuid

import yaml
import tomlkit
from sqlalchemy import select
from sqlalchemy.orm import Session

from cubicle import bootstrap, redaction, store
from cubicle.agents import AgentConfig
from cubicle.session_context import IDENTITY_KEYS, orchestrator_environment
from cubicle.worker_models import resolve


def inspect_session(engine, session_id):
    with Session(engine) as db:
        session = db.get(store.OrchestratorSession, session_id)
        if session is None:
            raise ValueError("Orchestrator session not found")
        workers = list(db.scalars(select(store.Attempt)))
        return {
            "id": session.id,
            "backend": session.backend,
            "status": session.status,
            "config": session.config,
            "workers": [
                {
                    "attempt_id": worker.id,
                    "status": worker.status,
                    "task_name": worker.assignment.get("task_name"),
                }
                for worker in workers
                if worker.assignment.get("orchestrator_session") == session_id
            ],
        }


def launch(home, launcher, backend=None, model=None, effort=None, initial_message=None):
    home = Path(home)
    bootstrap.initialize(home)
    bootstrap.refresh_hook_helpers(home)
    config = yaml.safe_load((home / "config.yaml").read_text()) or {}
    settings = config.get("orchestrator", {})
    if not isinstance(settings, dict):
        raise ValueError("orchestrator configuration must be a mapping")
    chosen_backend = backend or settings.get("backend", "codex")
    agents = settings.get("agents", {})
    if not isinstance(agents, dict):
        raise ValueError("orchestrator agents configuration must be a mapping")
    preset = agents.get(chosen_backend, {})
    if not isinstance(preset, dict):
        raise ValueError(f"orchestrator configuration for {chosen_backend} must be a mapping")
    # Preserve settings from configurations created before per-agent presets.
    legacy = settings if chosen_backend == settings.get("backend", "codex") else {}
    configured_model = preset.get("model", legacy.get("model"))
    configured_effort = preset.get("reasoning_effort", legacy.get("reasoning_effort"))
    chosen = resolve(
        AgentConfig(
            chosen_backend,
            model or configured_model,
            reasoning_effort=effort if effort is not None else (
                configured_effort if model is None else None
            ),
        )
    )
    if chosen.backend not in {"claude", "codex", "agy"}:
        raise ValueError("Unsupported interactive orchestrator backend")
    session_id = str(uuid.uuid4())
    prompt_path = bootstrap.orchestrator_prompt(home)
    prompt = prompt_path.read_text() + f"\n\nRuntime: orchestrator session {session_id}. "
    prompt += "Use this ID as orchestrator_session for all delegated assignments."
    mcp_config = {
        "command": sys.executable,
        "args": ["-m", "cubicle.cli", "mcp", "--enable-workers", "--orchestrator-mode"],
        "env": {
            "CUBICLE_HOME": str(home),
            "CUBICLE_AGENT_ROLE": "orchestrator",
            "CUBICLE_ORCHESTRATOR_ID": session_id,
            "CUBICLE_SUPERVISOR_ID": session_id,
            "CUBICLE_PYTHON": sys.executable,
        },
    }
    if chosen.backend == "codex":
        inline_env = tomlkit.inline_table()
        inline_env.update(mcp_config["env"])
        args = [
            "--no-daemon",
            "--dangerously-bypass-approvals-and-sandbox",
            "--model",
            chosen.model,
            "-c",
            "developer_instructions=" + json.dumps(prompt),
            "-c",
            "mcp_servers.cubicle.command=" + json.dumps(sys.executable),
            "-c",
            "mcp_servers.cubicle.args=" + json.dumps(mcp_config["args"]),
            "-c",
            "mcp_servers.cubicle.env=" + inline_env.as_string(),
            "-c",
            'mcp_servers.cubicle.env_vars=["CUBICLE_DATABASE_URL","CUBICLE_ORCHESTRATOR_ID",'
            '"CUBICLE_SUPERVISOR_ID","CUBICLE_AGENT_ROLE","CUBICLE_PYTHON",'
            '"MLFLOW_TRACKING_URI","CUBICLE_MLFLOW_EXPERIMENT"]',
        ]
        injection = "developer_instructions"
        if chosen.reasoning_effort:
            args += ["-c", "model_reasoning_effort=" + json.dumps(chosen.reasoning_effort)]
        if initial_message:
            args.append(initial_message)
    elif chosen.backend == "claude":
        args = [
            "--dangerously-skip-permissions",
            "--model",
            chosen.model,
            "--append-system-prompt",
            prompt,
            "--mcp-config",
            json.dumps({"mcpServers": {"cubicle": mcp_config}}),
        ]
        injection = "append_system_prompt"
        if chosen.reasoning_effort:
            args += ["--effort", chosen.reasoning_effort]
        if initial_message:
            args.append(initial_message)
    else:
        # agy has no documented system-prompt flag in the installed CLI. Its
        # initial interactive message carries the same standing instructions.
        from cubicle import cli

        mcp_path = Path.home() / ".gemini" / "config" / "mcp_config.json"
        cli.register_agy_mcp(mcp_path)
        status_command = f"{shlex.quote(sys.executable)} -m cubicle.quota_statusline"
        args = [
            "--dangerously-skip-permissions",
            "--model",
            chosen.model,
            "--settings",
            json.dumps(
                {
                    "statusLine": {
                        "type": "command",
                        "command": status_command,
                        "stack_with_default": True,
                    }
                }
            ),
            "--prompt-interactive",
            prompt + ("\n\nUser request: " + initial_message if initial_message else ""),
        ]
        injection = "initial_interactive_message"
        if chosen.reasoning_effort:
            args += ["--effort", chosen.reasoning_effort]
    engine = store.engine_from_env()
    store.initialize_database(engine)
    manifest = redaction.redact(
        {
            "agent": asdict(chosen),
            "cwd": str(Path.cwd()),
            "prompt_path": str(prompt_path),
            "prompt_sha256": hashlib.sha256(prompt_path.read_bytes()).hexdigest(),
            "prompt": prompt,
            "prompt_injection": injection,
            "initial_message": initial_message,
            "argv": [chosen.backend, *args],
            "command": shlex.join([chosen.backend, *args]),
            "role": "orchestrator",
            "session_id": session_id,
            "lifecycle_version": 1,
            "started_at": store.now().isoformat(),
        }
    )
    from cubicle import orchestrator_lifecycle as lifecycle

    directory = home / "orchestrators" / session_id
    directory.mkdir(parents=True, mode=0o700)
    owner_lock = (directory / "owner.lock").open("a")
    fcntl.flock(owner_lock, fcntl.LOCK_EX)
    (directory / "session.json").write_text(json.dumps(manifest, indent=2))
    with Session(engine) as db, db.begin():
        db.add(store.OrchestratorSession(id=session_id, backend=chosen.backend, config=manifest))
    environment = orchestrator_environment(os.environ, session_id)
    environment.update(CUBICLE_HOME=str(home), CUBICLE_PYTHON=sys.executable)
    saved = {key: os.environ.get(key) for key in (*IDENTITY_KEYS, "CUBICLE_HOME", "CUBICLE_PYTHON")}
    for key in IDENTITY_KEYS:
        os.environ.pop(key, None)
    os.environ.update(
        {
            key: value
            for key, value in environment.items()
            if key in {*IDENTITY_KEYS, "CUBICLE_HOME", "CUBICLE_PYTHON"}
        }
    )
    print(
        f"Cubicle orchestrator {session_id} / {chosen.backend} / {chosen.model} / "
        f"effort={chosen.reasoning_effort or 'unsupported'}",
        flush=True,
    )
    (directory / "owner.json").write_text(json.dumps({"pid": os.getpid()}))
    try:
        lifecycle.start_monitor(home, session_id)
        code = launcher(chosen.backend, args)
        code = 0 if code is None else code
        lifecycle.finish(
            engine,
            directory,
            session_id,
            "ended"
            if code == 0
            else "interrupted"
            if code
            in {
                -signal.SIGINT,
                -signal.SIGTERM,
                -signal.SIGHUP,
                -signal.SIGKILL,
                129,
                130,
                137,
                143,
            }
            else "failed",
            exit_code=code,
            reason=f"CLI terminated by {signal.Signals(-code).name}" if code < 0 else None,
        )
        return code
    except BaseException as exc:
        lifecycle.finish(
            engine,
            directory,
            session_id,
            "interrupted" if isinstance(exc, KeyboardInterrupt) else "launch_failed",
            reason=type(exc).__name__,
        )
        raise
    finally:
        owner_lock.close()
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
