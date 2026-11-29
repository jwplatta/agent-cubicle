"""Enable the quant-infra artifact proxy and retry existing Cubicle demo exports."""

import argparse
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import requests
import yaml
from sqlalchemy import create_engine

from cubicle import comparison, telemetry


MIGRATE = r'''
import json
from sqlalchemy import MetaData, create_engine, select, update
engine = create_engine(__import__('sys').argv[1])
metadata = MetaData()
metadata.reflect(engine)
experiments = metadata.tables['experiments']
old_root = '/mlflow/artifacts'
def mapped(value):
    if value and value.startswith(old_root + '/'):
        return 'mlflow-artifacts:' + value[len(old_root):]
    if value and value.startswith('file://' + old_root + '/'):
        return 'mlflow-artifacts:' + value[len('file://' + old_root):]
    return value
changes = []
with engine.begin() as connection:
    experiment = connection.execute(select(experiments).where(
        experiments.c.name == 'cubicle')).mappings().one()
    experiment_id = experiment['experiment_id']
    for table_name, column_name, key_name in (
        ('experiments', 'artifact_location', 'experiment_id'),
        ('runs', 'artifact_uri', 'run_uuid'),
        ('logged_models', 'artifact_location', 'model_id'),
    ):
        table = metadata.tables.get(table_name)
        if table is None or column_name not in table.c or 'experiment_id' not in table.c:
            continue
        for row in connection.execute(select(table).where(
                table.c.experiment_id == experiment_id)).mappings():
            previous = row[column_name]
            replacement = mapped(previous)
            if replacement != previous:
                connection.execute(update(table).where(table.c[key_name] == row[key_name]).values(
                    {column_name: replacement}))
                changes.append({'table': table_name, 'id': str(row[key_name]),
                                'before': previous, 'after': replacement})
    if 'trace_tags' in metadata.tables and 'trace_info' in metadata.tables:
        tags, traces = metadata.tables['trace_tags'], metadata.tables['trace_info']
        ids = select(traces.c.request_id).where(traces.c.experiment_id == experiment_id)
        for row in connection.execute(select(tags).where(
                tags.c.request_id.in_(ids), tags.c.key == 'mlflow.artifactLocation')).mappings():
            previous = row['value']
            replacement = mapped(previous)
            if replacement != previous:
                connection.execute(update(tags).where(tags.c.request_id == row['request_id'],
                    tags.c.key == row['key']).values(value=replacement))
                changes.append({'table':'trace_tags','id':row['request_id'],
                                'before':previous,'after':replacement})
print(json.dumps(changes))
'''


def repair_command(command):
    command = list(command)
    index = command.index("--default-artifact-root")
    previous = command[index + 1]
    if previous not in {"/mlflow/artifacts", "mlflow-artifacts:/"}:
        raise ValueError(f"Unexpected artifact root {previous!r}; inspect server configuration")
    command[index + 1] = "mlflow-artifacts:/"
    if "--artifacts-destination" not in command:
        command += ["--artifacts-destination", "/mlflow/artifacts"]
    elif command[command.index("--artifacts-destination") + 1] != "/mlflow/artifacts":
        raise ValueError("Unexpected artifact destination; inspect server configuration")
    if "--no-serve-artifacts" in command:
        command.remove("--no-serve-artifacts")
    if "--serve-artifacts" not in command:
        command.append("--serve-artifacts")
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quant-infra", type=Path, default=Path.home() / "repos/quant-infra")
    parser.add_argument("--demo-home", type=Path, required=True)
    parser.add_argument("--tracking-uri", default="http://localhost:5005")
    args = parser.parse_args()
    root = args.quant_infra.expanduser().resolve()
    home = args.demo_home.expanduser().resolve()
    # Validate local recovery evidence before changing server configuration.
    comparison_file = home / "comparison.json"
    attempt_ids = [row["attempt_id"] for row in json.loads(comparison_file.read_text())["attempts"]]
    database = home / "attempts.db"
    if not database.exists():
        raise ValueError("Demo database does not exist")
    path = root / "services/mlflow/compose.yml"
    original = path.read_text()
    config = yaml.safe_load(original)
    service = config["services"]["mlflow"]
    backend = service["command"][service["command"].index("--backend-store-uri") + 1]
    command = repair_command(service["command"])
    if command != service["command"]:
        backup = path.with_suffix(".yml.before-artifact-proxy")
        if not backup.exists():
            shutil.copy2(path, backup)
        service["command"] = command
        path.write_text(yaml.safe_dump(config, sort_keys=False))
        print(f"Updated {path}; backup: {backup}", flush=True)
    compose = ["docker", "compose", "--project-directory", str(root),
               "--env-file", str(root / "envs/secrets.env")]
    for filename in ("services/publish-lakehouse/compose.yml", "services/postgres/compose.yml",
                     "services/mlflow/compose.yml", "services/tickrake/compose.yml",
                     "services/monitoring/compose.yml", "services/minio/compose.yml", "deploy/prod.yml"):
        compose += ["-f", str(root / filename)]
    environment = {**os.environ, "ENV": "prod", "COMPOSE_PROFILES": "prod"}
    subprocess.run([*compose, "up", "-d", "--no-deps", "mlflow"], env=environment, check=True)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            requests.get(args.tracking_uri + "/health", timeout=2).raise_for_status()
            break
        except requests.RequestException:
            time.sleep(1)
    else:
        raise RuntimeError("MLflow did not become healthy; no records were migrated")
    migrated = subprocess.run([*compose, "exec", "-T", "mlflow", "python", "-c", MIGRATE, backend],
                              env=environment, check=True, capture_output=True, text=True)
    changes = json.loads(migrated.stdout)
    migration_log = home / f"artifact-uri-migration-{time.time_ns()}.json"
    migration_log.write_text(json.dumps(changes, indent=2))
    print(f"Retargeted {len(changes)} artifact references; migration log saved in demo folder")
    engine = create_engine(f"sqlite:///{database}")
    os.environ["CUBICLE_MLFLOW_EXPERIMENT"] = "cubicle"
    failed = False
    for attempt_id in attempt_ids:
        result = telemetry.export_attempt(engine, home, attempt_id, args.tracking_uri)
        print(json.dumps(result), flush=True)
        failed |= result["export_status"] != "exported"
    comparison_file.write_text(json.dumps(comparison.compare(engine, home, attempt_ids), indent=2))
    if failed:
        raise SystemExit(1)
    print("Both existing attempts exported. Refresh experiment cubicle in MLflow.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        from cubicle import redaction
        print(redaction.redact_text(f"Repair failed: {type(exc).__name__}: {exc}"))
        raise SystemExit(1) from None
