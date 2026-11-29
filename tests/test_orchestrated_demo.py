from dataclasses import asdict
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cubicle import cli, store
from cubicle.agents import AgentConfig
from cubicle.worker_models import resolve

spec = importlib.util.spec_from_file_location(
    "demo_agent_mlflow", Path(__file__).parents[1] / "scripts/demo_agent_mlflow.py"
)
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


def test_orchestrated_mode_launches_orchestrate_and_audits_linked_workers(tmp_path, monkeypatch):
    original = tmp_path / "original"
    original.mkdir()
    (original / "config.yaml").write_text(
        "orchestrator:\n  backend: claude\n  reasoning_effort: low\n"
    )
    home = tmp_path / "demo"
    home.mkdir()
    engine = create_engine(f"sqlite:///{home / 'attempts.db'}")
    store.initialize_database(engine)
    configs = [resolve(AgentConfig("claude")), resolve(AgentConfig("codex"))]
    commands = []
    parent = str(uuid.uuid4())

    def fake_run(command, **kwargs):
        commands.append(command)
        if command[0] == "git":
            Path(command[-1]).mkdir()
        else:
            assert command[3] == "orchestrate"
            assert kwargs["env"]["CUBICLE_HOME"] == str(home)
            assert kwargs["env"]["CUBICLE_DATABASE_URL"] == engine.url.render_as_string(
                hide_password=False
            )
            with Session(engine) as db, db.begin():
                db.add(store.OrchestratorSession(id=parent, backend="claude", config={}))
                for index, selected in enumerate(configs):
                    assignment = demo.demo_assignment(home / f"worker-{index}", selected, parent)
                    attempt = store.Attempt(
                        assignment=asdict(assignment),
                        status="succeeded",
                        result={"export_status": "exported"},
                    )
                    db.add(attempt)
                    db.flush()
                    path = demo.delegation.directory(home, attempt.id)
                    path.mkdir(parents=True)
                    (path / "launch.json").write_text(
                        json.dumps({"owner_role": "worker", "attempt_id": attempt.id})
                    )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(demo.subprocess, "run", fake_run)

    def no_direct_dispatch(*args, **kwargs):
        raise AssertionError("Python must not directly dispatch workers in orchestrator mode")

    monkeypatch.setattr(demo.delegation, "delegate", no_direct_dispatch)
    args = SimpleNamespace(
        orchestrator_backend=None, orchestrator_model=None, orchestrator_effort=None
    )
    assert demo.run_orchestrated(args, home, engine, home / "fixture", configs, original) == 0
    plan = json.loads((home / "demo-plan.json").read_text())
    assert len(plan["assignments"]) == 2
    assert plan["assignments"][0]["model"] == "claude-sonnet-4-6"
    assert plan["assignments"][1]["model"] == "gpt-6.1-terra"
    assert plan["check_each_completed_attempt"]["name"] == "report_structure"
    audit = json.loads((home / "orchestrator-audit.json").read_text())
    assert audit["sessions"] == [parent]
    assert all(row["parent_matches"] and row["launch_owner_matches"] for row in audit["workers"])
    assert audit["hook_coverage"].startswith("incomplete")


def test_managed_launch_keeps_explicit_demo_database(monkeypatch, tmp_path):
    shared = tmp_path / ".env"
    shared.write_text("CUBICLE_DATABASE_URL=sqlite:///global.db\n")
    monkeypatch.setattr(cli, "ENV_FILE", shared)
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setenv("CUBICLE_AGENT_ROLE", "orchestrator")
    monkeypatch.setenv("CUBICLE_DATABASE_URL", "sqlite:///demo.db")
    observed = {}

    def fake_exec(path, argv, env):
        observed.update(env)

    monkeypatch.setattr(cli.os, "execvpe", fake_exec)
    cli.launch_agent("codex", [])
    assert observed["CUBICLE_DATABASE_URL"] == "sqlite:///demo.db"
