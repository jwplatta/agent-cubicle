import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import tomlkit
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from cubicle import bootstrap, mcp_server, orchestration, rubrics, store
from cubicle.agents import AgentConfig, Assignment, CLIAdapter


def test_orchestrator_presets_and_legacy_config(monkeypatch, tmp_path):
    import yaml
    from cubicle import orchestrator_lifecycle

    monkeypatch.setattr(orchestrator_lifecycle, "start_monitor", lambda *args: None)
    monkeypatch.setenv("CUBICLE_DATABASE_URL", f"sqlite:///{tmp_path / 'state.db'}")
    monkeypatch.setenv("CUBICLE_HOME", str(tmp_path))
    bootstrap.initialize(tmp_path)
    config_path = tmp_path / "config.yaml"
    config = yaml.safe_load(config_path.read_text())
    config["orchestrator"] = {
        "backend": "claude",
        "model": "opus",
        "reasoning_effort": "medium",
        "agents": {"codex": {"model": "gpt-6.2-sol", "reasoning_effort": "high"}},
    }
    config_path.write_text(yaml.safe_dump(config))
    launches = []

    def launcher(agent, args):
        launches.append((agent, args))

    orchestration.launch(tmp_path, launcher)
    orchestration.launch(tmp_path, launcher, backend="codex")
    orchestration.launch(tmp_path, launcher, backend="claude", model="haiku")
    assert launches[0][1][launches[0][1].index("--model") + 1] == "claude-opus-4-6"
    assert launches[0][1][launches[0][1].index("--effort") + 1] == "medium"
    assert "gpt-6.2-sol" in launches[1][1]
    assert 'model_reasoning_effort="high"' in launches[1][1]
    assert "--effort" not in launches[2][1]


@pytest.mark.parametrize("backend", ["codex", "claude", "agy"])
def test_orchestrate_launches_fresh_owner_with_versioned_prompt_and_model(
    monkeypatch, tmp_path, backend
):
    from cubicle import orchestrator_lifecycle

    monkeypatch.setattr(orchestrator_lifecycle, "start_monitor", lambda *args: None)
    url = f"sqlite:///{tmp_path / 'state.db'}"
    monkeypatch.setenv("CUBICLE_DATABASE_URL", url)
    monkeypatch.setenv("CUBICLE_HOME", str(tmp_path))
    monkeypatch.setenv("CUBICLE_ATTEMPT_ID", "stale-worker")
    monkeypatch.setenv("CUBICLE_AGENT_ROLE", "worker")
    from cubicle import cli

    monkeypatch.setattr(cli, "register_agy_mcp", lambda path: None)
    launched = {}

    def launcher(agent, args):
        launched.update(backend=agent, args=args, env=dict(os.environ))

    orchestration.launch(tmp_path, launcher, backend=backend, initial_message="Review my research")
    env = launched["env"]
    assert env["CUBICLE_AGENT_ROLE"] == "orchestrator"
    assert "CUBICLE_ATTEMPT_ID" not in env
    assert env["CUBICLE_ORCHESTRATOR_ID"] == env["CUBICLE_SUPERVISOR_ID"]
    with Session(create_engine(url)) as db:
        session = db.scalar(select(store.OrchestratorSession))
        assert session.id == env["CUBICLE_ORCHESTRATOR_ID"]
        assert session.config["agent"]["reasoning_effort"] == "low"
        assert Path(session.config["prompt_path"]).is_file()
        assert "Do not construct task graphs" in session.config["prompt"]
        assert session.config["initial_message"] == "Review my research"
    assert os.environ["CUBICLE_ATTEMPT_ID"] == "stale-worker"
    args = launched["args"]
    if backend == "codex":
        setting = next(arg for arg in args if arg.startswith("mcp_servers.cubicle.env="))
        parsed = tomlkit.parse(setting)
        assert parsed["mcp_servers"]["cubicle"]["env"]["CUBICLE_AGENT_ROLE"] == "orchestrator"
        assert any(arg.startswith("developer_instructions=") for arg in args)
    elif backend == "claude":
        assert "--append-system-prompt" in args
        settings = json.loads(args[args.index("--mcp-config") + 1])
        assert "--orchestrator-mode" in settings["mcpServers"]["cubicle"]["args"]
    else:
        assert "--prompt-interactive" in args


def test_normal_orchestrator_tools_exclude_graph_and_judging(monkeypatch):
    names = {
        "delegate_assignment",
        "get_orchestrator_session",
        "get_attempt_events",
        "get_attempt_transcript",
        "add_node",
        "start_attempt_review",
        "record_attempt_evaluation",
        "run_attempt_check",
    }

    class Server:
        async def list_tools(self):
            return [SimpleNamespace(name=name) for name in names]

        def remove_tool(self, name):
            names.remove(name)

    monkeypatch.setattr(mcp_server, "mcp", Server())
    asyncio.run(mcp_server.configure_orchestrator_tools())
    assert names == {
        "delegate_assignment",
        "get_orchestrator_session",
        "run_attempt_check",
        "get_attempt_transcript",
    }


def test_human_rubric_is_shared_and_category_is_normalized(tmp_path):
    assignment = rubrics.prepare(
        Assignment(
            "Analyze sources",
            str(tmp_path),
            (),
            ("report",),
            ("cite sources",),
            "session",
            AgentConfig("claude"),
            category="research",
        )
    )
    assert assignment.category == "research"
    assert assignment.grading_dimensions == (
        "goal_met",
        "completeness",
        "scope_adherence",
        "intervention",
    )
    for definition in assignment.rubric["dimensions"].values():
        assert definition["sources"] == ["HUMAN"]
    rubrics.validate_value(assignment.rubric["dimensions"]["goal_met"], "partially")
    rubrics.validate_value(assignment.rubric["dimensions"]["intervention"], "minor")


def test_claude_initial_native_session_is_separate_from_resume():
    import uuid

    native = str(uuid.uuid4())
    args = CLIAdapter("claude").command("task", AgentConfig("claude", initial_session_id=native))
    assert args[args.index("--session-id") + 1] == native
    assert "--resume" not in args
    with pytest.raises(ValueError, match="fresh Claude"):
        AgentConfig("claude", session_id="existing", initial_session_id=native)


def test_installed_prompt_fallback(monkeypatch, tmp_path):
    resources = tmp_path / "installed/cubicle/resources"
    resources.mkdir(parents=True)
    (resources / "orchestrator.md").write_text("Packaged orchestrator role")
    monkeypatch.setattr(bootstrap, "RESOURCE_DIR", resources)
    deployed = bootstrap.orchestrator_prompt(tmp_path / "home")
    assert deployed.read_text() == "Packaged orchestrator role"
