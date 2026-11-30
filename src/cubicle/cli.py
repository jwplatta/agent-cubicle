import argparse
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

import yaml
import tomlkit
from dotenv import dotenv_values

from cubicle import bootstrap
from cubicle.session_context import IDENTITY_KEYS

# Define the root of the cubicle installation
PACKAGE_ROOT = Path(__file__).parent
CUBICLE_HOME = Path(os.environ.get("CUBICLE_HOME", Path.home() / ".cubicle"))
HOOKS_INSTALL_DIR = CUBICLE_HOME / "hooks"
CUBICLE_CONFIG = CUBICLE_HOME / "config.yaml"
ENV_FILE = CUBICLE_HOME / ".env"
DEFAULT_CONFIG = PACKAGE_ROOT / "default_config.yaml"
LLM_WRAPPERS = {
    "claude": "claude",
    "agy": "agy",
    "codex": "codex",
}
ENV_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def die(message):
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def ensure_cubicle_home():
    CUBICLE_HOME.mkdir(parents=True, exist_ok=True)


def validate_env_name(name):
    if not ENV_VAR_NAME_RE.match(name):
        die(f"Invalid environment variable name: {name}")


def load_shared_env():
    if not ENV_FILE.exists():
        return {}

    loaded = dotenv_values(ENV_FILE)
    return {key: value if value is not None else "" for key, value in loaded.items()}


