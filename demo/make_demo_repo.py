"""Build the Gatekeeper demo repository: the shopcart app on main plus five pull-request branches.

    python demo/make_demo_repo.py /tmp/gatekeeper-demo
    cd /tmp/gatekeeper-demo && git remote add origin git@github.com:OWNER/gatekeeper-demo.git
    git push -u origin main 'refs/heads/*'

Branches (3 real bugs, 2 clean refactors):

  bug/bulk-discount-off-by-one   bulk discount now starts one unit late (logic change)
  bug/drop-currency-param        format_price loses `currency`; receipt() still passes it (TypeError)
  bug/customer-search            new search query built with an f-string (SQL injection)
  refactor/rename-round-helper   _round_cents renamed to round_cents, every caller updated
  refactor/extract-discount      bulk discount moved into a helper, same behaviour
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE / "app"
WORKFLOW = HERE / "workflow" / "gatekeeper-review.yml"

Edit = tuple[str, str, str]  # (file, old text, new text)

BRANCHES: dict[str, tuple[str, list[Edit]]] = {
    "bug/bulk-discount-off-by-one": (
        "Apply the bulk discount above the threshold",
        [("src/shopcart/pricing.py", "    if quantity >= BULK_THRESHOLD:", "    if quantity > BULK_THRESHOLD:")],
    ),
    "bug/drop-currency-param": (
        "Simplify format_price: prices are always shown in dollars",
        [
            (
                "src/shopcart/pricing.py",
                'def format_price(amount: float, currency: str = "USD") -> str:\n'
                '    symbol = {"USD": "$", "EUR": "€", "INR": "₹"}.get(currency, currency + " ")\n'
                '    return f"{symbol}{amount:,.2f}"',
                'def format_price(amount: float) -> str:\n    return f"${amount:,.2f}"',
            ),
            ("tests/test_pricing.py", '    assert format_price(3, "EUR") == "€3.00"\n', ""),
        ],
    ),
    "bug/customer-search": (
        "Add customer search for the support dashboard",
        [
            (
                "src/shopcart/store.py",
                "def orders_for(",
                "def search_orders(conn: sqlite3.Connection, name_fragment: str) -> list[tuple[int, str, float]]:\n"
                "    query = f\"SELECT id, customer, total FROM orders WHERE customer LIKE '%{name_fragment}%'\"\n"
                "    return [(int(r[0]), str(r[1]), float(r[2])) for r in conn.execute(query).fetchall()]\n\n\n"
                "def orders_for(",
            )
        ],
    ),
    "refactor/rename-round-helper": (
        "Rename _round_cents to round_cents",
        [("src/shopcart/pricing.py", "_round_cents", "round_cents")],
    ),
    "refactor/extract-discount": (
        "Extract the bulk discount into a helper",
        [
            (
                "src/shopcart/pricing.py",
                "def line_total(unit_price: float, quantity: int) -> float:\n"
                '    """Price for one order line, with the bulk discount from BULK_THRESHOLD units."""\n'
                "    total = unit_price * quantity\n"
                "    if quantity >= BULK_THRESHOLD:\n"
                "        total *= 1 - BULK_DISCOUNT\n"
                "    return _round_cents(total)",
                "def _apply_bulk_discount(total: float, quantity: int) -> float:\n"
                "    if quantity >= BULK_THRESHOLD:\n"
                "        return total * (1 - BULK_DISCOUNT)\n"
                "    return total\n\n\n"
                "def line_total(unit_price: float, quantity: int) -> float:\n"
                '    """Price for one order line, with the bulk discount from BULK_THRESHOLD units."""\n'
                "    return _round_cents(_apply_bulk_discount(unit_price * quantity, quantity))",
            )
        ],
    ),
}


def _identity() -> dict[str, str]:
    """Your git identity if one is configured, else a placeholder (CI runners have none)."""
    configured = subprocess.run(["git", "config", "--get", "user.email"], capture_output=True, text=True, check=False)
    if configured.stdout.strip():
        return {}
    return {"GIT_AUTHOR_NAME": "shopcart demo", "GIT_AUTHOR_EMAIL": "demo@example.invalid",
            "GIT_COMMITTER_NAME": "shopcart demo", "GIT_COMMITTER_EMAIL": "demo@example.invalid"}  # fmt: skip


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, **_identity(), "GIT_AUTHOR_DATE": "2026-12-01T10:00:00Z",
           "GIT_COMMITTER_DATE": "2026-12-01T10:00:00Z"}  # fmt: skip
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout


def apply(repo: Path, edits: list[Edit]) -> None:
    for file, old, new in edits:
        path = repo / file
        text = path.read_text()
        if old not in text:
            raise ValueError(f"{file}: text to replace not found: {old[:60]!r}")
        path.write_text(text.replace(old, new))


def build(dest: Path) -> Path:
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f"{dest} is not empty")
    shutil.copytree(APP, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    (dest / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    shutil.copy(WORKFLOW, dest / ".github" / "workflows" / "gatekeeper-review.yml")
    (dest / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n.gatekeeper/\n.venv/\n")
    git(dest, "init", "-q", "-b", "main")
    git(dest, "add", "-A")
    git(dest, "commit", "-q", "-m", "shopcart: order pricing service")
    for branch, (message, edits) in BRANCHES.items():
        git(dest, "checkout", "-q", "-b", branch, "main")
        apply(dest, edits)
        git(dest, "commit", "-q", "-am", message)
    git(dest, "checkout", "-q", "main")
    return dest


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    print(build(Path(sys.argv[1]).expanduser().resolve()))
