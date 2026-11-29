"""Freeze redacted analysis evidence immediately after a worker finishes."""

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess

from cubicle import redaction

MAX_FILE_BYTES = 10 * 1024 * 1024


def capture(run_dir, assignment, result):
    target = run_dir / "artifacts"
    target.mkdir(exist_ok=True, mode=0o700)
    manifest_path = target / "manifest.json"
    if manifest_path.exists():
        return json.loads(manifest_path.read_text())
    manifest = {
        "files": [],
        "selected_outputs": [],
        "patch_semantics": "Before/after tracked working-tree diffs against HEAD; "
        "may include pre-existing changes; excludes untracked files.",
    }

    def write(name, text):
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        content = redaction.redact_text(text)
        path.write_text(content)
        manifest["files"].append(
            {
                "path": name,
                "sha256": hashlib.sha256(content.encode()).hexdigest(),
                "bytes": len(content.encode()),
            }
        )

    write("assignment.json", json.dumps(asdict(assignment), indent=2))
    write("rubric.json", json.dumps(assignment.rubric, indent=2))
    write("final_response.txt", result.get("final_response") or "")
    context = json.loads((run_dir / "context.json").read_text())
    before = context.get("environment", {}).get("tracked_diff")
    manifest["before_patch_available"] = before is not None
    if before is not None:
        write("before.patch", before)
    workspace = Path(assignment.workspace).expanduser().resolve()
    try:
        diff = subprocess.run(
            ["git", "--no-pager", "diff", "--no-ext-diff", "HEAD"],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=10,
        )
        manifest["after_patch_available"] = diff.returncode == 0
        if diff.returncode == 0:
            write("after.patch", diff.stdout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        manifest["after_patch_error"] = redaction.redact_text(str(exc))
    for name in assignment.artifact_files:
        entry = {"requested_path": name}
        try:
            path = (workspace / name).resolve()
            if not path.is_relative_to(workspace):
                entry["status"] = "outside_workspace"
            elif not path.is_file():
                entry["status"] = "missing_or_not_file"
            elif path.stat().st_size > MAX_FILE_BYTES:
                entry["status"] = "too_large"
            else:
                # A bounded read also handles growth between stat and open.
                with path.open("rb") as stream:
                    data = stream.read(MAX_FILE_BYTES + 1)
                if len(data) > MAX_FILE_BYTES:
                    entry["status"] = "too_large"
                elif b"\0" in data:
                    entry["status"] = "unsupported_binary"
                else:
                    write("outputs/" + name, data.decode("utf-8"))
                    entry.update(status="captured", artifact_path="outputs/" + name)
        except UnicodeDecodeError:
            entry["status"] = "unsupported_binary"
        except OSError as exc:
            entry.update(status="capture_error", error=redaction.redact_text(str(exc)))
        manifest["selected_outputs"].append(entry)
    manifest = redaction.redact(manifest)
    temporary = target / "manifest.tmp"
    temporary.write_text(json.dumps(manifest, indent=2))
    temporary.replace(manifest_path)
    return manifest
