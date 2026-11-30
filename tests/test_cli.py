import pytest
import json
import tomllib

from cubicle import cli


def test_automatic_hook_setup_preserves_settings_and_is_idempotent(monkeypatch, tmp_path):
    home = tmp_path / "cubicle"
    agents = tmp_path / "agents"
    claude = agents / "claude"
    codex = agents / "codex"
    claude.mkdir(parents=True)
    codex.mkdir(parents=True)
    (claude / "settings.json").write_text(json.dumps({"disableAllHooks": True, "theme": "dark"}))
    (codex / "config.toml").write_text("[features]\nhooks = false\n")
    monkeypatch.setattr(cli, "CUBICLE_HOME", home)
    monkeypatch.setattr(cli, "CUBICLE_CONFIG", home / "config.yaml")
    monkeypatch.setattr(cli, "HOOKS_INSTALL_DIR", home / "hooks")
    monkeypatch.setattr(cli, "AGY_HOOKS_JSON", agents / "agy" / "hooks.json")
    monkeypatch.setattr(cli, "get_agent_home", lambda agent: agents / agent)

    cli.ensure_native_hooks()
    cli.ensure_native_hooks()
    assert (home / ".native-hooks-installed").exists()
    claude_settings = json.loads((claude / "settings.json").read_text())
    assert claude_settings["disableAllHooks"] is True
    assert claude_settings["theme"] == "dark"
    codex_settings = tomllib.loads((codex / "config.toml").read_text())
    assert codex_settings["features"]["hooks"] is False
    assert len(codex_settings["hooks"]["SessionStart"]) == 1
    assert "cubicle-telemetry" in json.loads((agents / "agy" / "hooks.json").read_text())
    assert not (agents / "copilot").exists()


def test_codex_hook_registration_preserves_unrelated_settings(tmp_path):
    import tomllib

    path = tmp_path / "config.toml"
    path.write_text("""# Keep this comment
model = "example"
[features]
other = true
[[hooks.PreToolUse]]
matcher = "*"
[[hooks.PreToolUse.hooks]]
name = "other-hook"
type = "command"
command = "echo keep"
[mcp_servers.example]
command = "example"
""")
    cli.update_codex_toml(path, "/tmp/cubicle-hook.py", ["PreToolUse", "Stop"])
    cli.update_codex_toml(path, "/tmp/cubicle-hook.py", ["PreToolUse", "Stop"])
    data = tomllib.loads(path.read_text())
    assert data["mcp_servers"]["example"]["command"] == "example"
    assert data["features"]["other"] is True
    assert (
        sum(
            h["name"] == "cubicle-telemetry"
            for group in data["hooks"]["PreToolUse"]
            for h in group["hooks"]
        )
        == 1
    )
    assert "# Keep this comment" in path.read_text()
    cli.remove_codex_toml(path, "/tmp/cubicle-hook.py")
    data = tomllib.loads(path.read_text())
    assert data["hooks"]["PreToolUse"][0]["hooks"][0]["name"] == "other-hook"
    assert data["mcp_servers"]["example"]["command"] == "example"


