import json
import subprocess

from cubicle import delegation, telemetry


def test_missing_historical_repository_fields_remain_unknown(tmp_path):
    (tmp_path / "context.json").write_text(json.dumps({"environment": {"revision": "old-sha\n"}}))
    tags = telemetry.workspace_identity({"workspace": "/work/research/notebooks"}, tmp_path)
    assert tags == {
        "cubicle.workspace": "/work/research/notebooks",
        "cubicle.repo_root": "unknown",
        "cubicle.repo_branch": "unknown",
        "cubicle.repo_commit": "old-sha",
    }


def test_snapshot_distinguishes_workspace_subdirectory_and_repository(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-b", "research")
    git(
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@localhost",
        "commit",
        "--allow-empty",
        "-m",
        "Initial",
    )
    workspace = tmp_path / "notebooks"
    workspace.mkdir()
    captured = delegation.snapshot(workspace, "nonexistent-test-cli")
    assert captured["repository_root"].strip() == str(tmp_path.resolve())
    assert captured["branch"].strip() == "research"
    assert captured["revision"].strip() == git("rev-parse", "HEAD")
    git("checkout", "--detach")
    assert delegation.snapshot(workspace, "nonexistent-test-cli")["branch"] is None
