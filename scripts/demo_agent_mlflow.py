"""Compare two CLI workers on the same small task and export evidence to MLflow.

Flow: resolve models -> create isolated workspaces -> delegate each worker ->
wait for capture/export -> check report format -> update exports -> save comparison.

By default Python coordinates the workers directly. With --orchestrate, a real
interactive orchestrator receives the same assignments and launches the workers.
The workers review sample code. They are not the optional LLM-as-a-judge reviewers:
this demo runs a format check, but does not automatically grade research correctness.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from dataclasses import asdict

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
import yaml

from cubicle import comparison, delegation, evaluation, store, telemetry
from cubicle.agents import AgentConfig, Assignment
from cubicle.worker_models import resolve


# Deliberately questionable backtest code gives both workers identical material
# to inspect. The demo asks them to explain issues, not modify or execute this code.
FIXTURE = """import pandas as pd

def backtest(close):
    returns = close.pct_change().fillna(0)
    signal = (close.shift(-1) > close).astype(float)
    pnl = signal * returns - 0.001
    return pnl
"""

# This is a deterministic format check, not a correctness judge.
REPORT_VALIDATION = (
    "import json; from pathlib import Path; "
    "p=Path('review.json'); d=json.loads(p.read_text()); "
    "assert isinstance(d.get('findings'),list) and d['findings']; "
    "assert all(isinstance(x,dict) and x.get('explanation') and x.get('evidence') "
    "and x.get('correction') for x in d['findings'])"
)


def demo_assignment(workspace, selected, session_id):
    """The same worker contract is used by direct and orchestrated modes."""
    return Assignment(
        objective="Review backtest.py for timing, look-ahead, and transaction-cost errors. "
        "Write review.json with a findings list; each finding must have the string "
        "fields explanation, evidence, and correction. Do not modify backtest.py.",
        workspace=str(workspace),
        context=(
            "Daily-close strategy review. Evaluate the code as written; "
            "report ambiguities rather than assuming an intended execution convention.",
        ),
        outputs=("review.json", "Concise final response summarizing the findings"),
        completion_criteria=(
            "Findings cite source evidence and explain the causal error",
            "Proposed corrections specify a timing convention",
        ),
        orchestrator_session=session_id,
        comparison_case="backtest-review-v1",
        config=selected,
        task_name="Review backtest timing and costs",
        category="review",
        artifact_files=("review.json",),
    )


def run_orchestrated(args, home, engine, base, configs, original_home):
    """Start the actual interactive orchestrator; the script does not dispatch workers."""
    from cubicle import bootstrap

    bootstrap.initialize(home)
    # Carry the user's chosen orchestrator into the isolated demo configuration.
    original_config = original_home / "config.yaml"
    if original_config.exists():
        configured = yaml.safe_load(original_config.read_text()) or {}
        demo_config = yaml.safe_load((home / "config.yaml").read_text())
        for name in ("orchestrator", "limits"):
            if name in configured:
                demo_config[name] = configured[name]
        (home / "config.yaml").write_text(yaml.safe_dump(demo_config, sort_keys=False))
    # Native registrations point to the existing shared hooks directory. Refresh
    # its helpers, while keeping registration and unrelated CLI settings intact.
    bootstrap.refresh_hook_helpers(original_home)
    jobs = []
    for index, selected in enumerate(configs):
        workspace = home / f"worker-{index}"
        subprocess.run(["git", "clone", "--quiet", str(base), str(workspace)], check=True)
        assignment = demo_assignment(
            workspace, selected, "use-your-runtime-orchestrator-session-id"
        )
        parameters = asdict(assignment)
        config = parameters.pop("config")
        for field in ("rubric", "review_of"):
            parameters.pop(field, None)
        parameters.update(
            backend=config["backend"],
            model=config["model"],
            reasoning_effort=config["reasoning_effort"],
            max_turns=config["max_turns"],
            max_seconds=config["max_seconds"],
        )
        jobs.append(parameters)
    plan = home / "demo-plan.json"
    plan.write_text(
        json.dumps(
            {
                "assignments": jobs,
                "human_grading": True,
                "check_each_completed_attempt": {
                    "name": "report_structure",
                    "argv": [sys.executable, "-c", REPORT_VALIDATION],
                    "rubric_version": "report-schema-v1",
                },
            },
            indent=2,
        )
    )
    request = (
        f"Exercise the Cubicle orchestrator/worker workflow using {plan}. Read the two assignments. "
        "Replace each placeholder orchestrator_session with your runtime session ID. "
        "Delegate both assignments through Cubicle MCP; do not do the reviews yourself and do not "
        "launch bare native CLIs. Use the specified model, effort, separate workspace, and artifacts. "
        "Poll both workers until they finish. Run the supplied report_structure format check through "
        "run_attempt_check for each attempt; it does not grade correctness. Inspect final responses "
        "and export each updated trace; "
        "retry export if needed, without rerunning workers. Do not launch an LLM judge or submit human "
        "grades. Summarize each attempt ID, model/effort, status, path, export status, and available "
        "hook evidence. Tell the user the tasks are ready for human evaluation, then wait for them. "
        "The user will exit this interactive CLI to let the demo print its audit."
    )
    command = [sys.executable, "-m", "cubicle.cli", "orchestrate"]
    for flag, value in (
        ("--backend", args.orchestrator_backend),
        ("--model", args.orchestrator_model),
        ("--effort", args.orchestrator_effort),
    ):
        if value:
            command += [flag, value]
    command.append(request)
    environment = {
        **os.environ,
        "CUBICLE_HOME": str(home),
        "CUBICLE_DATABASE_URL": engine.url.render_as_string(hide_password=False),
    }
    print(
        f"Demo folder: {home}\nStarting a real orchestrator. When it finishes, exit its CLI "
        "to print the audit. Worker traces appear in MLflow as workers finish.",
        flush=True,
    )
    completed = subprocess.run(command, env=environment)
    with Session(engine) as db:
        sessions = list(db.scalars(select(store.OrchestratorSession)))
        attempts = list(db.scalars(select(store.Attempt)))
        hook_counts = {
            attempt.id: len(
                list(
                    db.scalars(
                        select(store.HookEvent).where(
                            store.HookEvent.owner_id == attempt.id,
                            store.HookEvent.owner_role == "worker",
                        )
                    )
                )
            )
            for attempt in attempts
        }
        orchestrator_hooks = len(
            list(
                db.scalars(
                    select(store.HookEvent).where(store.HookEvent.owner_role == "orchestrator")
                )
            )
        )
    session_ids = {session.id for session in sessions}
    workers = []
    for attempt in attempts:
        launch_file = delegation.directory(home, attempt.id) / "launch.json"
        launch = json.loads(launch_file.read_text()) if launch_file.exists() else {}
        workers.append(
            {
                "attempt_id": attempt.id,
                "status": attempt.status,
                "parent_session": attempt.assignment.get("orchestrator_session"),
                "parent_matches": attempt.assignment.get("orchestrator_session") in session_ids,
                "workspace": attempt.assignment["workspace"],
                "launch_owner_matches": launch.get("owner_role") == "worker"
                and launch.get("attempt_id") == attempt.id,
                "hook_events": hook_counts[attempt.id],
                "export_status": attempt.result.get("export_status"),
            }
        )
    audit = {
        "orchestrator_exit_code": completed.returncode,
        "sessions": sorted(session_ids),
        "orchestrator_hook_events": orchestrator_hooks,
        "workers": workers,
        "hook_coverage": "observed"
        if orchestrator_hooks and workers and all(row["hook_events"] for row in workers)
        else "incomplete; check hook registration/trust",
    }
    (home / "orchestrator-audit.json").write_text(json.dumps(audit, indent=2))
    ids = [attempt.id for attempt in attempts]
    if len(ids) >= 2:
        (home / "comparison.json").write_text(
            json.dumps(comparison.compare(engine, home, ids), indent=2)
        )
    print(json.dumps(audit, indent=2))
    print(f"Audit: {home / 'orchestrator-audit.json'}", flush=True)
    success = (
        completed.returncode == 0
        and len(workers) == len(configs)
        and all(
            row["parent_matches"]
            and row["launch_owner_matches"]
            and row["status"] == "succeeded"
            and row["export_status"] == "exported"
            for row in workers
        )
    )
    return 0 if success else 1


def main():
    # 1. Read options. Repeat --agent twice, e.g. --agent claude --agent codex,
    # or pin a model with --agent codex=gpt-6.1-terra. The timeout is per worker.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", action="append", help="backend or backend=model; specify twice")
    parser.add_argument("--tracking-uri", default="http://localhost:5005")
    parser.add_argument("--max-seconds", type=int, default=300)
    parser.add_argument("--effort", help="Override model's default low effort for both workers")
    parser.add_argument(
        "--orchestrate",
        action="store_true",
        help="Use a real interactive orchestrator to dispatch the two workers",
    )
    parser.add_argument("--orchestrator-backend", choices=["codex", "claude", "agy"])
    parser.add_argument("--orchestrator-model")
    parser.add_argument("--orchestrator-effort")
    parser.add_argument(
        "--reexport",
        type=Path,
        help="Refresh exports from an existing demo folder without running agents",
    )
    args = parser.parse_args()
    if args.orchestrate and args.reexport:
        parser.error("Choose either --orchestrate or --reexport")
    os.environ["MLFLOW_TRACKING_URI"] = args.tracking_uri
    os.environ["CUBICLE_MLFLOW_EXPERIMENT"] = "cubicle"
    # 2a. Recovery-only mode: reuse saved attempts and immutable evidence. This
    # refreshes the same MLflow records without launching or paying for new workers.
    if args.reexport:
        home = args.reexport.expanduser().resolve()
        database = home / "attempts.db"
        if not database.is_file():
            parser.error("Demo database does not exist")
        path = home / "comparison.json"
        ids = [row["attempt_id"] for row in json.loads(path.read_text())["attempts"]]
        engine = create_engine(f"sqlite:///{database}")
        failed = False
        for attempt_id in ids:
            result = telemetry.export_attempt(engine, home, attempt_id, args.tracking_uri)
            print(json.dumps(result), flush=True)
            failed |= result["export_status"] != "exported"
        path.write_text(json.dumps(comparison.compare(engine, home, ids), indent=2))
        raise SystemExit(1 if failed else 0)
    # 2b. Fresh run: resolve both model/effort choices before launching either one.
    # Missing choices come from worker_models.yaml; unsupported choices fail early.
    agents = args.agent or ["claude", "codex"]
    if len(agents) != 2:
        parser.error("Specify exactly two --agent values")
    configs = []
    for specification in agents:
        backend, separator, model = specification.partition("=")
        configs.append(
            resolve(
                AgentConfig(
                    backend,
                    model if separator else None,
                    15 if backend == "claude" else None,
                    max_seconds=args.max_seconds,
                    reasoning_effort=args.effort,
                )
            )
        )
    original_home = (
        Path(os.environ.get("CUBICLE_HOME", Path.home() / ".cubicle")).expanduser().resolve()
    )
    root = original_home / "prototype-demos"
    # 3. Create a private demo directory and its own SQLite database. This keeps
    # these attempts separate from the normal Cubicle database and real projects.
    home = root / uuid.uuid4().hex
    home.mkdir(parents=True, mode=0o700)
    engine = create_engine(f"sqlite:///{home / 'attempts.db'}")
    store.initialize_database(engine)
    # 4. Commit the fixture once, then clone it for each worker. Both clones start
    # at the same commit, and one worker's changes cannot affect the other's clone.
    base = home / "fixture"
    base.mkdir()
    (base / "backtest.py").write_text(FIXTURE)
    for command in (
        ["git", "init", "--quiet"],
        ["git", "add", "backtest.py"],
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Cubicle Demo",
            "-c",
            "user.email=cubicle-demo@localhost",
            "commit",
            "--quiet",
            "-m",
            "fixture",
        ],
    ):
        subprocess.run(command, cwd=base, check=True, capture_output=True)
    if args.orchestrate:
        raise SystemExit(run_orchestrated(args, home, engine, base, configs, original_home))
    attempt_ids = []
    # 5. Run workers sequentially. Each gets a fresh provider session because no
    # session_id is supplied; the shared comparison_case links equivalent tasks.
    for index, specification in enumerate(agents):
        selected = configs[index]
        workspace = home / f"worker-{index}"
        subprocess.run(["git", "clone", "--quiet", str(base), str(workspace)], check=True)
        assignment = demo_assignment(workspace, selected, home.name)
        # delegate() saves the assignment and starts a detached Python manager.
        # That manager invokes the native CLI with --model and the effort setting,
        # captures activity/artifacts/metrics, and attempts its first MLflow export.
        # artifact_files asks it to freeze review.json as an output for analysis.
        launched = delegation.delegate(engine, home, assignment)
        attempt_id = launched["attempt_id"]
        attempt_ids.append(attempt_id)
        print(
            f"Started {selected.backend} / {selected.model} / "
            f"effort={selected.reasoning_effort or 'not supported'}: {attempt_id}",
            flush=True,
        )
        deadline = time.monotonic() + args.max_seconds + 60
        # 6. Poll durable state until export succeeds or fails. The extra minute
        # allows for capture/export after execution. An export failure does not
        # mean the worker failed, and must not cause the worker to run again.
        while time.monotonic() < deadline:
            state = delegation.reconcile(engine, home, attempt_id)
            if state["result"].get("export_status") in {"exported", "failed"}:
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"Manager did not finish; inspect {home} before retrying")
        if state["status"] not in {"succeeded", "failed"}:
            raise RuntimeError(f"Attempt requires review: {state['status']}")
        # 7. Run a deterministic format check in this worker's workspace. This is
        # the "report_structure" CODE assessment visible in MLflow: it checks JSON
        # fields, not the truth of the findings or whether the task was done well.
        evaluation.check(
            engine,
            home,
            attempt_id,
            "report_structure",
            [sys.executable, "-c", REPORT_VALIDATION],
            "report-schema-v1",
        )
        # Also save a redacted copy beside check evidence for inspection. The
        # manager already captured the declared output under artifacts/outputs.
        report = workspace / "review.json"
        if report.exists():
            from cubicle import redaction

            (delegation.directory(home, attempt_id) / "check-report.json").write_text(
                redaction.redact_text(report.read_text())
            )
        # 8. Export again to attach the new check result to the existing trace/run.
        # Stable IDs make this an update, not a second worker run or duplicate trace.
        exported = telemetry.export_attempt(engine, home, attempt_id)
        print(json.dumps(exported), flush=True)
    # 9. Save a local side-by-side summary: configurations, captured inputs,
    # usage, assessments, and limits on comparability. This does not select a winner.
    result = comparison.compare(engine, home, attempt_ids)
    (home / "comparison.json").write_text(json.dumps(result, indent=2))
    print(f"Review comparison: {home / 'comparison.json'}")
    print("Inspect experiment cubicle in MLflow. Schema checks do not grade research correctness.")


if __name__ == "__main__":
    main()
