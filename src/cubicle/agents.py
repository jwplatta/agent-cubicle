"""Agent contracts independent of task graphs, persistence, and model providers."""

from dataclasses import dataclass, field
import importlib
import json
import os
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class AgentConfig:
    backend: str
    model: str | None = None
    max_turns: int | None = None
    session_id: str | None = None
    max_seconds: int = 600
    reasoning_effort: str | None = None
    initial_session_id: str | None = None

    def __post_init__(self):
        if not self.backend.strip():
            raise ValueError("backend must be nonempty")
        for name in ("model", "session_id", "reasoning_effort", "initial_session_id"):
            value = getattr(self, name)
            if value is not None and not value.strip():
                raise ValueError(f"{name} must be nonempty when supplied")
        if self.initial_session_id is not None:
            import uuid

            if self.backend != "claude" or self.session_id:
                raise ValueError("initial_session_id is only supported for fresh Claude sessions")
            uuid.UUID(self.initial_session_id)
        if self.max_turns is not None and (
            isinstance(self.max_turns, bool)
            or not isinstance(self.max_turns, int)
            or self.max_turns < 1
        ):
            raise ValueError("max_turns must be a positive integer")
        if (
            isinstance(self.max_seconds, bool)
            or not isinstance(self.max_seconds, int)
            or self.max_seconds < 1
        ):
            raise ValueError("max_seconds must be a positive integer")


@dataclass(frozen=True)
class Assignment:
    objective: str
    workspace: str
    context: tuple[str, ...]
    outputs: tuple[str, ...]
    completion_criteria: tuple[str, ...]
    orchestrator_session: str
    config: AgentConfig
    comparison_case: str | None = None
    previous_attempt: str | None = None
    task_name: str | None = None
    category: str = "other"
    grading_dimensions: tuple[str, ...] | None = None
    artifact_files: tuple[str, ...] = ()
    rubric: dict | None = None
    review_of: str | None = None

    def __post_init__(self):
        for name in ("objective", "workspace", "orchestrator_session"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} must be nonempty")
        for name in ("outputs", "completion_criteria"):
            values = getattr(self, name)
            if not values or any(not value.strip() for value in values):
                raise ValueError(f"{name} must contain nonempty entries")
        if not Path(self.workspace).expanduser().is_dir():
            raise ValueError("workspace must be an existing directory")
        if self.task_name is not None and not self.task_name.strip():
            raise ValueError("task_name must be nonempty when supplied")
        for value in self.artifact_files:
            if not value or Path(value).is_absolute() or ".." in Path(value).parts:
                raise ValueError("Artifact files must be workspace-relative file paths")


@dataclass(frozen=True)
class AgentEvent:
    kind: str
    payload: dict[str, Any]
    source: str
    timestamp: str | None = None
    timestamp_provenance: str = "unavailable"


@dataclass(frozen=True)
class AgentResult:
    status: str
    final_response: str | None = None
    artifacts: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    usage: dict[str, Any] | None = None
    # Execution status is deliberately independent of an external evaluation.
    evaluation: dict[str, Any] | None = None


class AgentAdapter(Protocol):
    """Execution managers own persistence and lifecycle; adapters describe execution."""

    @property
    def capabilities(self) -> frozenset[str]: ...

    def command(self, prompt: str, config: AgentConfig) -> list[str]: ...


def adapter_for(backend: str) -> AgentAdapter:
    """CLI adapters by default; a configured factory can launch custom Python agents."""
    if backend in {"codex", "claude", "agy"}:
        return CLIAdapter(backend)
    module_name = os.environ.get("CUBICLE_AGENT_ADAPTER_MODULE")
    if not module_name:
        raise ValueError("Custom agents require CUBICLE_AGENT_ADAPTER_MODULE")
    return importlib.import_module(module_name).create_adapter(backend)


@dataclass(frozen=True)
class CLIAdapter:
    backend: str
    capabilities: frozenset[str] = field(init=False)

    def __post_init__(self):
        if self.backend not in {"codex", "claude", "agy"}:
            raise ValueError("Unsupported backend")
        capabilities = {"native_stream", "resume", "model_selection", "reasoning_effort"}
        if self.backend == "claude":
            capabilities.add("max_turns")
        object.__setattr__(self, "capabilities", frozenset(capabilities))

    def command(self, prompt: str, config: AgentConfig) -> list[str]:
        if config.backend != self.backend:
            raise ValueError("Adapter and configuration backends differ")
        from cubicle.worker_models import resolve

        config = resolve(config)
        if config.max_turns is not None and "max_turns" not in self.capabilities:
            raise ValueError("max_turns is currently supported only for Claude workers")
        if self.backend == "codex":
            args = [
                "codex",
                "exec",
                "--json",
                "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox",
            ]
            if config.model:
                args += ["--model", config.model]
            if config.reasoning_effort:
                args += ["-c", "model_reasoning_effort=" + json.dumps(config.reasoning_effort)]
            return args + (["resume", config.session_id, prompt] if config.session_id else [prompt])
        args = [self.backend, "-p", prompt, "--output-format", "stream-json"]
        if self.backend == "claude":
            args += ["--verbose", "--include-hook-events"]
        args += ["--dangerously-skip-permissions"]
        if config.model:
            args += ["--model", config.model]
        if config.reasoning_effort:
            args += ["--effort", config.reasoning_effort]
        if config.initial_session_id:
            args += ["--session-id", config.initial_session_id]
        if config.max_turns is not None:
            args += ["--max-turns", str(config.max_turns)]
        if config.session_id:
            args += [
                "--resume" if self.backend == "claude" else "--conversation",
                config.session_id,
            ]
        return args
