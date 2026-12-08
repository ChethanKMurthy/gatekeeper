"""Turn a ChangeGuard case into a git repository and print its path.

base/ is committed on ``main``; change.patch is applied and committed on the
branch ``change``, which is left checked out.

    uv run python scripts/prepare_case.py py-breaking-001
    uv run python scripts/prepare_case.py py-breaking-001 --dest /tmp/case
"""

from __future__ import annotations

import argparse
from pathlib import Path

from gatekeeper.evals.cases import dataset_root, prepare_case_repo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("case_id")
    parser.add_argument("--dataset", type=Path, default=None, help="dataset root (default: eval/dataset)")
    parser.add_argument("--dest", type=Path, default=None, help="empty directory to create the repository in")
    args = parser.parse_args(argv)
    root = args.dataset or dataset_root()
    directory = (root / "cases" if (root / "cases").is_dir() else root) / args.case_id
    if not (directory / "case.yaml").is_file():
        parser.error(f"no case '{args.case_id}' under {root}")
    print(prepare_case_repo(directory, args.dest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