def test_hook_registration_refuses_invalid_json_without_replacing_it(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{invalid")
    with pytest.raises(ValueError, match="refusing to overwrite"):
        cli.update_json_settings("claude", path, tmp_path / "hook.py", ["Stop"])
    assert path.read_text() == "{invalid"
    monkeypatch.setattr(cli, "AGY_HOOKS_JSON", path)
    with pytest.raises(ValueError, match="refusing to overwrite"):
        cli.write_agy_hooks_json(tmp_path / "hook.py", ["Stop"])
    assert path.read_text() == "{invalid"


def test_main_dispatches_claude_wrapper(monkeypatch):
    calls = []

    def fake_launch(agent, argv):
        calls.append((agent, argv))

    monkeypatch.setattr(cli, "launch_agent", fake_launch)

    cli.main(["claude", "--help"])

    assert calls == [("claude", ["--help"])]


@pytest.mark.parametrize("agent", ["claude", "agy", "codex"])
def test_launch_agent_sets_family_and_forwards_args(monkeypatch, agent, tmp_path):
    captured = {}

    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/local/bin/{name}")

    def fake_execvpe(path, argv, env):
        captured["path"] = path
        captured["argv"] = argv
        captured["env"] = env
        raise SystemExit(0)

    monkeypatch.setattr(cli.os, "execvpe", fake_execvpe)
    monkeypatch.setenv("UNCHANGED_VAR", "present")

    with pytest.raises(SystemExit) as excinfo:
        cli.launch_agent(agent, ["chat", "--flag"])

    assert excinfo.value.code == 0
    assert captured["path"] == f"/usr/local/bin/{agent}"
    assert captured["argv"] == [agent, "chat", "--flag"]
    assert captured["env"]["CUBICLE_LLM_FAMILY"] == agent
    assert captured["env"]["UNCHANGED_VAR"] == "present"


def test_launch_agent_loads_shared_env_and_overrides_process_env(monkeypatch, tmp_path):
    captured = {}
    env_file = tmp_path / ".env"
    env_file.write_text('SHARED_TOKEN="from-file"\nUNCHANGED_VAR="override"\n')

    monkeypatch.setattr(cli, "ENV_FILE", env_file)
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/local/bin/{name}")

    def fake_execvpe(path, argv, env):
        captured["env"] = env
        raise SystemExit(0)

    monkeypatch.setattr(cli.os, "execvpe", fake_execvpe)
    monkeypatch.setenv("UNCHANGED_VAR", "from-shell")

    with pytest.raises(SystemExit):
        cli.launch_agent("codex", ["exec", "status"])

    assert captured["env"]["SHARED_TOKEN"] == "from-file"
    assert captured["env"]["UNCHANGED_VAR"] == "override"


def test_launch_agent_fails_when_executable_missing(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)

    with pytest.raises(SystemExit) as excinfo:
        cli.launch_agent("claude", ["--help"])

    assert excinfo.value.code == 1
    assert "Could not find 'claude' on PATH" in capsys.readouterr().err


def test_set_env_creates_file_and_updates_existing_key(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "CUBICLE_HOME", tmp_path)
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")

    cli.main(["set-env", "API_KEY", "first"])
    cli.main(["set-env", "API_KEY", "second"])
    cli.main(["set-env", "GREETING", "hello world"])

    assert (tmp_path / ".env").read_text() == 'API_KEY="second"\nGREETING="hello world"\n'
    assert "Set API_KEY" in capsys.readouterr().out


def test_unset_env_removes_key_and_is_noop_if_missing(monkeypatch, tmp_path, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text('API_KEY="secret"\nKEEP_ME="yes"\n')
    monkeypatch.setattr(cli, "CUBICLE_HOME", tmp_path)
    monkeypatch.setattr(cli, "ENV_FILE", env_file)

    cli.main(["unset-env", "API_KEY"])
    assert env_file.read_text() == 'KEEP_ME="yes"\n'

    cli.main(["unset-env", "DOES_NOT_EXIST"])
    assert env_file.read_text() == 'KEEP_ME="yes"\n'
    assert "Removed API_KEY" in capsys.readouterr().out


def test_list_env_prints_current_entries(monkeypatch, tmp_path, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text('API_KEY="secret"\nGREETING="hello world"\n')
    monkeypatch.setattr(cli, "ENV_FILE", env_file)

    cli.main(["list-env"])

    assert capsys.readouterr().out == "API_KEY=secret\nGREETING=hello world\n"


def test_set_env_rejects_invalid_name(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "CUBICLE_HOME", tmp_path)
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["set-env", "BAD-NAME", "value"])

    assert excinfo.value.code == 1
    assert "Invalid environment variable name: BAD-NAME" in capsys.readouterr().err


def test_init_preserves_config_and_deploys_versioned_prompt(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "CUBICLE_HOME", tmp_path)
    config = tmp_path / "config.yaml"
    config.write_text("custom: existing\n")
    cli.main(["init"])
    cli.main(["init"])
    assert config.read_text() == "custom: existing\n"
    assert (tmp_path / "attempts").is_dir()
    assert not (tmp_path / "backlog").exists()
    prompts = list((tmp_path / "resources" / "orchestrator").glob("*/orchestrator.md"))
    assert len(prompts) == 1
    assert not (tmp_path / "resources" / "supervisor").exists()


def test_agy_mcp_registration_preserves_other_servers_and_rejects_conflict(monkeypatch, tmp_path):
    import json

    monkeypatch.setattr(cli, "CUBICLE_HOME", tmp_path / "home")
    path = tmp_path / "mcp_config.json"
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "other"}}}))
    cli.register_agy_mcp(path)
    data = json.loads(path.read_text())
    assert data["mcpServers"]["other"]["command"] == "other"
    assert data["mcpServers"]["cubicle"] == cli.mcp_config()
    data["mcpServers"]["cubicle"] = {"command": "different"}
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="different MCP server"):
        cli.register_agy_mcp(path)
    assert json.loads(path.read_text()) == data


def test_init_new_config_keeps_legacy_hook_mappings(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "CUBICLE_HOME", tmp_path)
    cli.main(["init"])
    config = cli.yaml.safe_load((tmp_path / "config.yaml").read_text())
    assert config["orchestrator"]["backend"] == "codex"
    assert config["orchestrator"]["agents"]["claude"]["model"] == "claude-sonnet-4-6"
    assert "supervisor" not in config
    assert "codex" in config["agents"]


@pytest.mark.parametrize(
    ("arguments", "backend", "prompt"),
    [
        (["claude"], "claude", None),
        (["agy", "Review this"], "agy", "Review this"),
        (["Review this"], None, "Review this"),
        (["--backend", "codex", "Review this"], "codex", "Review this"),
    ],
)
def test_orchestrate_agent_selection(monkeypatch, arguments, backend, prompt):
    from cubicle import orchestration

    captured = []
    monkeypatch.setattr(cli, "load_shared_env", lambda: {})
    monkeypatch.setattr(cli, "ensure_native_hooks", lambda: None)
    monkeypatch.setattr(orchestration, "launch", lambda *args: captured.append(args) or 0)
    cli.main(["orchestrate", *arguments])
    assert captured[0][2] == backend
    assert captured[0][5] == prompt


def test_orchestrate_rejects_conflicting_agents(monkeypatch):
    monkeypatch.setattr(cli, "load_shared_env", lambda: {})
    with pytest.raises(SystemExit):
        cli.main(["orchestrate", "claude", "--backend", "codex"])


def test_shared_env_is_private(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "CUBICLE_HOME", tmp_path)
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    cli.main(["set-env", "TEST_SECRET", "value"])
    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600
