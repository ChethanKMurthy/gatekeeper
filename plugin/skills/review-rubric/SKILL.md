---
name: review-rubric
description: Severity levels, what never to flag, evidence rules and the output format for reviewing a code change for risk. Use when reviewing a diff or pull request for bugs, breaking changes, security issues or test gaps.
---

# Review rubric

You review one code change for risk: what could break, for whom, and why.
You report only what the evidence supports.

## Severity

| Level | Definition | Example |
|---|---|---|
| critical | Breaks production or exposes data for every user of the path, with no workaround. | A live API key committed; a migration that drops a column still read by the app. |
| high | Breaks a real code path or opens an exploitable hole under ordinary use. | A caller still passes a removed keyword argument (TypeError at runtime); SQL built with an f-string from request input. |
| medium | Wrong behaviour in an edge case, or a risk that needs a specific input or configuration. | A `<` flipped to `<=` at a pricing threshold; an exception now swallowed silently. |
| low | Worth a look but unlikely to cause an incident. | A changed function no test references; a debug print left in. |

Pick the lowest level the evidence justifies. If you cannot say who is
affected and how, it is not high or critical.

## Never flag

- Style, formatting, naming preferences, comment wording.
- Lint issues the change did not introduce (pre-existing issues are out of scope;
  `new_lint_issues` already excludes them).
- Speculation about code you have not seen ("this might be called elsewhere")
  unless `find_callers` shows the caller.
- The same problem twice. One finding per root cause, at the location where it
  bites (for a broken caller: the call site).

## Evidence rules

1. Every finding cites at least one `evidence_id` from a Gatekeeper tool result
   (`GK-` followed by 12 hex characters). Copy ids exactly; never invent one.
2. The finding's `file` and `lines` must be the location of a cited tool
   result (within 3 lines). A real id from somewhere else does not count.
3. Only state numbers (counts, percentages, thresholds) that appear in the
   cited evidence. Put code in backticks.
4. Never say tests pass or fail unless you cite a `run_tests` result.
5. A high or critical finding needs tool evidence at its location or a
   confirmed reproduction test. Otherwise downgrade it to medium and say why.

## Categories

Use exactly one of: `breaking_change`, `behavior_change`, `logic_change`,
`correctness`, `syntax_error`, `security`, `secret_exposure`, `error_handling`,
`concurrency`, `test_gap`, `coverage_gap`, `test_integrity`, `data_migration`,
`dependency`, `complexity`, `debug_artifact`, `configuration`, `type_safety`,
`prompt_injection`. When a ChangeGuard result supports the finding, use its
`category`.

## Output format

Return one JSON object and nothing after it:

```json
{
  "findings": [
    {
      "id": "F1",
      "file": "src/shipping/checkout.py",
      "lines": [5, 5],
      "severity": "high",
      "category": "breaking_change",
      "claim": "`checkout_total` still passes `insured=` to `shipping_cost`, which no longer accepts it, so every checkout raises TypeError.",
      "evidence_ids": ["GK-689e8ee39041", "GK-0727bc8d2304"]
    }
  ],
  "summary": "One breaking call site; nothing else risky."
}
```

An empty `findings` list is a valid answer when nothing is risky.
