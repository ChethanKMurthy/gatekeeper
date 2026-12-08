"""Systems under evaluation.

* ``changeguard``: ChangeGuard's deterministic rules, no model.
* ``builtin-review``: Claude Code run headless with its built-in ``/code-review``
  on the case prepared as a git repository.
* ``gatekeeper``: the Agent SDK pipeline in :mod:`gatekeeper.review`.

Model-backed systems go through :class:`RecordingStore`: replay by default,
fresh calls only with ``--live``.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from changeguard.evaluation.dataset import Case
from changeguard.evaluation.matching import Prediction
from changeguard.evaluation.systems import ChangeGuardSystem

from gatekeeper.evals.cases import BASE_BRANCH, CHANGE_BRANCH, case_dir, prepare_case_repo
from gatekeeper.evals.recordings import RecordingStore, ReplayMissError
from gatekeeper.findings import Finding, ReviewResult
from gatekeeper.settings import Settings

BUILTIN_PROMPT = "/code-review"
BUILTIN_TIMEOUT = 900


@dataclass(slots=True)
class RunOutput:
    predictions: list[Prediction]
    duration_ms: float = 0.0
    cost_usd: float = 0.0
    error: str | None = None
    claims: int = 0
    rejected: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


class EvalSystem(Protocol):
    name: str
    description: str
    uses_model: bool

    def run(self, case: Case) -> RunOutput: ...


def prediction_from_finding(f: Finding, index: int) -> Prediction:
    start, end = min(f.lines), max(f.lines)
    return Prediction(f.id or f"F{index}", f"GK-{f.category}", f.category, "ai", f.severity, "medium",
                      f.file, start, end, f.claim[:120])  # fmt: skip


class ChangeGuardOnly:
    name = "changeguard"
    description = "ChangeGuard deterministic and heuristic rules, no model"
    uses_model = False

    def __init__(self) -> None:
        self._system = ChangeGuardSystem()

    def run(self, case: Case) -> RunOutput:
        out = self._system.run(case)
        return RunOutput(out.predictions, out.duration_ms, 0.0, out.error, claims=len(out.predictions))


class GatekeeperSystem:
    uses_model = True

    def __init__(self, store: RecordingStore, settings: Settings | None = None, name: str = "gatekeeper",
                 description: str = "Gatekeeper agent pipeline (scout, repro, verifier, verify())") -> None:  # fmt: skip
        self.store = store
        self.settings = settings or Settings()
        self.name = name
        self.description = description

    def config(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self.settings).items() if k not in ("max_seconds",)}

    def run(self, case: Case) -> RunOutput:
        directory = case_dir(case)
        key = self.store.key(self.name, self.config(), directory)
        try:
            recorded = self.store.fetch(self.name, case.id, key)
        except ReplayMissError as exc:
            return RunOutput([], error=str(exc))
        if recorded is None:
            recorded = self._live(case)
            self.store.put(self.name, case.id, key, recorded)
        if recorded.get("error"):
            return RunOutput([], recorded.get("duration_ms", 0.0), recorded.get("cost_usd", 0.0), recorded["error"])
        result = ReviewResult.model_validate(recorded["result"])
        verified = result.verified()
        return RunOutput(
            [prediction_from_finding(f, i) for i, f in enumerate(verified, start=1)],
            duration_ms=result.usage.duration_ms, cost_usd=result.usage.cost_usd,
            claims=len(result.findings), rejected=len(result.rejected()),
        )  # fmt: skip

    def _live(self, case: Case) -> dict[str, Any]:
        from gatekeeper.review import review

        directory = case_dir(case)
        repo = prepare_case_repo(directory)
        coverage = directory / "coverage.xml"
        started = time.perf_counter()
        try:
            result = review(repo, BASE_BRANCH, CHANGE_BRANCH, self.settings,
                            coverage_path=str(coverage) if coverage.exists() else None)  # fmt: skip
        except Exception as exc:  # an evaluation records failures, it does not abort
            return {"error": f"{type(exc).__name__}: {exc}", "duration_ms": (time.perf_counter() - started) * 1000}
        finally:
            shutil.rmtree(repo, ignore_errors=True)
        return {"result": json.loads(result.model_dump_json())}


# -- built-in /code-review --------------------------------------------------------------------------

_LOCATION = re.compile(r"`?(?P<file>(?:[\w.-]+/)*[\w.-]+\.(?:py|pyi|js|jsx|ts|tsx|sql|json|toml|ya?ml))`?"
                       r"(?::|\s+line\s+|\s*\(line\s+|#L)(?P<start>\d{1,6})(?:\s*[-–]\s*L?(?P<end>\d{1,6}))?")  # fmt: skip
_CATEGORY_WORDS: list[tuple[str, tuple[str, ...]]] = [
    ("secret_exposure", ("secret", "credential", "api key", "hard-coded key", "hardcoded key", "token")),
    ("data_migration", ("migration", "drop column", "drop_column", "drop table", "drops the", "schema")),
    (
        "security",
        (
            "injection",
            "xss",
            "innerhtml",
            "eval(",
            "pickle",
            "yaml.load",
            "shell=true",
            "tls",
            "certificate",
            "verify=false",
            "deserializ",
            "security",
            "unsafe",
        ),
    ),
    (
        "breaking_change",
        (
            "typeerror",
            "signature",
            "no longer accepts",
            "removed parameter",
            "caller",
            "call site",
            "breaking",
            "keyword argument",
            "positional",
        ),
    ),
    ("test_integrity", ("skip", ".only", "assert", "test removed", "deleted test", "disabled test")),
    ("error_handling", ("except", "swallow", "error handling", "catch", "exception")),
    ("concurrency", ("await", "async", "blocking", "event loop", "race", "foreach")),
    ("dependency", ("dependency", "package.json", "requirements", "version bump", "pyproject")),
    ("logic_change", ("off-by-one", "boundary", "condition", "inverted", "<=", ">=", "comparison", "threshold")),
    ("test_gap", ("no test", "untested", "not covered", "coverage")),
]


def classify(text: str) -> str:
    lowered = text.lower()
    for category, words in _CATEGORY_WORDS:
        if any(w in lowered for w in words):
            return category
    return "correctness"


def parse_builtin_findings(text: str) -> list[Prediction]:
    """Findings from /code-review's report: one per file:line mention, classified by its paragraph."""
    preds: list[Prediction] = []
    seen: set[tuple[str, int]] = set()
    paragraphs = re.split(r"\n\s*\n|\n(?=\s*(?:\d+\.|[-*]|#{1,4})\s)", text)
    for para in paragraphs:
        for m in _LOCATION.finditer(para):
            start = int(m.group("start"))
            end = int(m.group("end")) if m.group("end") else start
            key = (m.group("file"), start)
            if key in seen:
                continue
            seen.add(key)
            preds.append(Prediction(f"B{len(preds) + 1}", "BUILTIN", classify(para), "ai", "medium", "medium",
                                    m.group("file"), start, max(start, end), " ".join(para.split())[:120]))  # fmt: skip
            break  # one finding per paragraph: further locations in it are context
    return preds


