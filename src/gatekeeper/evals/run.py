"""Evaluation runner: ``gatekeeper eval``.

gatekeeper eval --systems changeguard                    # free, deterministic
gatekeeper eval --systems gatekeeper --limit 5            # replay recordings only
gatekeeper eval --systems gatekeeper --live --max-spend 10
gatekeeper eval --estimate                                # API calls and cost, no calls made
gatekeeper eval --smoke --check-baseline                  # nightly gate
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from changeguard.evaluation.dataset import Case
from changeguard.evaluation.matching import match_case

from gatekeeper import __version__
from gatekeeper.evals.cases import REPO_ROOT, case_dir, dataset_root, load_cases
from gatekeeper.evals.metrics import BOOTSTRAP_SAMPLES, CaseRecord, summarise, supported
from gatekeeper.evals.recordings import RecordingStore
from gatekeeper.evals.systems import BuiltinCodeReview, ChangeGuardOnly, EvalSystem, GatekeeperSystem
from gatekeeper.evidence import EvidenceItem

REPORTS = REPO_ROOT / "eval" / "reports"
SMOKE_FILE = REPO_ROOT / "eval" / "smoke_cases.txt"
BASELINE = REPO_ROOT / "eval" / "baselines" / "smoke.json"

# Per-case planning numbers for --estimate. They are assumptions, not measurements:
# replace them with the measured means from eval/reports/latest.json after a first live run.
ESTIMATES: dict[str, dict[str, float]] = {
    "gatekeeper": {"requests_low": 20, "requests_high": 45, "usd_low": 0.15, "usd_high": 0.60},
    "builtin-review": {"requests_low": 8, "requests_high": 25, "usd_low": 0.10, "usd_high": 0.50},
    "changeguard": {"requests_low": 0, "requests_high": 0, "usd_low": 0.0, "usd_high": 0.0},
}


def build_systems(names: list[str], store: RecordingStore) -> list[EvalSystem]:
    table: dict[str, EvalSystem] = {
        "changeguard": ChangeGuardOnly(),
        "builtin-review": BuiltinCodeReview(store),
        "gatekeeper": GatekeeperSystem(store),
    }
    unknown = [n for n in names if n not in table]
    if unknown:
        raise SystemExit(f"unknown systems: {', '.join(unknown)} (choose from {', '.join(table)})")
    return [table[n] for n in names]


_EVIDENCE: dict[str, list[EvidenceItem]] = {}


def case_evidence(case: Case) -> list[EvidenceItem]:
    """Every deterministic tool result for the case (the yardstick for unsupported claims)."""
    if case.id not in _EVIDENCE:
        from gatekeeper.changes import load_change
        from gatekeeper.mcp_server import adapters

        d = case_dir(case)
        cov = d / "coverage.xml"
        base = d / "base"
        if not base.is_dir():  # diff-only case: analyse the patch against an empty snapshot
            import tempfile

            base = Path(tempfile.mkdtemp(prefix="gk-empty-"))
        change = load_change(base, patch_path=str(d / "change.patch"),
                             coverage_path=str(cov) if cov.exists() else None)  # fmt: skip
        try:
            _EVIDENCE[case.id] = adapters.all_evidence(change)
        except Exception:  # a case the tools cannot analyse supports nothing
            _EVIDENCE[case.id] = []
    return _EVIDENCE[case.id]


def run_system(system: EvalSystem, cases: list[Case], *, max_spend: float, spent: float,
               progress: bool = True) -> tuple[list[CaseRecord], float]:  # fmt: skip
    records: list[CaseRecord] = []
    for index, case in enumerate(cases, start=1):
        if system.uses_model and spent >= max_spend:
            m = match_case(case, [])
            records.append(CaseRecord(case.id, case.negative, m, error=f"skipped: spend cap ${max_spend:.2f} reached"))
            continue
        out = system.run(case)
        spent += out.cost_usd
        m = match_case(case, out.predictions)
        evidence = case_evidence(case)
        bad = [p for p in out.predictions if not supported(p, evidence)]
        records.append(CaseRecord(
            case.id, case.negative, m, cost_usd=out.cost_usd, duration_ms=out.duration_ms,
            unsupported=len(bad), reported=len(out.predictions), claims=out.claims, rejected=out.rejected,
            error=out.error, unsupported_signatures=[p.signature for p in bad],
        ))  # fmt: skip
        if progress:
            status = out.error or f"tp={len(m.true_positives)} fp={len(m.false_positives)} fn={len(m.false_negatives)}"
            print(f"  [{system.name}] {index:>3}/{len(cases)} {case.id:<30} {status[:90]}  (${spent:.2f})",
                  file=sys.stderr)  # fmt: skip
    return records, spent


def details(records: list[CaseRecord]) -> list[dict[str, Any]]:
    return [
        {"case": r.case_id, "negative": r.negative,
         "matched": sorted(label for label, _ in r.match.true_positives),
         "missed": sorted(label.id for label in r.match.false_negatives),
         "false_positives": sorted(p.signature for p in r.match.false_positives),
         "unsupported": r.unsupported_signatures, "cost_usd": round(r.cost_usd, 4),
         "duration_ms": round(r.duration_ms, 1), "error": r.error}
        for r in records
    ]  # fmt: skip


def _fmt(value: object, pct: bool = False) -> str:
    if value is None:
        return "–"
    if isinstance(value, float) and pct:
        return f"{value * 100:.1f}%"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _duration(ms: float | None) -> str:
    if ms is None:
        return "–"
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.1f} s"


def _ci(ci: list[float | None], pct: bool = True) -> str:
    if ci[0] is None or ci[1] is None:
        return ""
    return f" [{_fmt(ci[0], pct)}, {_fmt(ci[1], pct)}]"


def markdown_table(report: dict[str, Any]) -> str:
    lines = [
        "| System | Precision | Recall | FP / negative case | Unsupported claims | Cost / case | p50 / p95 time | Cases |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in report["systems"]:
        o, ci = s["overall"], s["ci95"]
        if s["cases_scored"] == 0:
            lines.append(
                f"| {s['system']} | not run | | | | | | 0 of {s['cases']} ({s['replay_misses']} without recordings) |"
            )
            continue
        d = s["duration_ms"]
        lines.append(
            f"| {s['system']} | {_fmt(o['precision'], True)}{_ci(ci['precision'])} "
            f"| {_fmt(o['recall'], True)}{_ci(ci['recall'])} "
            f"| {_fmt(s['fp_per_negative_case'])}{_ci(ci['fp_per_negative_case'], False)} "
            f"| {_fmt(s['unsupported_rate'], True)}{_ci(ci['unsupported_rate'])} "
            f"| ${s['cost_per_case_usd'] or 0:.3f} "
            f"| {_duration(d['p50'])} / {_duration(d['p95'])} "
            f"| {s['cases_scored']} of {s['cases']} |"
        )
    m = report["manifest"]
    lines += ["", f"<sub>{m['cases']} cases ({m['negative_controls']} negative controls), {m['labels']} labels · "
                  f"95% bootstrap intervals over cases, {m['bootstrap_samples']} resamples · "
                  f"Gatekeeper {m['gatekeeper_version']} · {m['generated_at']}</sub>"]  # fmt: skip
    return "\n".join(lines) + "\n"


def estimate(cases: list[Case], names: list[str]) -> str:
    rows = ["| System | Model requests (full run) | Estimated cost (full run) |", "|---|---|---|"]
    for name in names:
        e = ESTIMATES[name]
        n = len(cases)
        rows.append(f"| {name} | {int(e['requests_low'] * n):,}–{int(e['requests_high'] * n):,} "
                    f"| ${e['usd_low'] * n:.0f}–${e['usd_high'] * n:.0f} |")  # fmt: skip
    rows.append("")
    rows.append(
        f"{len(cases)} cases. Per-case planning ranges are in gatekeeper/evals/run.py (ESTIMATES); "
        "every Gatekeeper run is also capped by GATEKEEPER_MAX_BUDGET_USD and the run by --max-spend."
    )
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gatekeeper eval", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    parser.add_argument("--systems", default="changeguard,builtin-review,gatekeeper")
    parser.add_argument("--dataset", type=Path, default=None)
    parser.add_argument("--cases", default=None, help="comma-separated case ids")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--smoke", action="store_true", help="the 20-case smoke subset (eval/smoke_cases.txt)")
    parser.add_argument("--live", action="store_true", help="call models for cases without recordings")
    parser.add_argument("--max-spend", type=float, default=25.0, help="hard cap in USD for this run")
    parser.add_argument("--bootstrap", type=int, default=BOOTSTRAP_SAMPLES)
    parser.add_argument("--out", type=Path, default=REPORTS)
    parser.add_argument("--recordings", type=Path, default=None)
    parser.add_argument("--estimate", action="store_true", help="print API calls and cost for the selection, then exit")
    parser.add_argument(
        "--check-baseline", action="store_true", help="fail if precision drops more than --max-drop points"
    )
    parser.add_argument("--max-drop", type=float, default=5.0)
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    ids = [c.strip() for c in args.cases.split(",")] if args.cases else None
    if args.smoke:
        ids = [
            line.strip() for line in SMOKE_FILE.read_text().splitlines() if line.strip() and not line.startswith("#")
        ]
    cases = load_cases(args.dataset, ids=ids, limit=args.limit)
    names = [n.strip() for n in args.systems.split(",") if n.strip()]
    if args.estimate:
        print(estimate(cases, names))
        return 0
    store = RecordingStore(args.recordings or RecordingStore().root, "live" if args.live else "replay")
    spent = 0.0
    summaries: list[dict[str, Any]] = []
    case_details: dict[str, Any] = {}
    for system in build_systems(names, store):
        records, spent = run_system(system, cases, max_spend=args.max_spend, spent=spent, progress=not args.quiet)
        summaries.append(summarise(system.name, system.description, records, samples=args.bootstrap))
        case_details[system.name] = details(records)
    report = {
        "manifest": {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "gatekeeper_version": __version__,
            "dataset": str(dataset_root() if args.dataset is None else args.dataset),
            "cases": len(cases),
            "negative_controls": sum(1 for c in cases if c.negative),
            "labels": sum(len(c.expected) for c in cases),
            "selection": "smoke" if args.smoke else ("cases" if ids else "all"),
            "bootstrap_samples": args.bootstrap,
            "matching": "same category and file, lines overlapping within ±3, one-to-one (ChangeGuard rules)",
            "mode": "live" if args.live else "replay",
            "spent_usd": round(spent, 4),
            "max_spend_usd": args.max_spend,
        },
        "systems": summaries,
        "cases": case_details,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    stem = "smoke" if args.smoke else "latest"
    (args.out / f"{stem}.json").write_text(json.dumps(report, indent=2) + "\n")
    (args.out / f"{stem}.md").write_text(markdown_table(report))
    print(markdown_table(report))
    if args.update_baseline:
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps({s["system"]: s["overall"] for s in summaries}, indent=2) + "\n")
    if args.check_baseline:
        return check_baseline(summaries, args.max_drop)
    return 0


def check_baseline(summaries: list[dict[str, Any]], max_drop: float) -> int:
    if not BASELINE.is_file():
        print(f"no baseline at {BASELINE}; run with --update-baseline first", file=sys.stderr)
        return 1
    baseline = json.loads(BASELINE.read_text())
    failed = False
    for s in summaries:
        base = baseline.get(s["system"], {}).get("precision")
        now = s["overall"]["precision"]
        if base is None or now is None:
            if base is not None:
                print(f"{s['system']}: no precision this run (baseline {base:.3f})", file=sys.stderr)
                failed = True
            continue
        drop = (base - now) * 100
        verdict = "FAIL" if drop > max_drop else "ok"
        print(
            f"{s['system']}: precision {now:.3f} vs baseline {base:.3f} ({-drop:+.1f} points) {verdict}",
            file=sys.stderr,
        )
        failed |= drop > max_drop
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
