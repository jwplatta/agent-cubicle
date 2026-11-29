import importlib.util
from pathlib import Path
import sys

from sqlalchemy import create_engine, text


spec = importlib.util.spec_from_file_location("artifact_repair", Path(__file__).parents[1]
                                            / "scripts/repair_mlflow_artifacts.py")
repair = importlib.util.module_from_spec(spec)
spec.loader.exec_module(repair)


def test_proxy_configuration_is_idempotent():
    command = ["mlflow", "server", "--default-artifact-root", "/mlflow/artifacts"]
    fixed = repair.repair_command(command)
    assert fixed[fixed.index("--default-artifact-root") + 1] == "mlflow-artifacts:/"
    assert fixed[fixed.index("--artifacts-destination") + 1] == "/mlflow/artifacts"
    assert repair.repair_command(fixed) == fixed


def test_migration_preserves_paths_and_other_experiments(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'mlflow.db'}"
    engine = create_engine(url)
    with engine.begin() as connection:
        for statement in (
            "CREATE TABLE experiments (experiment_id INTEGER PRIMARY KEY, name TEXT, artifact_location TEXT)",
            "CREATE TABLE runs (run_uuid TEXT PRIMARY KEY, experiment_id INTEGER, artifact_uri TEXT)",
            "CREATE TABLE trace_info (request_id TEXT PRIMARY KEY, experiment_id INTEGER)",
            "CREATE TABLE trace_tags (request_id TEXT, key TEXT, value TEXT)",
            "INSERT INTO experiments VALUES (1,'cubicle','/mlflow/artifacts/1'),(2,'other','/mlflow/artifacts/2')",
            "INSERT INTO runs VALUES ('r1',1,'file:///mlflow/artifacts/1/r1/artifacts')",
            "INSERT INTO trace_info VALUES ('t1',1)",
            "INSERT INTO trace_tags VALUES ('t1','mlflow.artifactLocation','/mlflow/artifacts/1/traces/t1')",
        ):
            connection.execute(text(statement))
    monkeypatch.setattr(sys, "argv", ["migration", url])
    exec(repair.MIGRATE, {})
    exec(repair.MIGRATE, {})
    with engine.connect() as connection:
        locations = dict(connection.execute(text(
            "SELECT name, artifact_location FROM experiments")).all())
        assert locations == {"cubicle": "mlflow-artifacts:/1", "other": "/mlflow/artifacts/2"}
        assert connection.execute(text("SELECT artifact_uri FROM runs")).scalar_one() == (
            "mlflow-artifacts:/1/r1/artifacts")
        assert connection.execute(text("SELECT value FROM trace_tags")).scalar_one() == (
            "mlflow-artifacts:/1/traces/t1")
