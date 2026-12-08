# Datasheet: Gatekeeper evaluation dataset

## Sources

| Part | Cases | Source | Licence |
|---|---|---|---|
| ChangeGuard benchmark | 67 (33 dev, 21 holdout, 13 holdout-v2; 9 negative controls; 65 labels) | Synthetic cases authored for [ChangeGuard](https://github.com/ChethanKMurthy/changeguard), copied unchanged into `dataset/cases/` | MIT |
| Mined cases (target: about 80 more, 20 of them negative controls) | 0 so far | Public MIT or Apache-2.0 Python repositories listed in `mining_repos.txt` | Upstream licence, copied into each case as `UPSTREAM_LICENSE` |

The ChangeGuard cases keep their own datasheet and labelling guide
([`LABELING.md`](LABELING.md)). Their main limitation carries over: one author
wrote both the cases and ChangeGuard's rules, and the rules were developed
against the dev split. ChangeGuard-only scores on this data are therefore
optimistic. The holdout splits and the mined cases are the fairer test.

## Growing the benchmark

1. **Mine.** `scripts/mine_bug_changes.py --repos eval/mining_repos.txt
   --negatives 20` examines commits whose subject suggests a bug fix (fix, bug,
   regression, crash, broken, incorrect, wrong). For each fix it takes the
   non-test Python lines the fix deleted or modified and runs `git blame` on
   them in the fix's parent (the SZZ approach). The commit most of those lines
   come from is the *introducing* commit.
2. **Select.** A candidate is kept when:
   - the repository is MIT or Apache-2.0, detected from its licence file;
   - the repository has a test suite;
   - the introducing commit changes fewer than 300 lines and touches Python;
   - the introducing commit has exactly one parent.

   Negative-control candidates are commits from the same repositories:
   - the subject says refactor, rename, move, reformat, format, cleanup or style, and not fix;
   - only Python files change, fewer than 300 lines.

   Candidates go to `eval/candidates.jsonl`.
3. **Make cases.** `scripts/make_case.py --line N` writes a case folder:
   - `base/` (the parent tree) and `head/`;
   - `change.patch` (git diff of the introducing commit);
   - `fix.patch` (the later fix, for the labeller);
   - `UPSTREAM_LICENSE`;
   - `case.yaml` with no labels and the tag `unlabelled`.

   Case ids start with `mn-` (`mn-neg-` for negatives). Existing cases are
   never overwritten.
4. **Label.** `scripts/label_helper.py <case-id>` shows the introducing diff
   beside the fix and records labels by hand, following `LABELING.md`. The
   evaluation skips cases tagged `unlabelled`, so nothing is scored before a
   person has labelled it.

## Known biases of mined data

- SZZ blames the last change to a line, which is not always the cause of the bug.
- Commit messages are an imperfect signal of a bug fix.
- Fixes that only add lines (a missing check) have no blamed lines and are missed.

The labeller decides whether each candidate is a real bug-introducing change.
Candidates that are not get discarded rather than labelled.
