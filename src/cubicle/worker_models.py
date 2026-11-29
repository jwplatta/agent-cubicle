"""Resolve approved model/effort settings before persisting a worker assignment."""

from dataclasses import replace
import os
from pathlib import Path

import yaml


def catalog():
    path = Path(
        os.environ.get("CUBICLE_WORKER_MODELS", Path(__file__).with_name("worker_models.yaml"))
    )
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("Worker model catalog must be a mapping")
    return data


def resolve(config):
    if config.backend not in {"codex", "claude", "agy"}:
        return config  # Custom adapters own their provider/model policy.
    backend = catalog()[config.backend]
    requested = config.model or backend["default_model"]
    model = backend.get("aliases", {}).get(requested, requested)
    if model not in backend["models"]:
        allowed = ", ".join(backend["models"])
        raise ValueError(
            f"Model {requested!r} is not approved for {config.backend}. Allowed: {allowed}"
        )
    settings = backend["models"][model]
    effort = (
        config.reasoning_effort
        if config.reasoning_effort is not None
        else (settings["default_effort"])
    )
    if effort is not None and effort not in settings["efforts"]:
        raise ValueError(
            f"Effort {effort!r} is not supported for {model}; "
            f"allowed: {settings['efforts'] or 'no effort setting'}"
        )
    return replace(config, model=model, reasoning_effort=effort)
