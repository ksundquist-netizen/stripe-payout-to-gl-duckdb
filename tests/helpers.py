"""Shared fixtures for the accounting tests. Money stays in Decimal."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

from stripe_payout_gl.pipeline import PipelineResult, run_pipeline
from stripe_payout_gl.schema import BALANCE_TRANSACTION_COLUMNS, PAYOUT_COLUMNS

ROOT = Path(__file__).resolve().parents[1]
CENT = Decimal("0.01")


def dec(value: object) -> Decimal:
    if isinstance(value, float):
        raise AssertionError(f"money value leaked through float: {value}")
    if isinstance(value, Decimal):
        return value.quantize(CENT)
    if isinstance(value, int):
        return Decimal(value).quantize(CENT)
    if isinstance(value, str):
        return Decimal(value).quantize(CENT)
    raise AssertionError(f"unexpected money type {type(value).__name__}: {value}")


def write_csv(path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in columns})


def bt(**overrides: object) -> dict[str, str]:
    row = {column: "" for column in BALANCE_TRANSACTION_COLUMNS}
    row.update(
        {
            "currency": "usd",
            "status": "available",
            "type": "charge",
            "reporting_category": "charge",
            "customer_facing_currency": "usd",
        }
    )
    for key, value in overrides.items():
        row[key] = "" if value is None else str(value)
    if row["customer_facing_amount"] == "" and row["type"] != "payout" and row["amount"] != "":
        row["customer_facing_amount"] = row["amount"]
    return row


def payout(**overrides: object) -> dict[str, str]:
    row = {column: "" for column in PAYOUT_COLUMNS}
    row.update(
        {
            "currency": "usd",
            "status": "paid",
            "type": "bank_account",
            "method": "standard",
            "automatic": "true",
            "statement_descriptor": "TEST",
            "destination": "ba_test",
        }
    )
    for key, value in overrides.items():
        row[key] = "" if value is None else str(value)
    return row


def run_dir(
    tmp_path: Path,
    *,
    input_dir: Path | None = None,
    balance_rows: list[dict[str, str]] | None = None,
    payout_rows: list[dict[str, str]] | None = None,
    amount_unit: str | None = None,
    coa_path: Path | None = None,
    settings_path: Path | None = None,
    name: str = "case",
) -> PipelineResult:
    if input_dir is None:
        if balance_rows is None or payout_rows is None:
            raise AssertionError("balance_rows and payout_rows are required without input_dir")
        input_dir = tmp_path / name
        write_csv(input_dir / "balance_transactions.csv", BALANCE_TRANSACTION_COLUMNS, balance_rows)
        write_csv(input_dir / "payouts.csv", PAYOUT_COLUMNS, payout_rows)
    return run_pipeline(
        input_dir=input_dir,
        output_dir=tmp_path / f"{name}-out",
        settings_path=settings_path or ROOT / "config" / "settings.toml",
        coa_path=coa_path or ROOT / "config" / "coa_mapping.csv",
        sql_dir=ROOT / "sql",
        amount_unit=amount_unit,
    )


def scalar(result: PipelineResult, sql: str, params: list | None = None) -> object:
    row = result.connection.execute(sql, params or []).fetchone()
    if row is None:
        raise AssertionError(f"query returned no row: {sql}")
    return row[0]
