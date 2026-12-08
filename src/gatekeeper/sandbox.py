"""Run a pytest file against a copy of a repository inside a locked-down container.

The container has no network, a read-only root filesystem with a small
writable ``/tmp``, one CPU, 1 GB of memory, a process limit, no capabilities,
a non-root user and none of the host's environment variables. The repository
copy is mounted read-only. Nothing is installed at run time: the image holds
Python, pytest and coverage only.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field

from gatekeeper.evidence import EvidenceItem

IMAGE = os.environ.get("GATEKEEPER_SANDBOX_IMAGE", "gatekeeper-sandbox:1")
MAX_OUTPUT_CHARS = 4000
MAX_TEST_BYTES = 64_000

# Kept identical to docker/sandbox.Dockerfile (a test enforces it), so the image
# can be built from an installed package without the repository checkout.
DOCKERFILE = """\
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \\
    PYTHONUNBUFFERED=1 \\
    PIP_NO_CACHE_DIR=1 \\
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install "pytest==8.4.2" "coverage==7.10.7" \\
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sandbox \\
    && rm -rf /root/.cache

# No package installs at run time: pip is removed from the final image.
RUN pip uninstall -y pip setuptools wheel || true

USER 10001:10001
WORKDIR /work
ENTRYPOINT ["python", "-m", "pytest"]
"""

_COPY_IGNORE = shutil.ignore_patterns(
    ".git", ".hg", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache",
    ".pytest_cache", ".gatekeeper", ".tox",
)  # fmt: skip
_SUMMARY = re.compile(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) (\S+)", re.MULTILINE)
_BLOCK_MARKERS: list[tuple[str, re.Pattern[str]]] = [
    ("network", re.compile(r"Network is unreachable|Temporary failure in name resolution|"
                           r"Name or service not known|\[Errno (?:101|-2|-3)\]|gaierror")),
    ("read_only_filesystem", re.compile(r"Read-only file system|\[Errno 30\]")),
    ("permission", re.compile(r"Permission denied|\[Errno 13\]|Operation not permitted|\[Errno 1\]")),
    ("process_limit", re.compile(r"Resource temporarily unavailable|\[Errno 11\]|BlockingIOError|"
                                 r"can't start new thread")),
    ("memory", re.compile(r"MemoryError|Killed")),
    ("host_filesystem", re.compile(r"No such file or directory: '/(?!work/|tmp/)[^']*'")),
]  # fmt: skip

Outcome = Literal["passed", "failed", "error", "timeout", "unavailable"]


class SandboxError(ValueError):
    """The test cannot be run as requested (bad path, oversized test)."""


class SandboxResult(BaseModel):
    outcome: Outcome
    exit_code: int | None
    tests: dict[str, str] = Field(default_factory=dict)
    output: str = ""
    duration_ms: float
    blocked: list[str] = Field(default_factory=list)
    test_path: str
    test_sha256: str
    revision: str = ""
    evidence_id: str = ""

    def evidence(self) -> EvidenceItem:
        failing = sorted(t for t, o in self.tests.items() if o in ("FAILED", "ERROR"))
        passing = sorted(t for t, o in self.tests.items() if o == "PASSED")
        return EvidenceItem.make(
            "run_tests",
            f"run_tests:{self.revision or 'tree'}:{self.outcome}:{self.test_sha256[:12]}",
            f"pytest {self.test_path} on {self.revision or 'the working tree'}: {self.outcome} "
            f"(exit {self.exit_code}); {len(passing)} passed, {len(failing)} failed"
            + (f"; blocked: {', '.join(self.blocked)}" if self.blocked else ""),
            file=self.test_path,
            data={"revision": self.revision, "outcome": self.outcome, "exit_code": self.exit_code,
                  "test_sha256": self.test_sha256, "passed": passing, "failed": failing,
                  "blocked": self.blocked},
        )  # fmt: skip


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        proc = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True, timeout=10, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def ensure_image(image: str = IMAGE) -> None:
    """Build the sandbox image from the embedded Dockerfile if it is not present."""
    have = subprocess.run(
        ["docker", "image", "inspect", image],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if have.returncode == 0:
        return
    subprocess.run(
        ["docker", "build", "-t", image, "-"],
        input=DOCKERFILE.encode(), capture_output=True, timeout=900, check=True,
    )  # fmt: skip


def validate_test_path(test_path: str) -> str:
    path = PurePosixPath(test_path)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise SandboxError(f"test_path must be a relative path inside the repository: {test_path}")
    if path.suffix != ".py" or not path.name.startswith("test_"):
        raise SandboxError("test_path must name a pytest file such as tests/test_repro.py")
    return path.as_posix()


def docker_command(name: str, workdir: Path, test_path: str, image: str = IMAGE) -> list[str]:
    """The full ``docker run`` argv; every isolation flag is visible here and tested."""
    return [
        "docker", "run", "--rm", "--name", name,
        "--network", "none",
        "--read-only",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m",  # noqa: S108 - the container's own tmpfs
        "--cpus", "1",
        "--memory", "1g", "--memory-swap", "1g",
        "--pids-limit", "128",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "10001:10001",
        "--env", "HOME=/tmp",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--env", "PYTHONPATH=/work/src:/work",  # both src/ and flat layouts import without installing
        "--volume", f"{workdir}:/work:ro",
        "--workdir", "/work",
        image,
        "-p", "no:cacheprovider", "-o", "addopts=", "-rA", "-q", "--rootdir", "/work",
        test_path,
    ]  # fmt: skip


def _prepare_copy(repo_path: Path, test_code: str, test_path: str) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="gk-sandbox-"))
    work = tmp / "repo"
    shutil.copytree(repo_path, work, symlinks=True, ignore=_COPY_IGNORE)
    target = work / test_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(test_code)
    for root, dirs, files in os.walk(work):
        for d in dirs:
            p = Path(root) / d
            if not p.is_symlink():
                p.chmod(0o755)
        for f in files:
            p = Path(root) / f
            if not p.is_symlink():
                p.chmod(0o644)
    work.chmod(0o755)
    return work


def classify_blocked(output: str) -> list[str]:
    return [name for name, pattern in _BLOCK_MARKERS if pattern.search(output)]


def parse_tests(output: str) -> dict[str, str]:
    return {m.group(2): m.group(1) for m in _SUMMARY.finditer(output)}


def _trim(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    half = MAX_OUTPUT_CHARS // 2
    return text[:half] + "\n... [output trimmed] ...\n" + text[-half:]


def run_tests(
    repo_path: str | Path,
    test_code: str,
    test_path: str,
    timeout: float = 60,
    *,
    revision: str = "",
    image: str = IMAGE,
) -> SandboxResult:
    """Copy the repository, add the test file, and run it with pytest in the sandbox."""
    test_path = validate_test_path(test_path)
    if len(test_code.encode()) > MAX_TEST_BYTES:
        raise SandboxError(f"test code is larger than {MAX_TEST_BYTES // 1000} kB")
    repo = Path(repo_path).expanduser().resolve()
    if not repo.is_dir():
        raise SandboxError(f"repository path is not a directory: {repo_path}")
    sha = hashlib.sha256(test_code.encode()).hexdigest()
    started = time.perf_counter()

    def result(outcome: Outcome, exit_code: int | None, output: str) -> SandboxResult:
        r = SandboxResult(
            outcome=outcome, exit_code=exit_code, tests=parse_tests(output), output=_trim(output),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            blocked=classify_blocked(output) if outcome != "passed" else [],
            test_path=test_path, test_sha256=sha, revision=revision,
        )  # fmt: skip
        r.evidence_id = r.evidence().evidence_id
        return r

    if not docker_available():
        return result("unavailable", None, "docker is not available on this machine")
    ensure_image(image)
    work = _prepare_copy(repo, test_code, test_path)
    name = f"gk-sandbox-{uuid.uuid4().hex[:12]}"
    try:
        proc = subprocess.run(
            docker_command(name, work, test_path, image),
            capture_output=True, text=True, timeout=timeout, check=False,
        )  # fmt: skip
        # The docker CLI keeps the host environment (it needs it to find the daemon);
        # the container gets only the --env values in docker_command.
    except subprocess.TimeoutExpired as exc:
        subprocess.run(["docker", "kill", name], capture_output=True, timeout=30, check=False)
        partial = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return result("timeout", None, partial + f"\n[timed out after {timeout:.0f}s]")
    finally:
        shutil.rmtree(work.parent, ignore_errors=True)
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0:
        return result("passed", 0, output)
    if proc.returncode == 1:
        return result("failed", 1, output)
    return result("error", proc.returncode, output)
