"""One review run on disk: begin (prepare revisions), gather evidence, finalize.

``begin`` resolves the base and head revisions, writes the diff, and checks
both revisions out as detached worktrees under ``.gatekeeper/work/``.
``finalize`` re-derives every deterministic tool result for the change,
adds the sandbox test runs recorded during this run, verifies the agent's
candidate findings against that evidence and writes the outputs.
"""

from __future__ import annotations

import json
import shutil
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from gatekeeper.changes import ChangeInputError, git, load_change
from gatekeeper.evidence import EvidenceItem, dedupe
from gatekeeper.findings import Finding, ReviewResult, Usage
from gatekeeper.hooks.trace import read_ledger
from gatekeeper.mcp_server import adapters
from gatekeeper.verify import verify

STATE_DIR = Path(".gatekeeper")
WORK_DIR = STATE_DIR / "work"
RUN_FILE = STATE_DIR / "run.json"
MAX_RUN_AGE = timedelta(hours=3)


class RunState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    started_at: str
    repo: str
    base_ref: str
    head_ref: str
    patch_path: str
    base_dir: str
    head_dir: str
    coverage_path: str | None = None
    finished_at: str | None = None

    def is_current(self) -> bool:
        started = datetime.fromisoformat(self.started_at)
        return self.finished_at is None and datetime.now(UTC) - started < MAX_RUN_AGE


def _rev(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


def _worktree(repo: Path, path: Path, sha: str) -> None:
    if (path / ".git").exists():
        git(repo, "worktree", "remove", "--force", str(path))
    elif path.exists():
        shutil.rmtree(path)
    git(repo, "worktree", "prune")
    git(repo, "worktree", "add", "--detach", "--force", str(path), sha, timeout=300)


def begin(root: Path, base: str, head: str = "HEAD", *, coverage_path: str | None = None,
          merge_base: bool = True) -> RunState:  # fmt: skip
    """Prepare a review of ``base...head`` in ``root``; returns and saves the run state."""
    root = root.resolve()
    head_sha = _rev(root, head)
    base_sha = _rev(root, base)
    if merge_base:
        base_sha = git(root, "merge-base", base_sha, head_sha).decode().strip() or base_sha
    work = root / WORK_DIR
    work.mkdir(parents=True, exist_ok=True)
    patch = git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "-M", base_sha, head_sha, timeout=120)
    if not patch.strip():
        raise ChangeInputError(f"no changes between {base} and {head}")
    patch_path = work / "change.patch"
    patch_path.write_bytes(patch)
    _worktree(root, work / "base", base_sha)
    _worktree(root, work / "head", head_sha)
    for stale in ("candidates.json",):
        (work / stale).unlink(missing_ok=True)
    state = RunState(
        started_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
        repo=str(root), base_ref=base_sha, head_ref=head_sha, patch_path=str(patch_path),
        base_dir=str(work / "base"), head_dir=str(work / "head"), coverage_path=coverage_path,
    )  # fmt: skip
    (root / RUN_FILE).write_text(state.model_dump_json(indent=2))
    return state


def load_state(root: Path) -> RunState | None:
    path = root / RUN_FILE
    if not path.is_file():
        return None
    try:
        state = RunState.model_validate_json(path.read_text())
    except ValueError:
        return None
    return state if state.is_current() else None


def gather_evidence(
    root: Path, state: RunState, extra: Sequence[EvidenceItem] = ()
) -> tuple[list[EvidenceItem], set[str]]:
    """All deterministic tool results for the run's change, plus test runs recorded since it began."""
    change = load_change(state.head_dir if Path(state.head_dir).is_dir() else root,
                         patch_path=state.patch_path, base_ref=state.base_ref,
                         coverage_path=state.coverage_path)  # fmt: skip
    items = adapters.all_evidence(change)
    items += [e for e in read_ledger(root, since=state.started_at) if e.tool == "run_tests"]
    items += [e for e in extra if e.tool == "run_tests"]
    return dedupe(items), adapters.changed_files(change)


def finalize(
    root: Path,
    state: RunState,
    candidates: list[Finding],
    *,
    usage: Usage | None = None,
    extra_evidence: Sequence[EvidenceItem] = (),
    stop_reason: str | None = None,
    warnings: list[str] | None = None,
) -> ReviewResult:
    """Verify the candidates against freshly gathered evidence and assemble the result."""
    evidence, changed = gather_evidence(root, state, extra_evidence)
    counts = Counter(f.id for f in candidates)
    numbered = [
        f if f.id and counts[f.id] == 1 else f.model_copy(update={"id": f"F{i}"})
        for i, f in enumerate(candidates, start=1)
    ]
    checked = verify(numbered, evidence, changed_files=changed)
    cited = {eid for f in checked for eid in f.evidence_ids}
    return ReviewResult(
        repo=state.repo, base_ref=state.base_ref, head_ref=state.head_ref, findings=checked,
        evidence=[e for e in evidence if e.evidence_id in cited], usage=usage or Usage(),
        stop_reason=stop_reason, warnings=warnings or [],
    )  # fmt: skip


def mark_finished(root: Path, state: RunState) -> None:
    done = state.model_copy(update={"finished_at": datetime.now(UTC).isoformat(timespec="milliseconds")})
    (root / RUN_FILE).write_text(done.model_dump_json(indent=2))


def read_candidates(path: Path) -> list[Finding]:
    data = json.loads(path.read_text())
    raw = data.get("findings", []) if isinstance(data, dict) else data
    return [Finding.model_validate(f) for f in raw]
