"""Command-line entrypoint. `python3 run.py` calls this module."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from stripe_payout_gl.errors import InputError
from stripe_payout_gl.pipeline import run_pipeline


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def build_parser() -> argparse.ArgumentParser:
    root = repo_root()
    parser = argparse.ArgumentParser(
        prog="run.py",
        description=(
            "Tie Stripe balance transactions and payouts to the bank deposit, "
            "then write balanced QuickBooks Online and NetSuite journal CSVs. "
            "Uses local DuckDB. No warehouse is required."
        ),
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=root / "sample_data",
        help="Directory with balance_transactions.csv and payouts.csv. Default: sample_data.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=root / "output",
        help="Directory for the reconciliation and journal CSVs. Default: output.",
    )
    parser.add_argument(
        "--settings",
        type=Path,
        default=root / "config" / "settings.toml",
        help="TOML settings. brand_name and amount_unit live here.",
    )
    parser.add_argument(
        "--coa",
        type=Path,
        default=root / "config" / "coa_mapping.csv",
        help="Chart of accounts mapping CSV.",
    )
    parser.add_argument(
        "--sql-dir",
        type=Path,
        default=root / "sql",
        help="Directory of DuckDB SQL models. Default: sql.",
    )
    parser.add_argument(
        "--amount-unit",
        choices=("cents", "decimal"),
        default=None,
        help="Override settings.toml amount_unit for this run.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_pipeline(
            input_dir=args.input_dir,
            output_dir=args.output_dir,
            settings_path=args.settings,
            coa_path=args.coa,
            sql_dir=args.sql_dir,
            amount_unit=args.amount_unit,
        )
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(result.summary_text)
    if not result.summary_text.endswith("\n"):
        sys.stdout.write("\n")
    result.connection.close()
    return result.exit_code