class BuiltinCodeReview:
    name = "builtin-review"
    description = "Claude Code headless with the built-in /code-review"
    uses_model = True

    def __init__(self, store: RecordingStore, *, max_turns: int = 30, claude_bin: str = "claude") -> None:
        self.store = store
        self.max_turns = max_turns
        self.claude_bin = claude_bin

    def run(self, case: Case) -> RunOutput:
        directory = case_dir(case)
        key = self.store.key(self.name, {"prompt": BUILTIN_PROMPT, "max_turns": self.max_turns}, directory,
                             prompts=False)  # fmt: skip
        try:
            recorded = self.store.fetch(self.name, case.id, key)
        except ReplayMissError as exc:
            return RunOutput([], error=str(exc))
        if recorded is None:
            recorded = self._live(directory)
            self.store.put(self.name, case.id, key, recorded)
        if recorded.get("error"):
            return RunOutput(
                [], float(recorded.get("duration_ms", 0)), float(recorded.get("cost_usd", 0)), recorded["error"]
            )
        preds = parse_builtin_findings(str(recorded.get("result", "")))
        return RunOutput(preds, float(recorded.get("duration_ms", 0)), float(recorded.get("total_cost_usd", 0) or 0),
                         claims=len(preds))  # fmt: skip

    def _live(self, directory: Path) -> dict[str, Any]:
        repo = prepare_case_repo(directory)
        try:
            # /code-review reviews the current diff: put the change back as uncommitted work on main.
            subprocess.run(["git", "checkout", "-q", BASE_BRANCH], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                ["git", "checkout", "-q", CHANGE_BRANCH, "--", "."], cwd=repo, check=True, capture_output=True
            )
            subprocess.run(["git", "reset", "-q"], cwd=repo, check=True, capture_output=True)
            argv = [self.claude_bin, "-p", BUILTIN_PROMPT, "--output-format", "json", "--max-turns", str(self.max_turns),
                    "--permission-mode", "dontAsk", "--allowedTools", "Read Grep Glob Bash(git diff:*) Bash(git status:*)"]  # fmt: skip
            started = time.perf_counter()
            proc = subprocess.run(argv, cwd=repo, capture_output=True, text=True, timeout=BUILTIN_TIMEOUT, check=False)
            elapsed = (time.perf_counter() - started) * 1000
            try:
                data: dict[str, Any] = json.loads(proc.stdout)
            except json.JSONDecodeError:
                return {"error": f"claude exited {proc.returncode}: {proc.stderr[-400:]}", "duration_ms": elapsed}
            data.setdefault("duration_ms", elapsed)
            return {
                k: data.get(k) for k in ("result", "total_cost_usd", "duration_ms", "num_turns", "usage", "is_error")
            }
        except subprocess.TimeoutExpired:
            return {"error": f"timed out after {BUILTIN_TIMEOUT}s", "duration_ms": BUILTIN_TIMEOUT * 1000}
        finally:
            shutil.rmtree(repo, ignore_errors=True)