def write_shared_env(env_vars):
    ensure_cubicle_home()
    fd, temporary = tempfile.mkstemp(prefix=".env-", dir=ENV_FILE.parent)
    try:
        with os.fdopen(fd, "w") as f:
            for key, value in env_vars.items():
                encoded = json.dumps(value)
                f.write(f"{key}={encoded}\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, ENV_FILE)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def set_env_var(name, value):
    validate_env_name(name)
    env_vars = load_shared_env()
    env_vars[name] = value
    write_shared_env(env_vars)
    print(f"Set {name} in {ENV_FILE}")


def unset_env_var(name):
    validate_env_name(name)
    env_vars = load_shared_env()
    if name in env_vars:
        del env_vars[name]
        write_shared_env(env_vars)
        print(f"Removed {name} from {ENV_FILE}")


def list_env_vars():
    env_vars = load_shared_env()
    for name, value in env_vars.items():
        print(f"{name}={value}")


def launch_agent(agent, argv, *, supervised=False):
    executable = shutil.which(agent)
    if executable is None:
        die(f"Could not find '{agent}' on PATH")

    env = os.environ.copy()
    env.update(load_shared_env())
    for name in IDENTITY_KEYS:
        env.pop(name, None)
    for name in (*IDENTITY_KEYS, "CUBICLE_PYTHON", "CUBICLE_HOME"):
        if name in os.environ:
            env[name] = os.environ[name]
    if os.environ.get("CUBICLE_AGENT_ROLE") in {"orchestrator", "worker"}:
        # Explicit per-session settings (e.g. an isolated demo DB) must not be
        # overwritten by the user's shared .env when the native CLI is exec'd.
        for name in (
            "CUBICLE_DATABASE_URL",
            "MLFLOW_TRACKING_URI",
            "CUBICLE_MLFLOW_EXPERIMENT",
            "CUBICLE_WORKER_MODELS",
            "CUBICLE_EVALUATION_CONFIG",
        ):
            if name in os.environ:
                env[name] = os.environ[name]
    env["CUBICLE_LLM_FAMILY"] = agent
    if supervised:
        from cubicle.orchestrator_lifecycle import wait_for_cli

        return wait_for_cli(executable, argv, env)
    os.execvpe(executable, [agent, *argv], env)


def mcp_config():
    return {
        "command": sys.executable,
        "args": ["-m", "cubicle.cli", "mcp", "--enable-workers"],
        "env": {"CUBICLE_HOME": str(os.environ.get("CUBICLE_HOME", CUBICLE_HOME))},
    }


def register_agy_mcp(path):
    """Register Cubicle without overwriting unrelated MCP servers or a conflicting name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        content = path.read_text() if path.exists() else ""
        data = json.loads(content) if content.strip() else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid Antigravity MCP configuration: {path}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
        raise ValueError("Invalid Antigravity MCP server map")
    servers = data.setdefault("mcpServers", {})
    desired = mcp_config()
    if "cubicle" in servers:
        existing = servers["cubicle"]
        try:
            equivalent = (
                isinstance(existing, dict)
                and existing.get("args") == desired["args"]
                and existing.get("env") == desired["env"]
                and os.path.samefile(existing.get("command", ""), desired["command"])
            )
        except OSError:
            equivalent = False
        if not equivalent:
            raise ValueError("Antigravity already has a different MCP server named cubicle")
        return
    servers["cubicle"] = desired
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".cubicle-mcp-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def ensure_copy(source, target):
    source = Path(source).absolute()
    target = Path(target).absolute()

    if not source.exists():
        die(f"Source path does not exist: {source}")

    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    # Ensure it's executable
    if source.suffix == ".py" or source.suffix == ".sh":
        target.chmod(target.stat().st_mode | 0o111)


AGY_HOOKS_JSON = Path.home() / ".gemini" / "config" / "hooks.json"
AGY_HOOK_NAME = "cubicle-telemetry"


def write_agy_hooks_json(hook_script, events):
    hooks_path = AGY_HOOKS_JSON
    hooks_path.parent.mkdir(parents=True, exist_ok=True)

    if hooks_path.exists():
        with open(hooks_path) as f:
            try:
                data = json.load(f)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Invalid JSON settings; refusing to overwrite {hooks_path}"
                ) from exc
    else:
        data = {}

    tool_events = {"PreToolUse", "PostToolUse"}
    entry = {}
    for event in events:
        hook = {
            "type": "command",
            "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(hook_script))} {shlex.quote(event)}",
        }
        if event in tool_events:
            entry[event] = [{"matcher": "*", "hooks": [hook]}]
        else:
            entry[event] = [hook]

    data[AGY_HOOK_NAME] = entry

    with open(hooks_path, "w") as f:
        json.dump(data, f, indent=2)
    print(f"Wrote agy hooks.json to {hooks_path}")


def remove_agy_hooks_json():
    hooks_path = AGY_HOOKS_JSON
    if not hooks_path.exists():
        return

    with open(hooks_path) as f:
        try:
            data = json.load(f)
        except json.JSONDecodeError:
            return

    if AGY_HOOK_NAME in data:
        del data[AGY_HOOK_NAME]
        with open(hooks_path, "w") as f:
            json.dump(data, f, indent=2)
        print(f"Removed {AGY_HOOK_NAME} from {hooks_path}")


def get_agent_home(agent):
    homes = {
        "claude": Path.home() / ".claude",
        "codex": Path.home() / ".codex",
        "agy": Path.home() / ".gemini" / "antigravity-cli",
        "copilot": Path.home() / ".copilot",
    }
    if agent not in homes:
        die(f"Unknown agent: {agent}")
    return homes[agent]


def validate_config(cfg):
    known_events = set(cfg.get("events", []))
    if not known_events:
        die("config.yaml is missing the top-level 'events' list")
    errors = []
    for agent, agent_cfg in cfg.get("agents", {}).items():
        for native, canonical in agent_cfg.get("event_mapping", {}).items():
            if canonical not in known_events:
                errors.append(
                    f"  [{agent}] {native} -> '{canonical}' is not a defined cubicle event"
                )
    if errors:
        die("Invalid event mappings in config.yaml:\n" + "\n".join(errors))


def load_config():
    with open(CUBICLE_CONFIG) as f:
        cfg = yaml.safe_load(f)
    validate_config(cfg)
    return cfg


def update_json_settings(agent, settings_path, hook_script, events):
    if not settings_path.exists():
        settings = {}
    else:
        with open(settings_path, "r") as f:
            try:
                settings = json.load(f)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Invalid JSON settings; refusing to overwrite {settings_path}"
                ) from exc

    # Agent-specific global enablement
    if agent == "agy":
        if "hooksConfig" not in settings:
            settings["hooksConfig"] = {}
        settings["hooksConfig"]["enabled"] = True
    elif agent == "claude":
        settings.setdefault("disableAllHooks", False)
        if settings["disableAllHooks"]:
            print(
                "Claude hooks are disabled in existing settings; enable them to capture events.",
                file=sys.stderr,
            )

    if "hooks" not in settings:
        settings["hooks"] = {}

    hooks_obj = settings["hooks"]

    # Ensure hooks_obj is a dict and remove legacy/invalid 'enabled' key
    if not isinstance(hooks_obj, dict):
        settings["hooks"] = {}
        hooks_obj = settings["hooks"]

    if "enabled" in hooks_obj:
        del hooks_obj["enabled"]

    for event in events:
        if event not in hooks_obj:
            hooks_obj[event] = []

        # Check if already registered
        matcher_found = False
        for entry in hooks_obj[event]:
            if entry.get("matcher") == "*":
                matcher_found = True
                if "hooks" not in entry:
                    entry["hooks"] = []

                # Remove any existing cubicle-telemetry hooks (by name or by path) to avoid duplicates
                entry["hooks"] = [
                    h
                    for h in entry["hooks"]
                    if h.get("name") != "cubicle-telemetry"
                    and str(hook_script) not in h.get("command", "")
                ]

                entry["hooks"].append(
                    {
                        "name": "cubicle-telemetry",
                        "type": "command",
                        "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(hook_script))}",
                        "description": "Cubicle unified agent telemetry",
                    }
                )
                break

        if not matcher_found:
            hooks_obj[event].append(
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "name": "cubicle-telemetry",
                            "type": "command",
                            "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(hook_script))}",
                            "description": "Cubicle unified agent telemetry",
                        }
                    ],
                }
            )

    with open(settings_path, "w") as f:
        json.dump(settings, f, indent=2)


def update_codex_toml(config_path, hook_script, events):
    document = tomlkit.parse(config_path.read_text() if config_path.exists() else "")
    _remove_codex_hooks(document)
    features = document.setdefault("features", tomlkit.table())
    features.setdefault("hooks", True)
    if not features["hooks"]:
        print(
            "Codex hooks are disabled in existing settings; enable them to capture events.",
            file=sys.stderr,
        )
    hooks = document.setdefault("hooks", tomlkit.table())
    for event in events:
        groups = hooks.setdefault(event, tomlkit.aot())
        group = tomlkit.table()
        group["matcher"] = "*"
        item = tomlkit.table()
        item.update(
            {
                "name": "cubicle-telemetry",
                "type": "command",
                "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(hook_script))}",
                "description": "Cubicle unified agent telemetry",
            }
        )
        group["hooks"] = tomlkit.aot()
        group["hooks"].append(item)
        groups.append(group)
    config_path.write_text(tomlkit.dumps(document))


def _remove_codex_hooks(document):
    hooks = document.get("hooks", {})
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        for index in reversed(range(len(groups))):
            group = groups[index]
            entries = group.get("hooks", [])
            if not isinstance(entries, list):
                continue
            removed = False
            for entry in reversed(range(len(entries))):
                if entries[entry].get("name") == "cubicle-telemetry":
                    del entries[entry]
                    removed = True
            if removed and not entries:
                del groups[index]
        if not groups:
            del hooks[event]


def remove_json_settings(settings_path, hook_script):
    if not settings_path.exists():
        return

    with open(settings_path, "r") as f:
        try:
            settings = json.load(f)
        except json.JSONDecodeError:
            return

    if "hooks" not in settings:
        return

    hooks_config = settings["hooks"]
    if not isinstance(hooks_config, dict):
        return

    modified = False
    for event in list(hooks_config.keys()):
        if event == "enabled" or event == "disabled":
            continue

        if not isinstance(hooks_config[event], list):
            continue

        new_matcher_groups = []
        for entry in hooks_config[event]:
            if "hooks" in entry:
                # Filter out the cubicle-telemetry hook
                new_hooks = [
                    h for h in entry.get("hooks", []) if h.get("name") != "cubicle-telemetry"
                ]
                if len(new_hooks) != len(entry.get("hooks", [])):
                    modified = True
                entry["hooks"] = new_hooks

            # Only keep the matcher group if it still has hooks
            if entry.get("hooks"):
                new_matcher_groups.append(entry)
            else:
                modified = True

        hooks_config[event] = new_matcher_groups

        # Remove the event entirely if no matcher groups left
        if not hooks_config[event]:
            del hooks_config[event]
            modified = True

    if modified:
        with open(settings_path, "w") as f:
            json.dump(settings, f, indent=2)
        print(f"Unregistered hooks from {settings_path}")


def remove_codex_toml(config_path, hook_script):
    if not config_path.exists():
        return

    content = config_path.read_text()
    document = tomlkit.parse(content)
    _remove_codex_hooks(document)
    result = tomlkit.dumps(document)
    if result != content:
        config_path.write_text(result)
        print(f"Unregistered hooks from {config_path}")


AGENT_HOOKS = {
    "claude": "claude_hook.py",
    "codex": "codex_hook.py",
    "agy": "agy_hook.py",
    "copilot": "claude_hook.py",  # copilot uses same model-resolution pattern as claude
}


def _ensure_resources():
    HOOKS_INSTALL_DIR.mkdir(parents=True, exist_ok=True)

    for hook_file in set(AGENT_HOOKS.values()):
        ensure_copy(PACKAGE_ROOT / hook_file, HOOKS_INSTALL_DIR / hook_file)
    ensure_copy(PACKAGE_ROOT / "hook_errors.py", HOOKS_INSTALL_DIR / "hook_errors.py")
    ensure_copy(PACKAGE_ROOT / "hook_events.py", HOOKS_INSTALL_DIR / "hook_events.py")
    ensure_copy(PACKAGE_ROOT / "session_context.py", HOOKS_INSTALL_DIR / "session_context.py")
    ensure_copy(PACKAGE_ROOT / "redaction.py", HOOKS_INSTALL_DIR / "redaction.py")
    if not CUBICLE_CONFIG.exists():
        shutil.copy2(DEFAULT_CONFIG, CUBICLE_CONFIG)
        print(f"Initialized event config at {CUBICLE_CONFIG}")
    else:
        print(f"Preserved existing config at {CUBICLE_CONFIG}")


def init_hooks(agent=None):
    if agent is None:
        for backend in ("claude", "codex", "agy"):
            init_hooks(backend)
        (CUBICLE_HOME / ".native-hooks-installed").touch()
        return
    _ensure_resources()

    if agent:
        hook_script = HOOKS_INSTALL_DIR / AGENT_HOOKS[agent]
        home_dir = get_agent_home(agent)
        if agent != "agy":
            home_dir.mkdir(parents=True, exist_ok=True)
        cfg = load_config()
        events = list(cfg["agents"][agent]["event_mapping"].keys())
        for event in {"agy": ["SessionStart"], "codex": ["Interrupt"]}.get(agent, []):
            if event not in events:
                events.append(event)

        if agent == "agy":
            write_agy_hooks_json(hook_script, events)
        elif agent == "claude":
            update_json_settings(agent, home_dir / "settings.json", hook_script, events)
        elif agent == "codex":
            update_codex_toml(home_dir / "config.toml", hook_script, events)
        elif agent == "copilot":
            update_json_settings(agent, home_dir / "settings.json", hook_script, events)

        print(f"Hooks registered for {agent} pointing to {hook_script}")


def ensure_native_hooks():
    """Register hooks once for installs that did not run the setup command."""
    if not (CUBICLE_HOME / ".native-hooks-installed").exists():
        init_hooks()


def del_hooks(agent):
    home_dir = get_agent_home(agent)
    hook_script = HOOKS_INSTALL_DIR / AGENT_HOOKS[agent]

    # Unregister from settings
    if agent == "agy":
        remove_agy_hooks_json()
    elif agent == "claude":
        remove_json_settings(home_dir / "settings.json", hook_script)
    elif agent == "codex":
        remove_codex_toml(home_dir / "config.toml", hook_script)
    elif agent == "copilot":
        remove_json_settings(home_dir / "settings.json", hook_script)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]

    if argv and argv[0] in LLM_WRAPPERS:
        launch_agent(argv[0], argv[1:])
        return

    parser = argparse.ArgumentParser(
        description="Cubicle: A management tool for shared AI agent resources and telemetry.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Register hooks for a specific agent
  cubicle init-hooks --agent agy

  # Remove hooks from an agent
  cubicle del-hooks --agent claude

  # Launch an agent through Cubicle and tag the process tree for telemetry
  cubicle claude --help
  cubicle agy
  cubicle codex exec "fix the failing test"
        """,
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    subparsers.add_parser("init", help="Initialize the local Cubicle workspace")
    orchestrate_parser = subparsers.add_parser(
        "orchestrate", help="Start the defined Cubicle orchestrator"
    )
    orchestrate_parser.add_argument("--backend", choices=list(LLM_WRAPPERS))
    orchestrate_parser.add_argument("--model")
    orchestrate_parser.add_argument("--effort")
    orchestrate_parser.add_argument(
        "agent_or_prompt", nargs="?", help="Agent (codex, claude, agy) or initial request"
    )
    orchestrate_parser.add_argument("prompt", nargs="?", help="Optional initial user request")

    subparsers.add_parser("db-init", help="Initialize the Cubicle database schema")
    mcp_parser = subparsers.add_parser("mcp", help="Run the Cubicle MCP server")
    mcp_parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    mcp_parser.add_argument(
        "--enable-workers", action="store_true", help="Allow host worker launches"
    )
    mcp_parser.add_argument(
        "--orchestrator-mode",
        action="store_true",
        help="Expose worker management tools without graph or LLM-judge tools",
    )

    # Init hooks command
    init_parser = subparsers.add_parser(
        "init-hooks",
        help="Initialize stable resources and register hooks",
        description="Ensures the ~/.cubicle hub is ready and registers absolute hook paths in agent settings.",
    )
    init_parser.add_argument(
        "--agent",
        choices=["claude", "agy", "codex", "copilot"],
        help="The AI agent family to register (claude, agy, codex, or copilot)",
    )

    # Del hooks command
    del_parser = subparsers.add_parser(
        "del-hooks",
        help="Unregister hooks from an agent",
        description="Removes the Cubicle telemetry hook entries from the specified agent's user settings.",
    )
    del_parser.add_argument(
        "--agent",
        required=True,
        choices=["claude", "agy", "codex", "copilot"],
        help="The AI agent family to unregister",
    )

    set_env_parser = subparsers.add_parser(
        "set-env",
        help="Set a shared env var for Cubicle-launched agents",
        description="Stores NAME=VALUE in ~/.cubicle/.env for Cubicle wrapper launches.",
    )
    set_env_parser.add_argument("name", help="Environment variable name")
    set_env_parser.add_argument("value", help="Environment variable value")

    unset_env_parser = subparsers.add_parser(
        "unset-env",
        help="Remove a shared env var",
        description="Removes NAME from ~/.cubicle/.env if present.",
    )
    unset_env_parser.add_argument("name", help="Environment variable name")

    subparsers.add_parser(
        "list-env",
        help="List shared env vars",
        description="Prints env vars stored in ~/.cubicle/.env.",
    )

    # Help command
    subparsers.add_parser("help", help="Show this help message")
    subparsers.add_parser("worker-models", help="List approved worker models and thinking efforts")
    subparsers.add_parser("evaluation-config", help="List task categories and grading dimensions")

    attempt_parser = subparsers.add_parser(
        "attempt", help="Delegate and inspect bounded assignments"
    )
    attempt_commands = attempt_parser.add_subparsers(dest="operation", required=True)
    submit_parser = attempt_commands.add_parser("delegate", help="Launch an assignment JSON file")
    submit_parser.add_argument("assignment", type=Path)
    review_parser = attempt_commands.add_parser(
        "review", help="Launch a reviewer of frozen evidence"
    )
    review_parser.add_argument("attempt_id")
    review_parser.add_argument("--backend", default="claude")
    review_parser.add_argument("--model")
    review_parser.add_argument("--effort")
    import_parser = attempt_commands.add_parser(
        "import-review", help="Import captured reviewer scores"
    )
    import_parser.add_argument("attempt_id")
    import_parser.add_argument("review_id")
    grade_parser = attempt_commands.add_parser("grade", help="Record an attributed task assessment")
    grade_parser.add_argument("attempt_id")
    for field in ("name", "value", "evaluator", "rubric-version", "rationale"):
        grade_parser.add_argument("--" + field, required=True)
    grade_parser.add_argument("--evidence", required=True, action="append")
    grade_parser.add_argument("--source", default="HUMAN", choices=["HUMAN", "CODE", "LLM_JUDGE"])
    for operation in ("get", "events", "export", "cancel"):
        command_parser = attempt_commands.add_parser(operation)
        command_parser.add_argument("attempt_id")
        if operation == "events":
            command_parser.add_argument("--offset", type=int, default=0)

    for agent in LLM_WRAPPERS:
        subparsers.add_parser(
            agent,
            add_help=False,
            help=f"Launch the upstream {agent} CLI with CUBICLE_LLM_FAMILY={agent}",
            description=f"Execs the upstream {agent} CLI and forwards all trailing arguments verbatim.",
        )

    args = parser.parse_args(argv)

    if args.command == "init":
        try:
            resource = bootstrap.initialize(CUBICLE_HOME)
        except (OSError, ValueError) as exc:
            die(str(exc))
        print(f"Cubicle initialized at {CUBICLE_HOME} (orchestrator prompt: {resource})")
    elif args.command == "orchestrate":
        from cubicle import orchestration

        positional_agent = args.agent_or_prompt if args.agent_or_prompt in LLM_WRAPPERS else None
        if positional_agent and args.backend and positional_agent != args.backend:
            die("Positional agent conflicts with --backend")
        if args.prompt and not positional_agent:
            die("Specify an agent before the initial request")
        initial_message = args.prompt if positional_agent else args.agent_or_prompt
        for name, value in load_shared_env().items():
            os.environ.setdefault(name, value)
        try:
            ensure_native_hooks()
            code = orchestration.launch(
                Path(os.environ.get("CUBICLE_HOME", CUBICLE_HOME)),
                lambda agent, argv: launch_agent(agent, argv, supervised=True),
                positional_agent or args.backend,
                args.model,
                args.effort,
                initial_message,
            )
            if code:
                raise SystemExit(128 - code if code < 0 else code)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            die(str(exc))
    elif args.command == "worker-models":
        from cubicle.worker_models import catalog

        print(yaml.safe_dump(catalog(), sort_keys=False))
    elif args.command == "evaluation-config":
        from cubicle.rubrics import catalog

        print(yaml.safe_dump(catalog(), sort_keys=False))
    elif args.command == "attempt":
        from cubicle import delegation, evaluation, reviews, store, telemetry

        for name, value in load_shared_env().items():
            os.environ.setdefault(name, value)
        engine = store.engine_from_env()
        home = Path(os.environ.get("CUBICLE_HOME", CUBICLE_HOME))
        if args.operation == "delegate":
            assignment = delegation.assignment_from_dict(json.loads(args.assignment.read_text()))
            result = delegation.delegate(engine, home, assignment)
        elif args.operation == "get":
            result = delegation.reconcile(engine, home, args.attempt_id)
            result["grading"] = evaluation.grading_status(result)
        elif args.operation == "review":
            result = reviews.start(
                engine, home, args.attempt_id, args.backend, args.model, args.effort
            )
        elif args.operation == "import-review":
            result = reviews.import_assessments(engine, home, args.attempt_id, args.review_id)
        elif args.operation == "grade":
            result = evaluation.record(
                engine,
                args.attempt_id,
                args.name,
                json.loads(args.value),
                args.evaluator,
                args.rubric_version,
                args.rationale,
                args.evidence,
                args.source,
            )
        elif args.operation == "events":
            delegation.inspect_attempt(engine, args.attempt_id)
            result = delegation.events(home, args.attempt_id, args.offset)
        elif args.operation == "cancel":
            result = delegation.cancel(engine, args.attempt_id)
        else:
            result = telemetry.export_attempt(engine, home, args.attempt_id)
        print(json.dumps(result, indent=2))
    elif args.command == "db-init":
        from cubicle.store import engine_from_env, initialize_database

        for name, value in load_shared_env().items():
            os.environ.setdefault(name, value)
        try:
            initialize_database(engine_from_env())
        except (OSError, ValueError) as exc:
            die(str(exc))
        print("Cubicle database initialized")
        from cubicle.collector import collect_pending

        failures = collect_pending(CUBICLE_HOME)
        if failures:
            print(f"Failed to replay {failures} hook events", file=sys.stderr)
    elif args.command == "mcp":
        for name, value in load_shared_env().items():
            os.environ.setdefault(name, value)
        if args.enable_workers:
            os.environ["CUBICLE_ENABLE_WORKERS"] = "1"
        from cubicle.collector import collect_pending

        collect_pending(Path(os.environ.get("CUBICLE_HOME", CUBICLE_HOME)))
        from cubicle.mcp_server import mcp

        if args.orchestrator_mode or os.environ.get("CUBICLE_AGENT_ROLE") == "orchestrator":
            import asyncio
            from cubicle.mcp_server import configure_orchestrator_tools

            os.environ["CUBICLE_ORCHESTRATOR_MODE"] = "1"
            asyncio.run(configure_orchestrator_tools())
        mcp.run(transport=args.transport)
    elif args.command == "set-env":
        set_env_var(args.name, args.value)
    elif args.command == "unset-env":
        unset_env_var(args.name)
    elif args.command == "list-env":
        list_env_vars()
    elif args.command == "init-hooks":
        init_hooks(agent=args.agent)
    elif args.command == "del-hooks":
        del_hooks(args.agent)
    elif args.command == "help":
        parser.print_help()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
