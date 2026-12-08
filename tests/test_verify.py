from __future__ import annotations

from typing import Any

import pytest

from gatekeeper.evidence import EvidenceItem
from gatekeeper.findings import Finding, Repro
from gatekeeper.verify import numbers_in, verify

CALL = EvidenceItem.make(
    "find_callers", "caller:shipping_cost",
    "`shipping_cost(weight_kg, express=express, insured=subtotal > 500)` calls modified symbol `shipping_cost` (resolved)",
    file="src/shipping/checkout.py", start_line=5, end_line=5,
    data={"callee": "shipping_cost", "defined_in": "src/shipping/rates.py"},
)  # fmt: skip
API = EvidenceItem.make(
    "analyze_change", "CG-API-001",
    "high breaking_change: 1 call site(s) incompatible with new signature of `shipping_cost`.",
    file="src/shipping/rates.py", start_line=4, end_line=4, data={"category": "breaking_change"},
)  # fmt: skip
COV = EvidenceItem.make(
    "changed_line_coverage", "coverage:uncovered", "3 changed executable lines never ran in the test suite",
    file="src/billing/discounts.py", start_line=10, end_line=12, data={"lines": 3, "percent": "62.50%"},
)  # fmt: skip
EVIDENCE = [CALL, API, COV]
CHANGED = {"src/shipping/rates.py", "src/billing/discounts.py"}


def _run(revision: str, outcome: str, sha: str = "abc", blocked: list[str] | None = None) -> EvidenceItem:
    return EvidenceItem.make(
        "run_tests", f"run_tests:{revision}:{outcome}:{sha}", f"pytest on {revision}: {outcome}",
        file="tests/test_repro_x.py",
        data={"revision": revision, "outcome": outcome, "test_sha256": sha, "blocked": blocked or []},
    )  # fmt: skip


def finding(**overrides: Any) -> Finding:
    base: dict[str, Any] = {
        "id": "F1",
        "file": "src/shipping/checkout.py",
        "lines": (5, 5),
        "severity": "high",
        "category": "breaking_change",
        "claim": "`checkout_total` still passes `insured=` to `shipping_cost`, which raises TypeError.",
        "evidence_ids": [CALL.evidence_id],
    }
    base.update(overrides)
    return Finding.model_validate(base)


def one(f: Finding, evidence: list[EvidenceItem] = EVIDENCE) -> Finding:
    return verify([f], evidence, changed_files=CHANGED)[0]


def reasons(f: Finding, evidence: list[EvidenceItem] = EVIDENCE) -> list[str]:
    checked = one(f, evidence)
    return [r.split(":", 1)[0] for r in checked.rejection_reasons]


def test_grounded_finding_is_verified() -> None:
    checked = one(finding())
    assert checked.status == "verified" and checked.rejection_reasons == []


def test_no_evidence_ids() -> None:
    assert reasons(finding(evidence_ids=[])) == ["no_evidence"]


def test_unknown_evidence_id() -> None:
    assert "unknown_evidence" in reasons(finding(evidence_ids=[CALL.evidence_id, "GK-000000000000"]))


def test_file_not_in_change_or_evidence() -> None:
    assert "unknown_file" in reasons(finding(file="src/payments/refunds.py"))


def test_claim_mentions_unknown_file() -> None:
    assert "unknown_file" in reasons(finding(claim="The caller in src/orders/cart.py breaks as well."))


def test_claim_may_mention_known_files_by_basename() -> None:
    assert one(finding(claim="checkout.py still passes the removed keyword to rates.py.")).status == "verified"


def test_lines_outside_cited_evidence() -> None:
    assert "lines_outside_evidence" in reasons(finding(lines=(40, 42)))


def test_lines_within_tolerance_are_accepted() -> None:
    assert one(finding(lines=(7, 8))).status == "verified"


def test_valid_but_irrelevant_evidence_id_is_rejected() -> None:
    # A real id, but from another file: it cannot carry a claim about checkout.py.
    assert reasons(finding(evidence_ids=[COV.evidence_id])) == ["evidence_elsewhere"]


def test_one_anchored_id_is_enough_among_several() -> None:
    assert one(finding(evidence_ids=[COV.evidence_id, CALL.evidence_id])).status == "verified"


def test_line_reference_in_claim_outside_evidence() -> None:
    assert "lines_outside_evidence" in reasons(finding(claim="Line 88 of the caller passes `insured=`."))


def test_line_reference_in_claim_inside_evidence() -> None:
    assert one(finding(claim="checkout.py:5 passes `insured=` to `shipping_cost`.")).status == "verified"


