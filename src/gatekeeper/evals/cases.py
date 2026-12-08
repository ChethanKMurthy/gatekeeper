"""Dataset access and case preparation for the evaluation.

Cases use ChangeGuard's format (``eval/dataset/cases/<id>/``: ``case.yaml``,
``base/``, ``head/``, ``change.patch``, optional ``coverage.xml``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from changeguard.evaluation.dataset import Case, load_dataset

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DATASET = REPO_ROOT / "eval" / "dataset"
BASE_BRANCH = "main"
CHANGE_BRANCH = "change"
_GIT_ENV = {
    "GIT_AUTHOR_NAME": "gatekeeper-eval", "GIT_AUTHOR_EMAIL": "eval@gatekeeper.invalid",
    "GIT_COMMITTER_NAME": "gatekeeper-eval", "GIT_COMMITTER_EMAIL": "eval@gatekeeper.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
}  # fmt: skip


def dataset_root() -> Path:
    return Path(os.environ.get("GATEKEEPER_DATASET", str(DEFAULT_DATASET)))


def load_cases(root: Path | None = None, *, ids: list[str] | None = None, limit: int | None = None,
               include_unlabelled: bool = False) -> list[Case]:  # fmt: skip
    """Cases from the dataset. Mined cases still tagged ``unlabelled`` are skipped unless asked for."""
    cases = load_dataset(root or dataset_root())
    if not include_unlabelled:
        cases = [c for c in cases if "unlabelled" not in c.tags]
    if ids:
        wanted = set(ids)
        missing = wanted - {c.id for c in cases}
        if missing:
            raise ValueError(f"unknown case ids: {', '.join(sorted(missing))}")
        cases = [c for c in cases if c.id in wanted]
    return cases[:limit] if limit else cases


def case_dir(case: Case) -> Path:
    assert case.directory is not None
    return case.directory


def _git(repo: Path, *args: str) -> None:
    env = {**os.environ, **_GIT_ENV, "HOME": str(repo)}
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, env=env, check=True,
                   capture_output=True)  # fmt: skip


def prepare_case_repo(directory: Path, dest: Path | None = None) -> Path:
    """A git repository with base/ committed on ``main`` and change.patch committed on ``change``.

    The checkout is left on ``change``. Commits are reproducible (fixed author and dates).
    """
    target = dest or Path(tempfile.mkdtemp(prefix=f"gk-case-{directory.name}-"))
    repo = target
    if repo.exists() and any(repo.iterdir()):
        raise FileExistsError(f"{repo} is not empty")
    base = directory / "base"
    if base.is_dir():
        shutil.copytree(base, repo, dirs_exist_ok=True)
    else:
        repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", BASE_BRANCH)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    _git(repo, "checkout", "-q", "-b", CHANGE_BRANCH)
    _git(repo, "apply", "--whitespace=nowarn", str(directory / "change.patch"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"change: {directory.name}")
    return repo
