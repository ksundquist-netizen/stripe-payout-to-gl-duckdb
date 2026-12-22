"""Load Stripe CSVs and the chart of accounts into an open DuckDB connection.

Values stay strings until the SQL models cast them to DECIMAL. Nothing in this
module uses binary floating point.
"""

from __future__ import annotations

import csv
import tempfile
from pathlib import Path

import duckdb

from stripe_payout_gl.config import Settings
from stripe_payout_gl.errors import InputError
from stripe_payout_gl.schema import (
    BALANCE_TRANSACTION_ALIASES,
    BALANCE_TRANSACTION_COLUMNS,
    BALANCE_TRANSACTION_REQUIRED,
    COA_ALIASES,
    COA_COLUMNS,
    COA_REQUIRED,
    PAYOUT_ALIASES,
    PAYOUT_COLUMNS,
    PAYOUT_REQUIRED,
)


def load_inputs(
    connection: duckdb.DuckDBPyConnection,
    *,
    balance_transactions_path: Path,
    payouts_path: Path,
    coa_path: Path,
    settings: Settings,
) -> None:
    """Create raw_balance_transactions, raw_payouts, coa_mapping, and run_settings."""
    _load_csv(
        connection,
        source=balance_transactions_path,
        table="raw_balance_transactions",
        columns=BALANCE_TRANSACTION_COLUMNS,
        required=BALANCE_TRANSACTION_REQUIRED,
        aliases=BALANCE_TRANSACTION_ALIASES,
    )
    _load_csv(
        connection,
        source=payouts_path,
        table="raw_payouts",
        columns=PAYOUT_COLUMNS,
        required=PAYOUT_REQUIRED,
        aliases=PAYOUT_ALIASES,
    )
    _load_csv(
        connection,
        source=coa_path,
        table="coa_mapping",
        columns=COA_COLUMNS,
        required=COA_REQUIRED,
        aliases=COA_ALIASES,
    )
    _reject_duplicate_buckets(connection, coa_path)
    connection.execute(
        """
        CREATE OR REPLACE TABLE run_settings (
            amount_unit VARCHAR,
            vendor_name VARCHAR,
            subsidiary VARCHAR,
            brand_name VARCHAR,
            settlement_currency VARCHAR
        )
        """
    )
    connection.execute(
        "INSERT INTO run_settings VALUES (?, ?, ?, ?, ?)",
        [
            settings.amount_unit,
            settings.vendor_name,
            settings.subsidiary,
            settings.brand_name,
            settings.settlement_currency,
        ],
    )


def _reject_duplicate_buckets(connection: duckdb.DuckDBPyConnection, coa_path: Path) -> None:
    duplicates = connection.execute(
        """
        SELECT bucket
        FROM coa_mapping
        WHERE length(trim(bucket)) > 0
        GROUP BY bucket
        HAVING COUNT(*) > 1
        ORDER BY bucket
        """
    ).fetchall()
    if not duplicates:
        return
    names = ", ".join(row[0] for row in duplicates)
    raise InputError(f"{coa_path.name} has duplicate chart-of-accounts buckets: {names}.")


def _load_csv(
    connection: duckdb.DuckDBPyConnection,
    *,
    source: Path,
    table: str,
    columns: tuple[str, ...],
    required: tuple[str, ...],
    aliases: dict[str, tuple[str, ...]],
) -> None:
    if not source.is_file():
        raise InputError(f"File was not found: {source}")

    with tempfile.TemporaryDirectory(prefix="stripe_gl_") as tmp_dir:
        normalized = Path(tmp_dir) / f"{table}.csv"
        row_count = _normalize_csv(
            source=source,
            dest=normalized,
            columns=columns,
            required=required,
            aliases=aliases,
        )
        if row_count == 0:
            raise InputError(f"{source.name} has a header but no data rows.")
        # all_varchar keeps ids and money as text. SQL casts money to DECIMAL.
        connection.execute(
            f"""
            CREATE OR REPLACE TABLE {table} AS
            SELECT * FROM read_csv(?, header = true, all_varchar = true)
            """,
            [str(normalized)],
        )


def _normalize_csv(
    *,
    source: Path,
    dest: Path,
    columns: tuple[str, ...],
    required: tuple[str, ...],
    aliases: dict[str, tuple[str, ...]],
) -> int:
    with source.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise InputError(f"{source.name} is empty. Expected a header row.")
        lookup: dict[str, str] = {}
        for field in reader.fieldnames:
            if field is None:
                continue
            lookup[field.strip().lower()] = field

        mapping: dict[str, str | None] = {}
        missing: list[str] = []
        for column in columns:
            original = None
            for alias in aliases[column]:
                found = lookup.get(alias.lower())
                if found is not None:
                    original = found
                    break
            if original is None and column in required:
                accepted = ", ".join(aliases[column])
                missing.append(f"{column} (accepted headers: {accepted})")
            mapping[column] = original
        if missing:
            detail = "; ".join(missing)
            raise InputError(f"{source.name} is missing required columns: {detail}.")

        rows_written = 0
        with dest.open("w", newline="", encoding="utf-8") as out_handle:
            writer = csv.DictWriter(out_handle, fieldnames=list(columns), lineterminator="\n")
            writer.writeheader()
            for raw_row in reader:
                exported = {}
                blank = True
                for column, original in mapping.items():
                    if original is None:
                        value = ""
                    else:
                        cell = raw_row.get(original)
                        value = "" if cell is None else cell.strip()
                    if value != "":
                        blank = False
                    exported[column] = value
                if blank:
                    continue
                writer.writerow(exported)
                rows_written += 1
        return rows_written
