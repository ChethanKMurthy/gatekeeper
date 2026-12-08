"""Find bug-introducing changes (and refactor negatives) in public Python repositories.

    uv run python scripts/mine_bug_changes.py --repos eval/mining_repos.txt
    uv run python scripts/mine_bug_changes.py --repos eval/mining_repos.txt --negatives 20

Each line of the repos file is ``owner/name`` (cloned from GitHub into the
cache) or a path to a local clone. Only MIT and Apache-2.0 repositories with a
test suite are mined. Candidates are appended to eval/candidates.jsonl.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from gatekeeper.mining import mine_negatives, mine_repo, write_candidates

ROOT = Path(__file__).resolve().parents[1]


def checkout(spec: str, cache: Path) -> tuple[Path, str]:
    local = Path(spec).expanduser()
    if local.is_dir():
        return local, local.name
    if spec.count("/") != 1:
        raise SystemExit(f"not a local path or owner/name: {spec}")
    target = cache / spec.replace("/", "__")
    if not target.exists():
        cache.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--quiet", "--filter=blob:none", f"https://github.com/{spec}.git", str(target)],
                       check=True)  # fmt: skip
    return target, spec


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repos", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=ROOT / "eval" / "candidates.jsonl")
    parser.add_argument("--cache", type=Path, default=ROOT / "eval" / ".mining")
    parser.add_argument("--max-fixes", type=int, default=400, help="fix commits to examine per repository")
    parser.add_argument("--negatives", type=int, default=0, help="refactor negatives to collect in total")
    args = parser.parse_args(argv)
    specs = [ln.split("#")[0].split()[0] for ln in args.repos.read_text().splitlines() if ln.split("#")[0].strip()]
    negatives_left = args.negatives
    for spec in specs:
        repo, name = checkout(spec, args.cache)
        bugs = mine_repo(repo, name, max_fixes=args.max_fixes)
        negs = mine_negatives(repo, name, limit=negatives_left) if negatives_left > 0 else []
        negatives_left -= len(negs)
        write_candidates(args.out, bugs + negs)
        print(f"{name}: {len(bugs)} bug candidates, {len(negs)} negatives", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
