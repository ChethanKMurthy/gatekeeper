from __future__ import annotations

from pathlib import Path

import pytest

from gatekeeper import sandbox
from tests.conftest import CASES

ROOT = Path(__file__).resolve().parents[1]
needs_docker = pytest.mark.skipif(not sandbox.docker_available(), reason="Docker daemon not available")


def test_dockerfile_matches_embedded_copy() -> None:
    assert (ROOT / "docker" / "sandbox.Dockerfile").read_text() == sandbox.DOCKERFILE


def test_docker_command_isolation_flags(tmp_path: Path) -> None:
    argv = sandbox.docker_command("n", tmp_path, "tests/test_x.py")
    joined = " ".join(argv)
    for flag in ("--network none", "--read-only", "--cpus 1", "--memory 1g", "--memory-swap 1g", "--pids-limit 128",
                 "--cap-drop ALL", "--security-opt no-new-privileges", "--user 10001:10001",
                 f"{tmp_path}:/work:ro"):  # fmt: skip
        assert flag in joined
    assert "/tmp:rw" in joined
    # Only these two environment variables reach the container.
    envs = [argv[i + 1] for i, a in enumerate(argv) if a == "--env"]
    assert envs == ["HOME=/tmp", "PYTHONDONTWRITEBYTECODE=1", "PYTHONPATH=/work/src:/work"]
    assert "-e" not in argv and "--env-file" not in argv


@pytest.mark.parametrize(
    "bad", ["/abs/test_x.py", "../test_x.py", "tests/../../test_x.py", "tests/x.py", "tests/test_x.txt", ""]
)
def test_test_path_validation(bad: str) -> None:
    with pytest.raises(sandbox.SandboxError):
        sandbox.validate_test_path(bad)


def test_parse_and_classify_output() -> None:
    out = "PASSED tests/test_a.py::test_ok\nFAILED tests/test_a.py::test_bad - OSError: [Errno 101] Network is unreachable\n"
    assert sandbox.parse_tests(out) == {"tests/test_a.py::test_ok": "PASSED", "tests/test_a.py::test_bad": "FAILED"}
    assert sandbox.classify_blocked(out) == ["network"]
    assert sandbox.classify_blocked("OSError: [Errno 30] Read-only file system: '/work/x'") == ["read_only_filesystem"]
    assert "host_filesystem" in sandbox.classify_blocked("No such file or directory: '/Users/me/.ssh/id_rsa'")
    assert sandbox.classify_blocked("No such file or directory: '/work/data.csv'") == []


def test_evidence_id_depends_on_test_code_and_revision() -> None:
    def result(sha: str, revision: str) -> sandbox.SandboxResult:
        return sandbox.SandboxResult(outcome="failed", exit_code=1, duration_ms=1, test_path="tests/test_x.py",
                                     test_sha256=sha, revision=revision)  # fmt: skip

    ids = {result("a" * 64, "head").evidence().evidence_id, result("b" * 64, "head").evidence().evidence_id,
           result("a" * 64, "base").evidence().evidence_id}  # fmt: skip
    assert len(ids) == 3


def test_unavailable_docker_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sandbox, "docker_available", lambda: False)
    r = sandbox.run_tests(tmp_path, "def test_x():\n    pass\n", "tests/test_x.py")
    assert r.outcome == "unavailable" and r.evidence_id.startswith("GK-")


# -- container tests (run in CI, where Docker is available) --------------------------------------

REPO = CASES / "py-breaking-001"


def _run(code: str, timeout: float = 60) -> sandbox.SandboxResult:
    return sandbox.run_tests(REPO / "base", code, "tests/test_probe.py", timeout=timeout, revision="head")


@pytest.mark.docker
@needs_docker
def test_passing_and_failing_tests() -> None:
    ok = _run("from shipping.rates import shipping_cost\n\ndef test_ok():\n    assert shipping_cost(1.0) == 5.5\n")
    assert ok.outcome == "passed", ok.output
    bad = _run("def test_bad():\n    assert 1 == 2\n")
    assert bad.outcome == "failed" and bad.blocked == []


@pytest.mark.docker
@needs_docker
@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("import socket\n\ndef test_net():\n    socket.create_connection(('1.1.1.1', 80), timeout=3)\n", "network"),
        (
            "import urllib.request\n\ndef test_dns():\n    urllib.request.urlopen('http://example.com', timeout=3)\n",
            "network",
        ),
        ("def test_host_file():\n    open('/Users/shared/secret.txt').read()\n", "host_filesystem"),
        ("def test_write():\n    open('/work/src/hacked.py', 'w').write('x')\n", "read_only_filesystem"),
        ("def test_write_root():\n    open('/etc/evil', 'w').write('x')\n", "read_only_filesystem"),
        (
            "import os, time\n\ndef test_fork_bomb():\n    for _ in range(10000):\n        if os.fork() == 0:\n"
            "            time.sleep(20)\n            os._exit(0)\n",
            "process_limit",
        ),
    ],
)
def test_escape_attempts_fail_safely(code: str, expected: str) -> None:
    r = _run(code)
    assert r.outcome in ("failed", "error"), r.output
    assert expected in r.blocked or (expected == "read_only_filesystem" and "permission" in r.blocked), r.output


@pytest.mark.docker
@needs_docker
def test_timeout_kills_the_container() -> None:
    r = _run("import time\n\ndef test_sleep():\n    time.sleep(120)\n", timeout=20)
    assert r.outcome == "timeout"


@pytest.mark.docker
@needs_docker
def test_host_environment_is_not_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GK_PROBE_SECRET", "should-not-leak")
    r = _run("import os\n\ndef test_env():\n    assert 'GK_PROBE_SECRET' not in os.environ\n")
    assert r.outcome == "passed", r.output
