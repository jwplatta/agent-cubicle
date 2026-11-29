"""Explicit task evaluations, independent of worker completion claims."""

import json
import math
import subprocess
import time
import uuid

from sqlalchemy.orm import Session

from cubicle import delegation, redaction, rubrics, store


def _assessment(
    assignment,
    name,
    value,
    evaluator,
    rubric_version,
    rationale,
    evidence,
    source_type,
    kind="dimension",
):
    if not all(
        isinstance(item, str) and item.strip()
        for item in (name, evaluator, rubric_version, rationale)
    ):
        raise ValueError("Evaluation requires a name, evaluator, rubric version, and rationale")
    if source_type not in {"HUMAN", "CODE", "LLM_JUDGE"}:
        raise ValueError("Unsupported evaluation source")
    if (
        not isinstance(evidence, (list, tuple))
        or not evidence
        or not all(isinstance(item, str) and item.strip() for item in evidence)
    ):
        raise ValueError("Evaluation requires evidence references")
    if not isinstance(value, (bool, str, float, int)):
        raise ValueError("Evaluation value must be a boolean, string, or number")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Evaluation value must be finite")
    rubric = assignment.get("rubric")
    definition = None
    if rubric is not None and kind == "dimension":
        if name not in rubric["dimensions"]:
            raise ValueError(f"Dimension {name!r} was not selected for this assignment")
        if rubric_version != rubric["version"]:
            raise ValueError("Rubric version must match the assignment's saved rubric")
        definition = rubric["dimensions"][name]
        rubrics.validate_value(definition, value)
        if source_type not in definition.get("sources", ["HUMAN", "CODE", "LLM_JUDGE"]):
            raise ValueError("Evaluator source is not allowed by this dimension")
    return redaction.redact(
        {
            "id": "a-" + uuid.uuid4().hex,
            "name": name,
            "value": value,
            "evaluator": evaluator,
            "rubric_version": rubric_version,
            "rationale": rationale,
            "evidence": evidence,
            "kind": kind,
            "definition": definition,
            "source_type": source_type,
            "created_at_ms": int(time.time() * 1000),
        }
    )


def record(
    engine,
    attempt_id,
    name,
    value,
    evaluator,
    rubric_version,
    rationale,
    evidence,
    source_type="HUMAN",
    kind="dimension",
):
    with Session(engine) as db, db.begin():
        attempt = db.get(store.Attempt, attempt_id, with_for_update=True)
        if attempt is None or attempt.status not in {"succeeded", "failed"}:
            raise ValueError("Evaluate only a terminal attempt")
        item = _assessment(
            attempt.assignment,
            name,
            value,
            evaluator,
            rubric_version,
            rationale,
            evidence,
            source_type,
            kind,
        )
        attempt.result = {
            **attempt.result,
            "evaluations": [*attempt.result.get("evaluations", []), item],
            "export_status": "pending",
        }
    return item


def grading_status(attempt):
    rubric = attempt["assignment"].get("rubric")
    if rubric is None:
        return {"rubric": None, "dimensions": {}}
    evaluations = attempt["result"].get("evaluations", [])
    return {
        "rubric": rubric,
        "dimensions": {
            name: {
                "status": "graded"
                if any(
                    item["name"] == name and item.get("kind") == "dimension" for item in evaluations
                )
                else "ungraded",
                "assessments": [
                    item
                    for item in evaluations
                    if item["name"] == name and item.get("kind") == "dimension"
                ],
            }
            for name in rubric["dimensions"]
        },
    }


def check(engine, home, attempt_id, name, argv, rubric_version, timeout=60):
    attempt = delegation.inspect_attempt(engine, attempt_id)
    if attempt["status"] not in {"succeeded", "failed"}:
        raise ValueError("Check only a terminal attempt")
    if not argv or not all(isinstance(arg, str) and arg for arg in argv):
        raise ValueError("Check requires an executable argument list")
    try:
        result = subprocess.run(
            argv,
            cwd=attempt["assignment"]["workspace"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        output = {
            "argv": argv,
            "exit_code": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }
        passed = result.returncode == 0
    except subprocess.TimeoutExpired:
        output, passed = {"argv": argv, "error": "timeout", "timeout_seconds": timeout}, False
    except OSError as exc:
        output, passed = {"argv": argv, "error": str(exc)}, False
    path = delegation.directory(home, attempt_id) / f"check-{uuid.uuid4().hex}.json"
    path.write_text(json.dumps(redaction.redact(output), indent=2))
    return record(
        engine,
        attempt_id,
        name,
        passed,
        "cubicle.executable_check",
        rubric_version,
        "Executable check passed" if passed else "Executable check failed",
        [str(path)],
        source_type="CODE",
        kind="check",
    )
