import pytest

from cubicle.agents import AgentConfig, CLIAdapter
from cubicle.worker_models import resolve


@pytest.mark.parametrize(
    "backend,model",
    [("claude", "claude-sonnet-4-6"), ("agy", "gemini-4-carbon"), ("codex", "gpt-6.1-terra")],
)
def test_user_defaults_are_explicit_low_effort(backend, model):
    config = resolve(AgentConfig(backend))
    assert config.model == model
    assert config.reasoning_effort == "low"
    args = CLIAdapter(backend).command("task", config)
    assert args[args.index("--model") + 1] == model
    if backend == "codex":
        assert 'model_reasoning_effort="low"' in args
    else:
        assert args[args.index("--effort") + 1] == "low"


def test_alias_is_pinned_and_explicit_effort_is_honored():
    config = resolve(AgentConfig("claude", model="opus", reasoning_effort="high"))
    assert config.model == "claude-opus-4-6"
    assert config.reasoning_effort == "high"
    config = resolve(AgentConfig("agy", model="argon", reasoning_effort="medium"))
    assert config.model == "gemini-4-argon"
    assert config.reasoning_effort == "medium"


def test_rejects_model_from_wrong_backend_and_unsupported_effort():
    with pytest.raises(ValueError, match="not approved"):
        resolve(AgentConfig("codex", model="claude-sonnet-4-6"))
    with pytest.raises(ValueError, match="not supported"):
        resolve(AgentConfig("claude", reasoning_effort="ultra"))
    with pytest.raises(ValueError, match="not supported"):
        resolve(AgentConfig("claude", model="haiku", reasoning_effort="low"))


def test_haiku_does_not_receive_unsupported_effort_flag():
    config = resolve(AgentConfig("claude", model="haiku"))
    args = CLIAdapter("claude").command("task", config)
    assert config.reasoning_effort is None
    assert "--effort" not in args


def test_long_context_models_require_explicit_selection():
    assert "[1m]" not in resolve(AgentConfig("claude")).model
    config = resolve(AgentConfig("claude", model="sonnet[1m]"))
    assert config.model == "claude-sonnet-4-6[1m]"
