from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from gatekeeper.changes import LoadedChange, load_change

FIXTURES = Path(__file__).parent / "fixtures"
CASES = FIXTURES / "cases"
CASE_IDS = sorted(p.name for p in CASES.iterdir() if (p / "case.yaml").exists())


def case_change(case_id: str) -> LoadedChange:
    d = CASES / case_id
    cov = d / "coverage.xml"
    return load_change(d / "base", patch_path=str(d / "change.patch"),
                       coverage_path=str(cov) if cov.exists() else None)  # fmt: skip


@pytest.fixture(params=CASE_IDS)
def any_case(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def run_git(repo: Path, *args: str) -> str:
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
           "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(repo)}  # fmt: skip
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def case_repo(tmp_path: Path) -> Path:
    """py-breaking-001 as a git repository: base committed on main, the change on branch 'change'."""
    import shutil

    repo = tmp_path / "repo"
    shutil.copytree(CASES / "py-breaking-001" / "base", repo)
    run_git(repo, "init", "-q", "-b", "main")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "base")
    run_git(repo, "checkout", "-q", "-b", "change")
    run_git(repo, "apply", str(CASES / "py-breaking-001" / "change.patch"))
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "change")
    return repo
