"""Mine bug-introducing changes from public repositories, and turn them into cases.

The approach follows SZZ: find commits whose message suggests a bug fix, take
the lines the fix deleted or modified, and ``git blame`` them in the fix's
parent to find the commit that introduced them. A pair is kept when the
introducing change is small (under ``MAX_CHANGED_LINES``), touches Python and
the repository has a test suite. Pure refactors (renames, moves, formatting)
from the same repositories become negative-control candidates.

Nothing here labels a case: :func:`make_case` writes ``case.yaml`` with no
labels and the ``unlabelled`` tag, and the evaluation skips such cases until
a person labels them (``scripts/label_helper.py``).
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import tarfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

MAX_CHANGED_LINES = 300
FIX_PATTERN = r"\b(fix(e[sd])?|bug|regression|crash(es|ed)?|broken|incorrect|wrong)\b"
REFACTOR_PATTERN = re.compile(
    r"(?i)\b(refactor\w*|renam\w+|mov(e|ed|es) |reformat\w*|format(ting)?|style|lint|cleanup|clean up|typo)\b"
)
_FIX_RE = re.compile(r"(?i)" + FIX_PATTERN)
ALLOWED_LICENSES = ("MIT", "Apache-2.0")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
UNLABELLED = "unlabelled"


def git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, capture_output=True,
                          text=True, errors="replace", check=False)  # fmt: skip
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout


def detect_license(repo: Path) -> str | None:
    for name in ("LICENSE", "LICENSE.txt", "LICENSE.md", "LICENCE", "COPYING"):
        path = repo / name
        if path.is_file():
            text = path.read_text(errors="replace")
            if re.search(r"Apache License,?\s+Version 2\.0", text):
                return "Apache-2.0"
            if re.search(r"Permission is hereby granted, free of charge", text):
                return "MIT"
            return "other"
    return None


def license_file(repo: Path) -> Path | None:
    for name in ("LICENSE", "LICENSE.txt", "LICENSE.md", "LICENCE", "COPYING"):
        if (repo / name).is_file():
            return repo / name
    return None


def has_test_suite(repo: Path) -> bool:
    files = git(repo, "ls-files").splitlines()
    return any(re.search(r"(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$)", f) for f in files)


def is_test_path(path: str) -> bool:
    return bool(re.search(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$|conftest\.py$", path))


@dataclass(slots=True)
class Candidate:
    repo: str
    license: str
    kind: str  # "bug" or "negative"
    introducing_commit: str
    fixing_commit: str | None
    subject: str
    files: list[str]
    changed_lines: int
    fix_diff: str = ""
    blamed_lines: int = 0
    notes: list[str] = field(default_factory=list)


def changed_lines(repo: Path, commit: str) -> tuple[int, list[str]]:
    total, files = 0, []
    for line in git(repo, "show", "--numstat", "--format=", commit).splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        if added == "-":
            continue  # binary
        total += int(added) + int(deleted)
        files.append(path)
    return total, files


def old_ranges(diff: str) -> dict[str, list[tuple[int, int]]]:
    """Per file, the line ranges of the old side that a diff deleted or modified."""
    out: dict[str, list[tuple[int, int]]] = {}
    current: str | None = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            current = line[6:] if line.startswith("--- a/") else None
        elif line.startswith("@@") and current:
            m = _HUNK.match(line)
            if m:
                start, count = int(m.group(1)), int(m.group(2) or "1")
                if count > 0:
                    out.setdefault(current, []).append((start, start + count - 1))
    return out


def blame_origin(repo: Path, fix: str, ranges: dict[str, list[tuple[int, int]]]) -> tuple[str | None, int]:
    votes: Counter[str] = Counter()
    for path, spans in ranges.items():
        for start, end in spans:
            out = git(repo, "blame", "-l", "-s", "-L", f"{start},{end}", f"{fix}^", "--", path, check=False)
            for line in out.splitlines():
                sha = line.split(" ", 1)[0].lstrip("^")
                if line.startswith("^") or not re.fullmatch(r"[0-9a-f]{40}", sha):
                    continue  # boundary commit: the line predates the history we have
                votes[sha] += 1
    if not votes:
        return None, 0
    sha, count = votes.most_common(1)[0]
    return sha, count


def _commits(repo: Path, pattern: str, limit: int) -> Iterator[tuple[str, str]]:
    """Non-merge commits whose subject matches ``pattern`` (a Python regex, applied case-insensitively).

    git's own --grep regex flavour differs between platforms (no ``\\b`` on BSD), so filtering
    happens here instead.
    """
    regex = re.compile(pattern, re.IGNORECASE)
    out = git(repo, "log", "--no-merges", "-n5000", "--format=%H%x00%s")
    found = 0
    for line in out.splitlines():
        sha, _, subject = line.partition("\x00")
        if regex.search(subject):
            yield sha, subject
            found += 1
            if found >= limit:
                return


def mine_repo(repo: Path, name: str, *, max_fixes: int = 400, max_lines: int = MAX_CHANGED_LINES) -> list[Candidate]:
    """Bug-introducing candidates from one repository (empty if its licence or tests disqualify it)."""
    lic = detect_license(repo)
    if lic not in ALLOWED_LICENSES or not has_test_suite(repo):
        return []
    found: dict[str, Candidate] = {}
    for fix, subject in _commits(repo, FIX_PATTERN, max_fixes):
        diff = git(repo, "show", "-U0", "--format=", "--no-renames", fix, "--", "*.py", check=False)
        ranges = {p: r for p, r in old_ranges(diff).items() if p.endswith(".py") and not is_test_path(p)}
        if not ranges:
            continue
        origin, blamed = blame_origin(repo, fix, ranges)
        if origin is None or origin in found:
            continue
        size, files = changed_lines(repo, origin)
        if not 0 < size < max_lines or not any(f.endswith(".py") for f in files):
            continue
        parents = git(repo, "rev-list", "--parents", "-n1", origin).split()
        if len(parents) != 2:
            continue  # root or merge commit: no single base revision
        intro_subject = git(repo, "log", "-1", "--format=%s", origin).strip()
        found[origin] = Candidate(name, lic or "", "bug", origin, fix, intro_subject, files, size,
                                  fix_diff=git(repo, "show", "--format=", fix), blamed_lines=blamed,
                                  notes=[f"fixed by: {subject}"])  # fmt: skip
    return list(found.values())


def mine_negatives(repo: Path, name: str, *, limit: int = 20, max_lines: int = MAX_CHANGED_LINES) -> list[Candidate]:
    lic = detect_license(repo)
    if lic not in ALLOWED_LICENSES:
        return []
    out: list[Candidate] = []
    pattern = r"\b(refactor|rename|move|reformat|format|cleanup|clean up|style)\b"
    for sha, subject in _commits(repo, pattern, 500):
        if _FIX_RE.search(subject) or not REFACTOR_PATTERN.search(subject):
            continue
        size, files = changed_lines(repo, sha)
        if not 0 < size < max_lines or not files or not all(f.endswith(".py") for f in files):
            continue
        if len(git(repo, "rev-list", "--parents", "-n1", sha).split()) != 2:
            continue
        out.append(Candidate(name, lic or "", "negative", sha, None, subject, files, size))
        if len(out) >= limit:
            break
    return out


def write_candidates(path: Path, candidates: list[Candidate]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        for c in candidates:
            fh.write(json.dumps(asdict(c)) + "\n")


def read_candidates(path: Path) -> list[Candidate]:
    return [Candidate(**json.loads(line)) for line in path.read_text().splitlines() if line.strip()]


def _extract(repo: Path, rev: str, dest: Path, max_bytes: int = 2_000_000) -> None:
    data = subprocess.run(["git", "archive", "--format=tar", rev], cwd=repo, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            if not member.isfile() or member.size > max_bytes:
                continue
            target = dest / member.name
            if not target.resolve().is_relative_to(dest.resolve()):
                continue  # never follow paths out of the case directory
            target.parent.mkdir(parents=True, exist_ok=True)
            fh = tar.extractfile(member)
            if fh is not None:
                target.write_bytes(fh.read())


def case_id_for(c: Candidate) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", c.repo.split("/")[-1].lower()).strip("-")[:24]
    prefix = "mn-neg" if c.kind == "negative" else "mn"
    return f"{prefix}-{slug}-{c.introducing_commit[:8]}"


def make_case(c: Candidate, repo: Path, cases_dir: Path) -> Path:
    """Write a case folder (base/, head/, change.patch, case.yaml without labels). Never overwrites."""
    case_id = case_id_for(c)
    directory = cases_dir / case_id
    if directory.exists():
        raise FileExistsError(f"case {case_id} already exists; existing cases are never modified")
    directory.mkdir(parents=True)
    sha = c.introducing_commit
    _extract(repo, f"{sha}^", directory / "base")
    _extract(repo, sha, directory / "head")
    patch = subprocess.run(["git", "diff", "--no-color", "--no-ext-diff", f"{sha}^", sha], cwd=repo,
                           capture_output=True, check=True).stdout  # fmt: skip
    (directory / "change.patch").write_bytes(patch)
    if c.fix_diff:
        (directory / "fix.patch").write_text(c.fix_diff)
    lic = license_file(repo)
    if lic is not None:
        (directory / "UPSTREAM_LICENSE").write_text(lic.read_text(errors="replace"))
    meta = {
        "id": case_id,
        "title": c.subject[:120],
        "split": "holdout",
        "language": "python",
        "difficulty": "medium",
        "mode": "full_context",
        "source": f"mined: {c.repo}@{sha[:12]} ({c.license})"
        + (f"; fixed in {c.fixing_commit[:12]}" if c.fixing_commit else ""),
        "description": "; ".join(c.notes) or c.subject,
        "tags": ["mined", UNLABELLED] + (["negative-control"] if c.kind == "negative" else []),
        "negative": False,
        "expected": [],
        "acceptable": [],
    }
    (directory / "case.yaml").write_text(yaml.safe_dump(meta, sort_keys=False, allow_unicode=True))
    return directory
