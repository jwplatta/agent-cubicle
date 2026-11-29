from cubicle.telemetry import model_identity


def test_reported_model_takes_precedence_without_overwriting_request():
    tags, name = model_identity({"backend": "claude", "model": "opus"},
                                 {"observed_model": "claude-opus-4-6"})
    assert tags["cubicle.requested_model"] == "opus"
    assert tags["cubicle.observed_model"] == "claude-opus-4-6"
    assert tags["cubicle.model_source"] == "reported"
    assert name == "claude / claude-opus-4-6 (reported)"


def test_cli_default_is_unknown_when_not_reported():
    tags, name = model_identity({"backend": "codex", "model": None}, {})
    assert tags["cubicle.requested_model"] == tags["cubicle.observed_model"] == "unknown"
    assert tags["cubicle.model_source"] == "unknown"
    assert name == "codex / unknown (unknown)"


def test_requested_model_is_not_reported_as_observed():
    tags, name = model_identity({"backend": "codex", "model": "chosen-model"}, {})
    assert tags["cubicle.observed_model"] == "unknown"
    assert tags["cubicle.model_source"] == "requested"
    assert name == "codex / chosen-model (requested)"
