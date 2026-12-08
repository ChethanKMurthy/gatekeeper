"""Turn mined candidates into case folders (unlabelled; existing cases are never touched).

uv run python scripts/make_case.py --line 3          # the 3rd candidate in eval/candidates.jsonl
uv run python scripts/make_case.py --commit 1a2b3c4d
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from gatekeeper.mining import make_case, read_candidates

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--candidates", type=Path, default=ROOT / "eval" / "candidates.jsonl")
    pick = parser.add_mutually_exclusive_group(required=True)
    pick.add_argument("--line", type=int, help="1-based line number in the candidates file")
    pick.add_argument("--commit", help="prefix of the introducing commit")
    parser.add_argument("--cache", type=Path, default=ROOT / "eval" / ".mining")
    parser.add_argument("--repo-path", type=Path, default=None, help="local clone (default: the mining cache)")
    parser.add_argument("--cases", type=Path, default=ROOT / "eval" / "dataset" / "cases")
    args = parser.parse_args(argv)
    candidates = read_candidates(args.candidates)
    if args.line is not None:
        chosen = candidates[args.line - 1]
    else:
        matches = [c for c in candidates if c.introducing_commit.startswith(args.commit)]
        if len(matches) != 1:
            parser.error(f"{len(matches)} candidates match {args.commit}")
        chosen = matches[0]
    repo = args.repo_path or args.cache / chosen.repo.replace("/", "__")
    if not repo.is_dir():
        repo = Path(chosen.repo)
    directory = make_case(chosen, repo, args.cases)
    print(directory)
    print("now label it: uv run python scripts/label_helper.py " + directory.name, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
