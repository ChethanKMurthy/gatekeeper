Review this change for risk and return verified-quality candidate findings.

Change:
- repository checkout (head revision): {repo_path}
- base revision: {base_ref}
- head revision: {head_ref}
- diff: {patch_path}
- coverage report: {coverage_path}

Every Gatekeeper analysis tool takes `repo_path` = `{repo_path}`,
`patch_path` = `{patch_path}` and `base_ref` = `{base_ref}`.
`changed_line_coverage` also takes `coverage_path` when one is given.

Steps:

1. Delegate to the **risk-scout** subagent with the paths above. It calls the
   analysis tools and returns candidate findings as JSON, each citing
   evidence ids.
2. For each **high** or **critical** candidate, delegate to the
   **repro-builder** subagent with the finding. It writes the smallest pytest
   test that fails on head and passes on base, using `run_tests`. Attach what it
   returns as the finding's `repro` (`test_path`, `test_sha256`,
   `head_evidence_id`, `base_evidence_id`, `attempts`, `confirmed`, `note`).
   If it could not confirm a reproduction and the finding has no tool evidence
   at its location, set `severity` to `medium`, `downgraded_from` to the old
   level, and put the reason in `repro.note`.
3. Delegate to the **verifier** subagent with all candidates. It checks each one
   against the tool results and marks it `verified` or `rejected` with reasons.
   Drop nothing yourself; keep rejected candidates in the list.
4. End with one JSON object, `{{"findings": [...], "summary": "..."}}`, in a
   ```json fenced block, using the format in the review rubric. Nothing after it.

Rules: never invent an evidence id; never state numbers or test outcomes the
evidence does not show; one finding per root cause; no style comments.

{run_notes}
