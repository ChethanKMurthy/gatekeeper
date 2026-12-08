---
name: review
description: Review the current branch (or a pull request) for risk with Gatekeeper. Every finding is backed by tool evidence or a reproducing test. Use when asked to review a branch, a diff or a pull request.
argument-hint: "[--base REF] [--comment OWNER/REPO/pull/NUMBER]"
allowed-tools: Bash(gatekeeper begin *) Bash(gatekeeper finalize *) Bash(gatekeeper evidence *) Bash(gh pr view *) Bash(gh pr comment *) Bash(git merge-base *) Bash(git rev-parse *) Read Write
---

# Gatekeeper review

Arguments: `$ARGUMENTS`

1. **Pick the base.**
   - With `--base REF`, use it.
   - With `--comment OWNER/REPO/pull/NUMBER`, run
     `gh pr view NUMBER --repo OWNER/REPO --json baseRefName -q .baseRefName`
     and use `origin/<that name>`.
   - Otherwise use `origin/main` (or `main` if there is no remote).
2. **Prepare the run.** `gatekeeper begin --base <base>` prints JSON with
   `head_dir`, `base_ref`, `head_ref`, `patch_path` and `coverage_path`. While a run is
   active, Gatekeeper's hooks deny network access and any write outside
   `.gatekeeper/work/`.
3. **Review.** Follow [orchestration.md](orchestration.md), using `head_dir` as
   the repository path and the other values from step 2. Use the subagents
   `gatekeeper:risk-scout`, `gatekeeper:repro-builder` and `gatekeeper:verifier`.
4. **Save the candidates** with the Write tool to
   `.gatekeeper/work/candidates.json` (the JSON object from orchestration step 4).
5. **Finalize.** `gatekeeper finalize`. It re-runs every tool, verifies each
   candidate against the evidence and writes `gatekeeper.json`,
   `gatekeeper.sarif` and `gatekeeper.md` to `.gatekeeper/work/out/`.
   If it exits with code 3, it lists high or critical findings that still lack
   evidence: gather evidence, reproduce, downgrade or drop them, save the
   candidates again and re-run `gatekeeper finalize` (at most twice).
6. **Report.** Show the Markdown it printed. With `--comment`, post it:
   `gh pr comment NUMBER --repo OWNER/REPO --body-file .gatekeeper/work/out/gatekeeper.md`.
