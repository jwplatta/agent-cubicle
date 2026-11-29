"""Automatic execution measurements, independent of task category or grading."""

import difflib
import hashlib
import math
import os
from pathlib import Path
import subprocess

MAX_FILES = 5000
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
}


def file_snapshot(workspace, excluded_paths=()):
    """Hold bounded before/after contents in memory only, never in durable storage."""
    try:
        return _file_snapshot(workspace, excluded_paths)
    except Exception:
        return {"files": {}, "scope": "unavailable", "complete": False, "skipped": 1}


def _file_snapshot(workspace, excluded_paths):
    root = Path(workspace).expanduser().resolve()
    excluded = tuple(Path(path).resolve() for path in excluded_paths)
    walk_errors = []
    try:
        listing = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "."],
            cwd=root,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        listing = None
    if listing is not None and listing.returncode == 0:
        paths = (root / os.fsdecode(name) for name in listing.stdout.split(b"\0") if name)
        scope = "tracked_and_nonignored_files_in_workspace"
    else:

        def walk():
            for directory, dirs, files in os.walk(root, onerror=walk_errors.append):
                dirs[:] = [
                    name
                    for name in dirs
                    if name not in EXCLUDED_DIRS
                    and not any(
                        (Path(directory) / name).resolve().is_relative_to(path) for path in excluded
                    )
                ]
                for name in files:
                    yield Path(directory) / name

        paths = walk()
        scope = "workspace_files_excluding_generated_directories"
    records, total, skipped = {}, 0, 0
    for path in paths:
        relative = path.relative_to(root)
        if any(part in EXCLUDED_DIRS for part in relative.parts) or any(
            path.resolve().is_relative_to(item) for item in excluded
        ):
            continue
        if len(records) >= MAX_FILES:
            skipped += 1
            break
        try:
            if path.is_symlink():
                data = os.readlink(path).encode()
                text = None
            elif not path.exists():
                continue  # A tracked deletion has no current file content.
            elif not path.is_file():
                continue
            else:
                size = path.stat().st_size
                if size > MAX_FILE_BYTES or total + size > MAX_TOTAL_BYTES:
                    skipped += 1
                    continue
                with path.open("rb") as stream:
                    data = stream.read(MAX_FILE_BYTES + 1)
                if len(data) > MAX_FILE_BYTES or total + len(data) > MAX_TOTAL_BYTES:
                    skipped += 1
                    continue
                try:
                    text = data.decode("utf-8") if b"\0" not in data else None
                except UnicodeDecodeError:
                    text = None
            total += len(data)
            records[str(relative)] = {
                "hash": hashlib.sha256(data).hexdigest(),
                "lines": text.splitlines(keepends=True) if text is not None else None,
            }
        except OSError:
            skipped += 1
    skipped += len(walk_errors)
    return {"files": records, "scope": scope, "complete": skipped == 0, "skipped": skipped}


def file_changes(before, after):
    info = {
        "scope": before["scope"],
        "complete": before["complete"] and after["complete"],
        "skipped_before": before["skipped"],
        "skipped_after": after["skipped"],
        "limits": {
            "files": MAX_FILES,
            "file_bytes": MAX_FILE_BYTES,
            "total_bytes_per_snapshot": MAX_TOTAL_BYTES,
        },
        "line_count_scope": "UTF-8 text files only; binary/symlink changes counted separately",
    }
    if not info["complete"] or before["scope"] != after["scope"]:
        return {
            "files_changed": None,
            "lines_added": None,
            "lines_deleted": None,
            "non_text_files_changed": None,
            "file_measurement": info,
        }
    changed, added, deleted, binary = 0, 0, 0, 0
    old_files, new_files = before["files"], after["files"]
    for name in old_files.keys() | new_files.keys():
        old, new = old_files.get(name), new_files.get(name)
        if old and new and old["hash"] == new["hash"]:
            continue
        changed += 1
        if old and old["lines"] is None or new and new["lines"] is None:
            binary += 1
        old_lines = old["lines"] if old and old["lines"] is not None else []
        new_lines = new["lines"] if new and new["lines"] is not None else []
        for operation, first, last, start, end in difflib.SequenceMatcher(
            None, old_lines, new_lines
        ).get_opcodes():
            if operation in {"replace", "delete"}:
                deleted += last - first
            if operation in {"replace", "insert"}:
                added += end - start
    return {
        "files_changed": changed,
        "lines_added": added,
        "lines_deleted": deleted,
        "non_text_files_changed": binary,
        "file_measurement": info,
    }


def measurements(attempt, terminal):
    """Only expose reported token fields; provider token accounting differs."""
    from datetime import datetime

    result = attempt["result"]
    values = {
        "execution_status": attempt["status"],
        "exit_code": terminal.get("exit_code"),
        "timed_out": terminal.get("timed_out"),
        **{
            key: result.get("file_metrics", {}).get(key)
            for key in ("files_changed", "lines_added", "lines_deleted", "non_text_files_changed")
        },
    }
    if result.get("started_at") and terminal.get("finished_at"):
        values["elapsed_seconds"] = max(
            0,
            (
                datetime.fromisoformat(terminal["finished_at"])
                - datetime.fromisoformat(result["started_at"])
            ).total_seconds(),
        )
    usage = result.get("usage")
    if isinstance(usage, dict):
        for key in (
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "cached_input_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_write_input_tokens",
            "reasoning_output_tokens",
        ):
            value = usage.get(key)
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
                and value >= 0
            ):
                values["reported_" + key] = value
    return values
