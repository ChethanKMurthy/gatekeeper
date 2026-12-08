"""Load a change for analysis: a repository snapshot plus a unified diff.

The snapshot is the *base* revision (ChangeGuard applies the diff to it). It
comes from ``git archive <base_ref>`` when a ref is given, otherwise from the
directory itself, which must then hold the base revision.
"""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path

MAX_DIFF_BYTES = 1_000_000
MAX_SNAPSHOT_FILES = 20_000
MAX_SNAPSHOT_FILE_BYTES = 2_000_000
_SKIP_DIRS = frozenset(
    {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache",
     ".ruff_cache", ".pytest_cache", ".tox", ".gatekeeper", "dist", "build"}
)  # fmt: skip


class ChangeInputError(ValueError):
    """The repository path, diff or coverage file cannot be used."""


@dataclass(frozen=True, slots=True)
class LoadedChange:
    repo_path: Path
    patch: str
    archive: bytes
    coverage: bytes | None

    @property
    def key(self) -> str:
        """Identity of the inputs, for caching analysis results."""
        digest = hashlib.sha256()
        for part in (self.patch.encode(), self.archive, self.coverage or b""):
            digest.update(hashlib.sha256(part).digest())
        return digest.hexdigest()


def git(repo: Path, *args: str, timeout: float = 60) -> bytes:
    """Run git with repository-controlled hooks, pagers and external diff drivers disabled."""
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    argv = [
        "git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "diff.external=",
        "-c", "core.pager=cat", "--no-pager", *args,
    ]  # fmt: skip
    proc = subprocess.run(argv, cwd=repo, env=env, capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors="replace").strip()[:300]
        raise ChangeInputError(f"git {' '.join(args[:2])} failed: {detail}")
    return proc.stdout


def resolve_repo(repo_path: str | Path) -> Path:
    path = Path(repo_path).expanduser()
    if not path.is_dir():
        raise ChangeInputError(f"repository path does not exist or is not a directory: {repo_path}")
    return path.resolve()


def read_diff(diff: str | None, patch_path: str | None) -> str:
    """Return the diff text from exactly one of ``diff`` and ``patch_path``, enforcing the size limit."""
    if (diff is None) == (patch_path is None):
        raise ChangeInputError("provide exactly one of 'diff' and 'patch_path'")
    if patch_path is not None:
        path = Path(patch_path).expanduser()
        if not path.is_file():
            raise ChangeInputError(f"patch file not found: {patch_path}")
        if path.stat().st_size > MAX_DIFF_BYTES:
            raise ChangeInputError(f"diff is larger than {MAX_DIFF_BYTES // 1_000_000} MB")
        raw = path.read_bytes()
        text = raw.decode("utf-8", errors="replace")
    else:
        assert diff is not None
        text = diff
        if len(text.encode()) > MAX_DIFF_BYTES:
            raise ChangeInputError(f"diff is larger than {MAX_DIFF_BYTES // 1_000_000} MB")
    if not text.strip():
        raise ChangeInputError("diff is empty")
    return text


def snapshot_archive(repo: Path, base_ref: str | None) -> bytes:
    """A zip of the base revision: ``git archive base_ref`` or the directory contents."""
    if base_ref is not None:
        return git(repo, "archive", "--format=zip", base_ref, timeout=120)
    buffer = io.BytesIO()
    count = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(repo):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
            for name in sorted(files):
                path = Path(root) / name
                if path.is_symlink() or not path.is_file():
                    continue
                if path.stat().st_size > MAX_SNAPSHOT_FILE_BYTES:
                    continue
                count += 1
                if count > MAX_SNAPSHOT_FILES:
                    raise ChangeInputError(f"repository has more than {MAX_SNAPSHOT_FILES} files")
                zf.write(path, path.relative_to(repo).as_posix())
    return buffer.getvalue() if count else b""  # no files: diff-only analysis


def load_change(
    repo_path: str | Path,
    *,
    diff: str | None = None,
    patch_path: str | None = None,
    base_ref: str | None = None,
    coverage_path: str | None = None,
) -> LoadedChange:
    repo = resolve_repo(repo_path)
    patch = read_diff(diff, patch_path)
    coverage = None
    if coverage_path is not None:
        cov = Path(coverage_path).expanduser()
        if not cov.is_file():
            raise ChangeInputError(f"coverage report not found: {coverage_path}")
        coverage = cov.read_bytes()
    return LoadedChange(repo, patch, snapshot_archive(repo, base_ref), coverage)
