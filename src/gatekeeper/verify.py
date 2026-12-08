"""Grounding check for review findings.

A finding is accepted only when the evidence it cites supports it. It is
rejected (never repaired) when it

* cites no evidence ids, or cites ids no tool produced;
* is filed against a file that is neither in the change nor in any evidence,
  or mentions such a file in its claim;
* is not anchored: no cited evidence item lies in the finding's file with a
  line range overlapping the finding's lines (within ``LINE_TOLERANCE``);
  this is what stops a real but irrelevant evidence id from carrying a claim;
* mentions line numbers outside the ranges of the evidence it cites;
* states a number that appears nowhere in the evidence (numbers are compared
  after normalising thousands separators, trailing zeros and percentages);
* asserts that tests passed or failed without citing a ``run_tests`` result;
* claims a confirmed reproduction that the cited test runs do not show
  (failing on head and passing on base, for the same test file contents).

The rules follow ChangeGuard's grounding verifier for model output.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath

from gatekeeper.evidence import EvidenceItem
from gatekeeper.findings import Finding

LINE_TOLERANCE = 3
_PATH = re.compile(
    r"(?<![\w/.-])((?:[\w.-]+/)*[\w-][\w.-]*\.(?:py|pyi|js|jsx|mjs|cjs|ts|tsx|sql|json|toml|ya?ml|cfg|ini|txt|go|rs|java|rb|sh))(?![\w/])"
)
_LINE_REF = re.compile(
    r"(?i)\blines?\s+(\d{1,6})(?:\s*(?:-|–|to|through|and)\s*(\d{1,6}))?"
    r"|[\w/.-]+\.[a-z]{1,4}:(\d{1,6})(?:-(\d{1,6}))?\b"
)
# A standalone number: not part of an identifier, version string or path.
_NUMBER = re.compile(r"(?<![\w.$/-])[-+]?(\d{1,3}(?:[,_]\d{3})+|\d+)(\.\d+)?(\s*%|\s*percent\b)?(?![\w]|\.\d)")
_BACKTICKS = re.compile(r"`[^`]*`")
_TEST_RESULT = re.compile(
    r"(?i)\b(tests?|test suite|suite|ci|build|pipeline|pytest)\b[^.\n]{0,40}?\b(passed|passes|failed|fails|is failing|are failing|is passing|are passing|went red|is red|is green|succeeded|succeeds)\b"
)
_HEDGES = ("would", "will", "could", "may ", "might", "should", "if ", "when", "unless", "expect")
_TRIVIAL_NUMBERS = frozenset({"0", "1"})


def _normalise(integer: str, fraction: str | None) -> str:
    raw = integer.replace(",", "").replace("_", "") + (fraction or "")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return raw
    text = format(value.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def numbers_in(text: str) -> set[str]:
    """Normalised numeric values in ``text``; a percentage also yields its fraction."""
    out: set[str] = set()
    for m in _NUMBER.finditer(text):
        value = _normalise(m.group(1), m.group(2))
        out.add(value)
        if m.group(3):
            with contextlib.suppress(InvalidOperation):
                out.add(_normalise(str(Decimal(value) / 100), None))
    return out


def _claim_numbers(claim: str) -> set[str]:
    """Numbers a claim states as facts: outside code spans and outside line references."""
    prose = _BACKTICKS.sub(" ", claim)
    prose = _LINE_REF.sub(" ", prose)
    prose = _PATH.sub(" ", prose)
    return numbers_in(prose) - _TRIVIAL_NUMBERS


def _overlaps(a: tuple[int, int], b: tuple[int, int], tolerance: int = LINE_TOLERANCE) -> bool:
    return a[0] <= b[1] + tolerance and b[0] - tolerance <= a[1]


def _range(e: EvidenceItem) -> tuple[int, int] | None:
    if e.start_line is None:
        return None
    return (e.start_line, e.end_line if e.end_line is not None else e.start_line)


def _line_refs(text: str) -> list[tuple[int, int]]:
    refs: list[tuple[int, int]] = []
    for m in _LINE_REF.finditer(text):
        start = int(m.group(1) or m.group(3))
        end_text = m.group(2) or m.group(4)
        end = int(end_text) if end_text else start
        refs.append((start, max(start, end)))
    return refs


class _Pack:
    def __init__(self, evidence: Iterable[EvidenceItem], changed_files: Iterable[str]) -> None:
        self.items = {e.evidence_id: e for e in evidence}
        self.files = set(changed_files) | {e.file for e in self.items.values() if e.file}
        for e in self.items.values():
            defined_in = e.data.get("defined_in")
            if isinstance(defined_in, str):
                self.files.add(defined_in)
        self.basenames = {PurePosixPath(p).name for p in self.files}
        corpus: set[str] = set()
        for e in self.items.values():
            corpus |= numbers_in(e.text())
            corpus |= numbers_in(e.message)
            if e.start_line is not None:
                corpus |= {str(n) for n in range(e.start_line, (e.end_line or e.start_line) + 1)}
        self.numbers = corpus


def _check(f: Finding, pack: _Pack) -> list[str]:
    reasons: list[str] = []
    if not f.evidence_ids:
        return ["no_evidence: the finding cites no evidence ids"]
    unknown = [e for e in f.evidence_ids if e not in pack.items]
    if unknown:
        reasons.append(f"unknown_evidence: cites {', '.join(unknown[:4])}, which no tool produced")
    cited = [pack.items[e] for e in f.evidence_ids if e in pack.items]

    if f.file not in pack.files:
        reasons.append(f"unknown_file: '{f.file}' is not part of the change or its evidence")
    for m in _PATH.finditer(f.claim):
        path = m.group(1)
        if path not in pack.files and PurePosixPath(path).name not in pack.basenames:
            reasons.append(f"unknown_file: the claim mentions '{path}', which is not part of the change")

    repro_problems = _check_repro(f, pack) if f.repro is not None and f.repro.confirmed else None
    reproduced = repro_problems == []
    lines = (min(f.lines), max(f.lines))
    same_file = [(e, r) for e in cited if e.file == f.file and (r := _range(e)) is not None]
    # A confirmed reproduction anchors the finding by itself; otherwise some cited
    # tool result must sit at the finding's location.
    if cited and not reproduced and not any(_overlaps(lines, r) for _, r in same_file):
        if same_file:
            reasons.append(
                f"lines_outside_evidence: lines {lines[0]}-{lines[1]} are outside every cited range in {f.file}"
            )
        else:
            reasons.append(f"evidence_elsewhere: no cited evidence is located in {f.file}")
    ranges = [r for e in cited if (r := _range(e)) is not None and e.tool != "run_tests"]
    for start, end in _line_refs(f.claim):
        if not any(_overlaps((start, end), r) for r in ranges):
            reasons.append(f"lines_outside_evidence: the claim mentions line {start}, outside the cited evidence")

    unsupported = sorted(_claim_numbers(f.claim) - pack.numbers)
    if unsupported:
        reasons.append(
            f"unsupported_number: states {', '.join(unsupported[:4])}, which appears nowhere in the evidence"
        )

    test_runs = [e for e in cited if e.tool == "run_tests"]
    outcome = _TEST_RESULT.search(f.claim)
    if outcome is not None and not test_runs:
        window = f.claim[max(0, outcome.start() - 25) : outcome.end()].lower()
        if not any(h in window for h in _HEDGES):
            reasons.append(f"claims_test_result: asserts '{outcome.group(0)[:60]}' without citing a test run")

    if repro_problems:
        reasons += repro_problems
    return list(dict.fromkeys(reasons))


def _check_repro(f: Finding, pack: _Pack) -> list[str]:
    assert f.repro is not None
    head = pack.items.get(f.repro.head_evidence_id or "")
    base = pack.items.get(f.repro.base_evidence_id or "")
    if head is None or base is None or head.tool != "run_tests" or base.tool != "run_tests":
        return ["repro_unconfirmed: the reproduction does not cite a head and a base test run"]
    if head.data.get("test_sha256") != base.data.get("test_sha256"):
        return ["repro_unconfirmed: the head and base runs used different test code"]
    if head.data.get("revision") != "head" or base.data.get("revision") != "base":
        return ["repro_unconfirmed: the cited runs are not one head run and one base run"]
    if head.data.get("outcome") != "failed" or base.data.get("outcome") != "passed":
        return ["repro_unconfirmed: the test must fail on head and pass on base"]
    if head.data.get("blocked"):
        return ["repro_unconfirmed: the head run failed because the sandbox blocked it"]
    return []


def verify(
    findings: list[Finding], evidence: list[EvidenceItem], *, changed_files: Iterable[str] = ()
) -> list[Finding]:
    """Mark each finding verified or rejected (with reasons) against the evidence.

    Findings already rejected stay rejected. The input list is not modified.
    """
    pack = _Pack(evidence, changed_files)
    out: list[Finding] = []
    for f in findings:
        if f.status == "rejected":
            out.append(f.model_copy(deep=True))
            continue
        reasons = _check(f, pack)
        if reasons:
            out.append(f.model_copy(update={"status": "rejected", "rejection_reasons": reasons}, deep=True))
        else:
            out.append(f.model_copy(update={"status": "verified", "rejection_reasons": []}, deep=True))
    return out
