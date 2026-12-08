"""Adapters from ChangeGuard's analysis to Gatekeeper evidence items.

Each public function takes a loaded change and returns evidence items. They
are pure with respect to their inputs: the same change always gives the same
items and the same evidence ids. The full ChangeGuard report is cached per
change so the six tools do not re-run the pipeline six times.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from changeguard.analysis.context import AnalysisContext, AnalysisOptions
from changeguard.analysis.references import RepositoryIndex
from changeguard.analysis.secrets import find_secrets
from changeguard.analysis.static_checks import Diagnostic, run_ruff
from changeguard.analysis.structure import compute_symbol_changes, index_changed_files
from changeguard.analysis.workspace import ChangedFile, build_workspace
from changeguard.cli import run_analysis
from changeguard.config import Settings
from changeguard.ingest.coverage import parse_coverage
from changeguard.ingest.prepare import prepare_input
from changeguard.languages.model import LanguageId
from changeguard.report.models import Category, Finding, Report

from gatekeeper.changes import LoadedChange
from gatekeeper.evidence import EvidenceItem

_CACHE_SIZE = 16
_report_cache: OrderedDict[str, Report] = OrderedDict()
_context_cache: OrderedDict[str, AnalysisContext] = OrderedDict()
_lock = threading.Lock()


def _settings() -> Settings:
    return Settings(ai_provider="none")


def _remember[T](cache: OrderedDict[str, T], key: str, value: T) -> T:
    with _lock:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > _CACHE_SIZE:
            cache.popitem(last=False)
    return value


def changeguard_report(change: LoadedChange) -> Report:
    """The deterministic ChangeGuard report for a change (AI synthesis off), cached."""
    with _lock:
        cached = _report_cache.get(change.key)
    if cached is not None:
        return cached
    report = run_analysis(
        _settings(), patch=change.patch.encode(), archive=change.archive or None,
        coverage=change.coverage, ai=False,
    )  # fmt: skip
    return _remember(_report_cache, change.key, report)


def analysis_context(change: LoadedChange) -> AnalysisContext:
    """Reconstructed base and head revisions with changed files indexed, cached."""
    with _lock:
        cached = _context_cache.get(change.key)
    if cached is not None:
        return cached
    prepared = prepare_input(_settings(), patch=change.patch, archive=change.archive or None, coverage=change.coverage)
    ws = build_workspace(prepared.patch, prepared.snapshot)
    ctx = AnalysisContext(patch=prepared.patch, workspace=ws, coverage=prepared.coverage, options=AnalysisOptions())
    index_changed_files(ctx)
    return _remember(_context_cache, change.key, ctx)


def _finding_item(tool: str, f: Finding, report: Report) -> EvidenceItem:
    evidence = report.evidence_by_id()
    excerpts = [
        {"title": e.title, "excerpt": e.excerpt, "file": e.file, "start_line": e.start_line,
         "end_line": e.end_line, "side": e.side}
        for eid in f.evidence_ids
        if (e := evidence.get(eid)) is not None
    ][:4]  # fmt: skip
    return EvidenceItem.make(
        tool,
        f.rule_id,
        f"{f.severity.value} {f.category.value}: {f.title}. {f.description}",
        file=f.location.file,
        start_line=f.location.start_line,
        end_line=f.location.end_line,
        data={
            "category": f.category.value,
            "severity": f.severity.value,
            "confidence": f.confidence.value,
            "kind": f.kind.value,
            "symbol": f.location.symbol,
            "failure_scenario": f.failure_scenario,
            "evidence": excerpts,
        },
    )


def analyze_change(change: LoadedChange) -> list[EvidenceItem]:
    """All ChangeGuard findings for the change, one evidence item per finding.

    Edge cases: an empty or unparsable diff raises ``ChangeGuardError``; binary
    and deleted files produce only the findings ChangeGuard itself reports
    (for example deleted tests); renamed files are reported under the new path.
    """
    report = changeguard_report(change)
    return [_finding_item("analyze_change", f, report) for f in report.findings]


@dataclass(frozen=True, slots=True)
class _Changed:
    file: str
    qualname: str
    change: str
    symbol: Any


def find_callers(change: LoadedChange, symbol: str | None = None) -> list[EvidenceItem]:
    """Call sites in the head revision of every changed function or method.

    ``symbol`` narrows the search to one changed symbol (by name or qualified
    name). Removed functions are searched by their old definition, so callers
    left behind by a removal are reported. Needs a repository snapshot; in
    diff-only mode it returns nothing.
    """
    ctx = analysis_context(change)
    if not ctx.full_context:
        return []
    changed: list[_Changed] = []
    for sc in compute_symbol_changes(ctx):
        if sc.kind not in ("function", "method", "class"):
            continue
        sym = sc.after if sc.after is not None else sc.before
        if sym is None:
            continue
        if symbol is not None and symbol not in (sc.name, sc.qualname):
            continue
        changed.append(_Changed(sc.file, sc.qualname, sc.change, sym))
    if not changed:
        return []
    repo = ctx.repo_index if isinstance(ctx.repo_index, RepositoryIndex) else RepositoryIndex(ctx)
    ctx.repo_index = repo
    items: list[EvidenceItem] = []
    for c in changed:
        for ref in repo.references(c.symbol, defined_in=c.file):
            if ref.kind != "call" or ref.call is None:
                continue
            if ref.file == c.file and c.symbol.start_line <= ref.line <= c.symbol.end_line:
                continue  # recursion inside the changed definition itself
            items.append(
                EvidenceItem.make(
                    "find_callers",
                    f"caller:{c.qualname}",
                    f"`{ref.call.text.strip()[:160]}` calls {c.change} symbol `{c.qualname}` "
                    f"({ref.resolution.replace('_', ' ')})",
                    file=ref.file,
                    start_line=ref.call.line,
                    end_line=ref.call.end_line,
                    data={
                        "callee": c.qualname,
                        "defined_in": c.file,
                        "symbol_change": c.change,
                        "resolution": ref.resolution,
                        "enclosing": ref.call.enclosing,
                        "positional_args": ref.call.positional,
                        "keyword_args": list(ref.call.keywords),
                        "awaited": ref.call.awaited,
                    },
                )
            )
    return items


def _ranges(lines: list[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for n in sorted(lines):
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def changed_line_coverage(change: LoadedChange) -> list[EvidenceItem]:
    """For each changed file, which added executable lines the coverage report says ran.

    Returns one item per contiguous range of covered or uncovered added lines,
    and one item per changed source file the report has no data for. Without
    a coverage report it returns nothing.
    """
    if change.coverage is None:
        return []
    ctx = analysis_context(change)
    report = parse_coverage(change.coverage)
    sources = [cf for cf in ctx.files if not cf.diff.is_binary and cf.head_text is not None]
    matched, _ = report.match([cf.path for cf in sources])
    items: list[EvidenceItem] = []
    for cf in sources:
        cov = matched.get(cf.path)
        added = sorted(cf.added)
        if cov is None:
            if cf.language is not None and not cf.is_test:
                items.append(
                    EvidenceItem.make(
                        "changed_line_coverage",
                        "coverage:absent",
                        f"{cf.path} has no entry in the coverage report",
                        file=cf.path,
                        data={"added_lines": len(added)},
                    )
                )
            continue
        executable = [n for n in added if n in cov.lines]
        for state, lines in (
            ("covered", [n for n in executable if cov.lines[n] > 0]),
            ("uncovered", [n for n in executable if cov.lines[n] == 0]),
        ):
            for start, end in _ranges(lines):
                count = end - start + 1
                items.append(
                    EvidenceItem.make(
                        "changed_line_coverage",
                        f"coverage:{state}",
                        f"{count} changed executable line{'s' if count != 1 else ''} "
                        f"{'ran' if state == 'covered' else 'never ran'} in the test suite",
                        file=cf.path,
                        start_line=start,
                        end_line=end,
                        data={"state": state, "lines": count, "format": report.format},
                    )
                )
    return items


def _line_text(text: str, number: int) -> str:
    lines = text.split("\n")
    return " ".join(lines[number - 1].split()) if 0 < number <= len(lines) else ""


def _introduced(cf: ChangedFile, head: list[Diagnostic], base: list[Diagnostic]) -> list[Diagnostic]:
    """Diagnostics on head that base does not have, matched by code and line text (shift-proof)."""
    assert cf.head_text is not None
    remaining: dict[tuple[str, str], int] = {}
    for d in base:
        key = (d.code, _line_text(cf.base_text or "", d.line))
        remaining[key] = remaining.get(key, 0) + 1
    new: list[Diagnostic] = []
    for d in head:
        key = (d.code, _line_text(cf.head_text, d.line))
        if remaining.get(key, 0) > 0:
            remaining[key] -= 1
            continue
        new.append(d)
    return new


def new_lint_issues(change: LoadedChange) -> list[EvidenceItem]:
    """Ruff diagnostics present in the head revision of changed Python files but not in base.

    Pre-existing issues are never reported. Deleted and binary files are
    skipped. A file whose head no longer parses yields an ``invalid-syntax`` item.
    """
    ctx = analysis_context(change)
    items: list[EvidenceItem] = []
    for cf in ctx.files:
        if cf.language is not LanguageId.PYTHON or cf.head_text is None or cf.diff.is_binary:
            continue
        head = run_ruff(cf.head_text, cf.path)
        if head is None:
            continue
        base = run_ruff(cf.base_text, cf.old_path or cf.path) if cf.base_text is not None else []
        for d in _introduced(cf, head, base or []):
            items.append(
                EvidenceItem.make(
                    "new_lint_issues",
                    f"ruff:{d.code}",
                    d.message,
                    file=cf.path,
                    start_line=d.line,
                    end_line=d.end_line,
                    data={"code": d.code, "line_text": _line_text(cf.head_text, d.line)[:200]},
                )
            )
    return items


def scan_secrets(change: LoadedChange) -> list[EvidenceItem]:
    """Hard-coded credentials on added lines. Values are always masked."""
    ctx = analysis_context(change)
    items: list[EvidenceItem] = []
    for fd in ctx.patch.files:
        if fd.is_binary:
            continue
        for hunk in fd.hunks:
            for ln in hunk.lines:
                if ln.kind != "add" or ln.new_lineno is None:
                    continue
                for m in find_secrets(ln.content):
                    items.append(
                        EvidenceItem.make(
                            "scan_secrets",
                            "secret:" + ("provider" if m.provider_specific else "generic"),
                            f"{m.kind} added: {m.masked}",
                            file=fd.path,
                            start_line=ln.new_lineno,
                            data={"kind": m.kind, "masked": m.masked, "provider_specific": m.provider_specific},
                        )
                    )
    return items


def check_migrations(change: LoadedChange) -> list[EvidenceItem]:
    """Destructive schema migrations (dropped or rewritten tables and columns) in the change."""
    report = changeguard_report(change)
    return [
        _finding_item("check_migrations", f, report) for f in report.findings if f.category is Category.DATA_MIGRATION
    ]


TOOLS = {
    "analyze_change": analyze_change,
    "changed_line_coverage": changed_line_coverage,
    "new_lint_issues": new_lint_issues,
    "scan_secrets": scan_secrets,
    "check_migrations": check_migrations,
}


def all_evidence(change: LoadedChange) -> list[EvidenceItem]:
    """Every tool's results for the change (``find_callers`` for all changed symbols)."""
    items: list[EvidenceItem] = []
    for fn in TOOLS.values():
        items += fn(change)
    items += find_callers(change)
    return items


def changed_files(change: LoadedChange) -> set[str]:
    """Paths touched by the change (new and old paths of renames)."""
    ctx = analysis_context(change)
    out: set[str] = set()
    for fd in ctx.patch.files:
        out.add(fd.path)
        if fd.old_path:
            out.add(fd.old_path)
    return out
