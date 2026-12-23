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
        choices=("cents", "decimal", "auto"),
        default=None,
        help=(
            "Override settings.toml amount_unit for this run. Without it, decimal is "
            "detected when money values contain a decimal point, otherwise cents."
        ),
    )
    return parser


def build_revrec_parser() -> argparse.ArgumentParser:
    root = repo_root()
    parser = argparse.ArgumentParser(
        prog="run.py revrec",
        description=(
            "Build an ASC 606 deferred revenue waterfall from Stripe invoice line items, "
            "then write balanced monthly QuickBooks Online and NetSuite journal CSVs. "
            "Uses local DuckDB. No warehouse is required."
        ),
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=root / "sample_data" / "revrec",
        help="Directory with invoice_lines.csv. Default: sample_data/revrec.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=root / "output",
        help="Directory for the roll-forward, waterfall, and journal CSVs. Default: output.",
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
        default=root / "config" / "revrec_coa_mapping.csv",
        help="ASC 606 chart of accounts mapping CSV.",
    )
    parser.add_argument(
        "--sql-dir",
        type=Path,
        default=root / "sql" / "revrec",
        help="Directory of ASC 606 DuckDB SQL models. Default: sql/revrec.",
    )
    parser.add_argument(
        "--amount-unit",
        choices=("cents", "decimal", "auto"),
        default=None,
        help=(
            "Override settings.toml amount_unit for this run. Without it, decimal is "
            "detected when amount values contain a decimal point, otherwise cents."
        ),
    )
    return parser


def _revrec_main(argv: list[str]) -> int:
    from stripe_payout_gl.revrec import run_revrec

    args = build_revrec_parser().parse_args(argv)
    try:
        result = run_revrec(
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


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "revrec":
        return _revrec_main(args_list[1:])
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
