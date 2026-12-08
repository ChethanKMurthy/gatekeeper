"""Evaluation metrics with case-level bootstrap confidence intervals.

* precision, recall and F1: micro-averaged, matched with ChangeGuard's rules
  (same category and file, lines overlapping within 3, one-to-one);
* false positives per negative-control case;
* unsupported-claim rate: share of reported findings with no deterministic
  tool result (any of the six tools) in the same file within 3 lines. The
  same yardstick applies to every system, whether or not it cites evidence;
* cost per case, and p50 / p95 duration.

Intervals are 95% percentile bootstrap intervals over cases.
"""

from __future__ import annotations

import random
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from changeguard.evaluation.matching import LINE_TOLERANCE, CaseResult, Prediction

from gatekeeper.evidence import EvidenceItem

BOOTSTRAP_SAMPLES = 1000
SEED = 20261208


@dataclass(slots=True)
class CaseRecord:
    case_id: str
    negative: bool
    match: CaseResult
    cost_usd: float = 0.0
    duration_ms: float = 0.0
    unsupported: int = 0
    reported: int = 0
    claims: int = 0
    rejected: int = 0
    error: str | None = None
    unsupported_signatures: list[str] = field(default_factory=list)


def supported(p: Prediction, evidence: Sequence[EvidenceItem]) -> bool:
    for e in evidence:
        if e.file != p.file or e.tool == "run_tests":
            continue
        if e.start_line is None or p.start_line is None:
            return True  # file-level evidence supports a file-level claim
        end = e.end_line or e.start_line
        p_end = p.end_line or p.start_line
        if p.start_line <= end + LINE_TOLERANCE and e.start_line - LINE_TOLERANCE <= p_end:
            return True
    return False


def _ratio(num: float, den: float) -> float | None:
    return round(num / den, 4) if den else None


def _micro(records: Sequence[CaseRecord]) -> dict[str, float | None]:
    tp = sum(len(r.match.true_positives) for r in records)
    fp = sum(len(r.match.false_positives) for r in records)
    fn = sum(len(r.match.false_negatives) for r in records)
    p, rc = _ratio(tp, tp + fp), _ratio(tp, tp + fn)
    f1 = round(2 * p * rc / (p + rc), 4) if p is not None and rc is not None and (p + rc) else None
    return {"tp": tp, "fp": fp, "fn": fn, "precision": p, "recall": rc, "f1": f1}


def _fp_per_negative(records: Sequence[CaseRecord]) -> float | None:
    neg = [r for r in records if r.negative]
    return round(sum(len(r.match.false_positives) for r in neg) / len(neg), 4) if neg else None


def _unsupported_rate(records: Sequence[CaseRecord]) -> float | None:
    return _ratio(sum(r.unsupported for r in records), sum(r.reported for r in records))


def _cost(records: Sequence[CaseRecord]) -> float | None:
    return round(statistics.fmean(r.cost_usd for r in records), 4) if records else None


def bootstrap(records: Sequence[CaseRecord], stat: Callable[[Sequence[CaseRecord]], float | None], *,
              samples: int = BOOTSTRAP_SAMPLES, seed: int = SEED) -> list[float | None]:  # fmt: skip
    """95% percentile interval of ``stat`` over case resamples."""
    if not records:
        return [None, None]
    rng = random.Random(seed)
    values: list[float] = []
    n = len(records)
    for _ in range(samples):
        draw = [records[rng.randrange(n)] for _ in range(n)]
        v = stat(draw)
        if v is not None:
            values.append(v)
    if not values:
        return [None, None]
    values.sort()

    def pct(q: float) -> float:
        return round(values[min(len(values) - 1, max(0, round(q * (len(values) - 1))))], 4)

    return [pct(0.025), pct(0.975)]


def percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return round(ordered[index], 1)


def summarise(system: str, description: str, records: Sequence[CaseRecord], *,
              samples: int = BOOTSTRAP_SAMPLES) -> dict[str, Any]:  # fmt: skip
    ok = [r for r in records if r.error is None]
    micro = _micro(ok)

    def stat(key: str) -> Callable[[Sequence[CaseRecord]], float | None]:
        def fn(rs: Sequence[CaseRecord]) -> float | None:
            value = _micro(rs)[key]
            return None if value is None else float(value)

        return fn

    durations = [r.duration_ms for r in ok]
    return {
        "system": system,
        "description": description,
        "cases": len(records),
        "cases_scored": len(ok),
        "errors": len(records) - len(ok),
        "replay_misses": sum(1 for r in records if r.error and "replay_miss" in r.error),
        "overall": micro,
        "ci95": {
            "precision": bootstrap(ok, stat("precision"), samples=samples),
            "recall": bootstrap(ok, stat("recall"), samples=samples),
            "f1": bootstrap(ok, stat("f1"), samples=samples),
            "fp_per_negative_case": bootstrap(ok, _fp_per_negative, samples=samples),
            "unsupported_rate": bootstrap(ok, _unsupported_rate, samples=samples),
            "cost_per_case_usd": bootstrap(ok, _cost, samples=samples),
        },
        "negative_cases": sum(1 for r in ok if r.negative),
        "fp_per_negative_case": _fp_per_negative(ok),
        "reported_findings": sum(r.reported for r in ok),
        "unsupported_findings": sum(r.unsupported for r in ok),
        "unsupported_rate": _unsupported_rate(ok),
        "candidate_claims": sum(r.claims for r in ok),
        "rejected_by_verification": sum(r.rejected for r in ok),
        "cost_per_case_usd": _cost(ok),
        "total_cost_usd": round(sum(r.cost_usd for r in records), 4),
        "duration_ms": {"p50": percentile(durations, 0.5), "p95": percentile(durations, 0.95)},
    }
