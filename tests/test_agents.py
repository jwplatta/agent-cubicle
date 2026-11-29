import pytest

from cubicle.agents import AgentConfig, Assignment, CLIAdapter


def test_assignment_requires_bounded_outputs_and_criteria(tmp_path):
    fields = dict(
        objective="Inspect data",
        workspace=str(tmp_path),
        context=(),
        outputs=("report",),
        completion_criteria=("cite evidence",),
        orchestrator_session="supervisor-1",
        config=AgentConfig("custom"),
    )
    assignment = Assignment(**fields)
    assert assignment.config.session_id is None
    with pytest.raises(ValueError, match="completion_criteria"):
        Assignment(**{**fields, "completion_criteria": ()})


@pytest.mark.parametrize("backend", ["codex", "claude", "agy"])
def test_cli_adapter_selects_model_and_resumes_only_when_requested(backend):
    adapter = CLIAdapter(backend)
    selected = {"codex": "gpt-6.1-terra", "claude": "claude-sonnet-4-6", "agy": "gemini-4-carbon"}[
        backend
    ]
    fresh = adapter.command("task", AgentConfig(backend, model=selected))
    resumed = adapter.command("task", AgentConfig(backend, session_id="existing"))
    assert fresh[fresh.index("--model") + 1] == selected
    assert "existing" in resumed
    assert "existing" not in fresh
    if backend != "claude":
        with pytest.raises(ValueError, match="max_turns"):
            adapter.command("task", AgentConfig(backend, max_turns=2))


@pytest.mark.parametrize("limit", [True, 0, -1, 1.5])
def test_config_rejects_invalid_limits(limit):
    with pytest.raises(ValueError, match="positive integer"):
        AgentConfig("claude", max_turns=limit)


def test_adapter_rejects_backend_mismatch():
    with pytest.raises(ValueError, match="backends differ"):
        CLIAdapter("codex").command("task", AgentConfig("claude"))
