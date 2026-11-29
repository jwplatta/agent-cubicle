"""Initialize Cubicle's local workspace and deploy versioned resources."""

import hashlib
from pathlib import Path

import yaml

RESOURCE_DIR = Path(__file__).parent / "resources"
DIRECTORIES = ("logs", "sessions", "attempts", "orchestrators", "artifacts", "resources")


def initialize(home: Path) -> Path:
    """Create missing resources without changing existing user configuration."""
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in DIRECTORIES:
        (home / name).mkdir(exist_ok=True, mode=0o700)
    config = home / "config.yaml"
    if not config.exists():
        try:
            with config.open("x") as stream:
                defaults = yaml.safe_load((RESOURCE_DIR.parent / "default_config.yaml").read_text())
                defaults["orchestrator"] = {
                    "backend": "codex",
                    "model": "gpt-6.1-terra",
                    "reasoning_effort": "low",
                }
                yaml.safe_dump(defaults, stream, sort_keys=False)
        except FileExistsError:
            pass

    return orchestrator_prompt(home)


def orchestrator_prompt(home: Path) -> Path:
    """Deploy the canonical agents/ prompt, or its bundled installed-wheel copy."""
    source = RESOURCE_DIR.parent.parent.parent / "agents" / "orchestrator.md"
    if not source.is_file():
        source = RESOURCE_DIR / "orchestrator.md"
    content = source.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    target = home / "resources" / "orchestrator" / digest / "orchestrator.md"
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.exists():
        if target.read_bytes() != content:
            raise ValueError("Deployed orchestrator prompt differs from its content hash")
    else:
        try:
            with target.open("xb") as stream:
                stream.write(content)
        except FileExistsError:
            if target.read_bytes() != content:
                raise ValueError("Deployed orchestrator prompt differs from its content hash")
    return target


def refresh_hook_helpers(home: Path):
    """Refresh shared routing helpers without changing native CLI hook registration."""
    hooks = home / "hooks"
    hooks.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in (
        "hook_events.py",
        "session_context.py",
        "redaction.py",
        "hook_errors.py",
        "codex_hook.py",
        "claude_hook.py",
        "agy_hook.py",
    ):
        content = (RESOURCE_DIR.parent / name).read_bytes()
        target = hooks / name
        if target.exists() and target.read_bytes() == content:
            continue
        import tempfile
        import os

        fd, temporary = tempfile.mkstemp(dir=hooks, prefix="routing-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
