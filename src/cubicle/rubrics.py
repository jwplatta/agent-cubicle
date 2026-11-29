"""Small configurable task vocabulary and immutable per-assignment rubrics."""

from copy import deepcopy
from dataclasses import replace
import math
import os
from pathlib import Path

import yaml


def catalog():
    path = Path(
        os.environ.get(
            "CUBICLE_EVALUATION_CONFIG", Path(__file__).with_name("evaluation_config.yaml")
        )
    )
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or not data.get("version"):
        raise ValueError("Evaluation configuration requires a version")
    return data


def prepare(assignment):
    config = catalog()
    category = assignment.category.strip().lower().replace("-", "_").replace(" ", "_")
    category = config.get("category_aliases", {}).get(category, category)
    if category not in config["categories"]:
        raise ValueError(f"Unknown task category {category!r}; allowed: {config['categories']}")
    names = (
        config["default_dimensions"]
        if assignment.grading_dimensions is None
        else (assignment.grading_dimensions)
    )
    if len(names) != len(set(names)):
        raise ValueError("Grading dimensions must be unique")
    dimensions = {}
    for name in names:
        if name not in config["dimensions"]:
            raise ValueError(f"Unknown grading dimension: {name}")
        spec = deepcopy(config["dimensions"][name])
        if not spec.get("description") or spec.get("value_type") not in {
            "boolean",
            "integer",
            "number",
            "string",
        }:
            raise ValueError(f"Invalid grading definition: {name}")
        dimensions[name] = spec
    rubric = {"version": str(config["version"]), "dimensions": dimensions}
    return replace(
        assignment,
        task_name=assignment.task_name or assignment.objective.splitlines()[0][:120],
        category=category,
        grading_dimensions=tuple(names),
        rubric=rubric,
    )


def validate_value(spec, value):
    kind = spec["value_type"]
    valid = {
        "boolean": isinstance(value, bool),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
        "string": isinstance(value, str),
    }[kind]
    if not valid or isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"Assessment value must have type {kind}")
    if kind in {"integer", "number"}:
        if "min" in spec and value < spec["min"] or "max" in spec and value > spec["max"]:
            raise ValueError("Assessment value is outside rubric bounds")
    if "choices" in spec and value not in spec["choices"]:
        raise ValueError("Assessment value is not an allowed choice")