def test_number_not_in_evidence() -> None:
    assert "unsupported_number" in reasons(finding(claim="This breaks 37 call sites of `shipping_cost`."))


@pytest.mark.parametrize(
    "claim",
    [
        "Orders over 500 pass `insured=` and fail.",  # number from the cited excerpt
        "Orders over 500.00 pass `insured=` and fail.",  # trailing zeros
        "Orders over 5e2 pass `insured=` and fail.".replace("5e2", "500"),
        "Nothing above 0 or 1 counts as a stated number.",
    ],
)
def test_numbers_in_other_formats_are_matched(claim: str) -> None:
    assert one(finding(claim=claim)).status == "verified"


def test_percentages_and_thousands_normalise() -> None:
    assert numbers_in("62.50% and 1,000 and 1_000 and 2.0") >= {"62.5", "0.625", "1000", "2"}
    cov = finding(file="src/billing/discounts.py", lines=(10, 12), category="coverage_gap",
                  claim="Only 62.5% of the new branch is exercised; 3 lines never ran.",
                  evidence_ids=[COV.evidence_id])  # fmt: skip
    assert one(cov).status == "verified"


def test_numbers_inside_code_and_identifiers_are_ignored() -> None:
    claim = "`sha256_v2` and `retry(3)` are unaffected; checkout.py:5 still passes `insured=`."
    assert one(finding(claim=claim)).status == "verified"


@pytest.mark.parametrize(
    "claim",
    [
        "The test suite fails after this change.",
        "Tests are failing in CI for `shipping_cost`.",
        "pytest passed on the branch, so the change is safe.",
    ],
)
def test_test_outcome_claims_need_a_test_run(claim: str) -> None:
    assert "claims_test_result" in reasons(finding(claim=claim))


def test_hedged_test_statements_are_allowed() -> None:
    assert one(finding(claim="A test calling `checkout_total` would fail with TypeError.")).status == "verified"


def test_test_outcome_claim_with_a_cited_run_is_allowed() -> None:
    run = _run("head", "failed")
    f = finding(claim="The reproduction test fails on head.", evidence_ids=[CALL.evidence_id, run.evidence_id])
    assert one(f, [*EVIDENCE, run]).status == "verified"


def test_confirmed_repro_anchors_a_finding_without_location_evidence() -> None:
    head, base = _run("head", "failed"), _run("base", "passed")
    f = finding(
        file="src/shipping/rates.py", lines=(30, 31),
        claim="Removing `insured` changes the price of insured orders.",
        evidence_ids=[head.evidence_id, base.evidence_id],
        repro=Repro(test_path="tests/test_repro_x.py", test_sha256="abc", head_evidence_id=head.evidence_id,
                    base_evidence_id=base.evidence_id, confirmed=True),
    )  # fmt: skip
    assert one(f, [*EVIDENCE, head, base]).status == "verified"


@pytest.mark.parametrize(
    ("head", "base"),
    [
        (_run("head", "passed"), _run("base", "passed")),  # does not fail on head
        (_run("head", "failed"), _run("base", "failed")),  # fails on base too
        (_run("head", "failed", "abc"), _run("base", "passed", "def")),  # different test code
        (_run("head", "failed", blocked=["network"]), _run("base", "passed")),  # failed only because blocked
        (_run("base", "failed"), _run("head", "passed")),  # revisions swapped
    ],
)
def test_unconfirmed_repro_is_rejected(head: EvidenceItem, base: EvidenceItem) -> None:
    f = finding(
        evidence_ids=[CALL.evidence_id],
        repro=Repro(test_path="tests/test_repro_x.py", head_evidence_id=head.evidence_id,
                    base_evidence_id=base.evidence_id, confirmed=True),
    )  # fmt: skip
    assert "repro_unconfirmed" in reasons(f, [*EVIDENCE, head, base])


def test_already_rejected_findings_stay_rejected() -> None:
    f = finding(status="rejected", rejection_reasons=["verifier: wrong caller"])
    assert one(f).status == "rejected"
    assert one(f).rejection_reasons == ["verifier: wrong caller"]


def test_input_is_not_modified() -> None:
    f = finding(evidence_ids=[])
    verify([f], EVIDENCE)
    assert f.status == "candidate"


def test_multiple_problems_are_all_reported() -> None:
    f = finding(file="src/nowhere.py", claim="All 99 tests passed.", evidence_ids=["GK-ffffffffffff"])
    got = set(reasons(f))
    assert {"unknown_evidence", "unknown_file", "unsupported_number", "claims_test_result"} <= got
