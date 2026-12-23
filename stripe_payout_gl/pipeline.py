"""Run the DuckDB models and write the tie-out outputs."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field, replace
from pathlib import Path

import duckdb

from stripe_payout_gl.config import Settings
from stripe_payout_gl.errors import InputError
from stripe_payout_gl.load import load_inputs
from stripe_payout_gl.money import as_decimal, format_amount, format_iso_date, format_us_date
from stripe_payout_gl.summary import render_summary

RECONCILIATION_COLUMNS = (
    "payout_id",
    "arrival_date",
    "method",
    "currency",
    "bank_deposit",
    "component_sum",
    "variance",
    "tie_status",
    "gross_charges",
    "refunds",
    "disputes",
    "dispute_fees",
    "processing_fees",
    "fx_gain_loss",
    "reserve_holds",
    "other_adjustments",
    "component_count",
)

QBO_COLUMNS = (
    "JournalNo",
    "JournalDate",
    "AccountName",
    "Debits",
    "Credits",
    "Description",
    "Name",
)

NETSUITE_COLUMNS = (
    "External ID",
    "Date",
    "Account",
    "Debit",
    "Credit",
    "Memo",
    "Subsidiary",
)

MONEY_RECON_COLUMNS = {
    "bank_deposit",
    "component_sum",
    "variance",
    "gross_charges",
    "refunds",
    "disputes",
    "dispute_fees",
    "processing_fees",
    "fx_gain_loss",
    "reserve_holds",
    "other_adjustments",
}


@dataclass
class PipelineResult:
    connection: duckdb.DuckDBPyConnection
    input_dir: Path
    output_dir: Path
    settings: Settings
    exit_code: int
    summary_text: str
    issues: list[str] = field(default_factory=list)
    output_paths: dict[str, Path] = field(default_factory=dict)



def _detect_amount_unit(*paths: Path) -> str:
    """decimal when any amount, fee, net, or customer_facing_amount has a decimal point."""
    columns = {"amount", "fee", "net", "customer_facing_amount"}
    for path in paths:
        if not path.is_file():
            continue
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            wanted = [f for f in (reader.fieldnames or []) if (f or "").strip().lower() in columns]
            for row in reader:
                if any("." in (row.get(f) or "") for f in wanted):
                    return "decimal"
    return "cents"


def run_pipeline(
    *,
    input_dir: Path,
    output_dir: Path,
    settings_path: Path,
    coa_path: Path,
    sql_dir: Path,
    amount_unit: str | None = None,
) -> PipelineResult:
    settings = Settings() if settings_path is None else _load(settings_path)
    if amount_unit is not None and amount_unit.strip().lower() != "auto":
        settings = settings.with_amount_unit(amount_unit)
    elif not (amount_unit is None and settings.amount_unit == "decimal"):
        # Not forced: decimal when a money column contains a decimal point, else cents.
        detected = _detect_amount_unit(input_dir / "balance_transactions.csv", input_dir / "payouts.csv")
        settings = replace(settings, amount_unit=detected)

    balance_path = input_dir / "balance_transactions.csv"
    payouts_path = input_dir / "payouts.csv"
    connection = duckdb.connect(database=":memory:")
    connection.execute("SET enable_progress_bar = false")
    try:
        load_inputs(
            connection,
            balance_transactions_path=balance_path,
            payouts_path=payouts_path,
            coa_path=coa_path,
            settings=settings,
        )
        _execute_sql(connection, sql_dir)
        issues = _collect_issues(connection)
        output_dir.mkdir(parents=True, exist_ok=True)
        output_paths = {
            "payout_reconciliation": output_dir / "payout_reconciliation.csv",
            "qbo_journal_entries": output_dir / "qbo_journal_entries.csv",
            "netsuite_journal_entries": output_dir / "netsuite_journal_entries.csv",
        }
        payouts = _fetch_dicts(
            connection,
            """
            SELECT *
            FROM payout_reconciliation
            ORDER BY arrival_date, payout_id
            """,
        )
        journals = _fetch_dicts(
            connection,
            """
            SELECT *
            FROM journal_balance
            ORDER BY journal_date, journal_no
            """,
        )
        rollforward = _fetch_dicts(
            connection,
            """
            SELECT *
            FROM stripe_clearing_rollforward
            ORDER BY month_end
            """,
        )
        _write_reconciliation(output_paths["payout_reconciliation"], payouts)
        _write_qbo(connection, output_paths["qbo_journal_entries"])
        _write_netsuite(connection, output_paths["netsuite_journal_entries"])
        summary = render_summary(
            settings=settings,
            input_dir=input_dir,
            output_paths=output_paths,
            payouts=payouts,
            journals=journals,
            rollforward=rollforward,
            issues=issues,
        )
        return PipelineResult(
            connection=connection,
            input_dir=input_dir,
            output_dir=output_dir,
            settings=settings,
            exit_code=1 if issues else 0,
            summary_text=summary,
            issues=issues,
            output_paths=output_paths,
        )
    except Exception:
        connection.close()
        raise


def _load(settings_path: Path) -> Settings:
    from stripe_payout_gl.config import load_settings

    return load_settings(settings_path)


def _execute_sql(connection: duckdb.DuckDBPyConnection, sql_dir: Path) -> None:
    files = sorted(path for path in sql_dir.glob("*.sql") if path.is_file())
    if not files:
        raise InputError(f"No SQL files were found in {sql_dir}.")
    for path in files:
        script = path.read_text(encoding="utf-8")
        try:
            connection.execute(script)
        except duckdb.ConversionException as exc:
            raise InputError(
                f"Could not parse a money or date value while running {path.name}. "
                "Amounts must be integer minor units when amount_unit is cents, "
                "or major units when amount_unit is decimal. "
                "Dates must be ISO-8601. "
                f"DuckDB reported: {exc}"
            ) from exc
        except duckdb.Error as exc:
            raise InputError(f"SQL failed in {path.name}: {exc}") from exc


def _collect_issues(connection: duckdb.DuckDBPyConnection) -> list[str]:
    issues: list[str] = []

    duplicate_ids = connection.execute(
        """
        SELECT id, COUNT(*) AS n
        FROM stg_stripe_balance_transactions
        GROUP BY id
        HAVING COUNT(*) > 1
        ORDER BY id
        """
    ).fetchall()
    for bt_id, count in duplicate_ids:
        issues.append(f"Duplicate balance transaction id {bt_id} appears {count} times.")

    duplicate_payouts = connection.execute(
        """
        SELECT payout_id, COUNT(*) AS n
        FROM payouts_norm
        GROUP BY payout_id
        HAVING COUNT(*) > 1
        ORDER BY payout_id
        """
    ).fetchall()
    for payout_id, count in duplicate_payouts:
        issues.append(f"Duplicate payout id {payout_id} appears {count} times.")

    for row in connection.execute(
        """
        SELECT id, break_type, break_amount
        FROM data_quality_breaks
        ORDER BY break_type, id
        """
    ).fetchall():
        bt_id, break_type, break_amount = row
        if break_type == "reported_net":
            issues.append(
                f"Balance transaction {bt_id} reported net does not equal amount minus fee "
                f"(difference {break_amount})."
            )
        elif break_type == "buckets":
            issues.append(
                f"Balance transaction {bt_id} accounting buckets do not sum to net "
                f"(difference {break_amount})."
            )
        elif break_type == "fx_rate_missing":
            issues.append(
                f"Balance transaction {bt_id} has a presentment currency that differs from "
                "settlement currency but no exchange rate, so FX rounding cannot be split out."
            )
        else:
            issues.append(f"Balance transaction {bt_id} failed check {break_type}.")

    # Column-sum check, independent of the bucket_break expression in the view.
    drifted = connection.execute(
        """
        SELECT id
        FROM stg_stripe_balance_transactions
        WHERE NOT is_payout
          AND (
              gross_charges + refunds + disputes + dispute_fees + processing_fees
              + fx_gain_loss + reserve_holds + other_adjustments
          ) <> line_net
        ORDER BY id
        """
    ).fetchall()
    already = {issue for issue in issues if "accounting buckets" in issue}
    for (bt_id,) in drifted:
        message = (
            f"Balance transaction {bt_id} accounting buckets do not sum to net "
            "(column total)."
        )
        if not any(bt_id in item and "accounting buckets" in item for item in already):
            issues.append(message)

    for (payout_id,) in connection.execute(
        "SELECT payout_id FROM orphan_payout_ids ORDER BY payout_id"
    ).fetchall():
        issues.append(
            f"Payout id {payout_id} is on balance transactions but not in payouts.csv."
        )

    for row in _fetch_dicts(
        connection,
        """
        SELECT payout_id, variance, tie_status
        FROM payout_reconciliation
        WHERE tie_status <> 'TIED'
        ORDER BY arrival_date, payout_id
        """,
    ):
        issues.append(
            f"Payout {row['payout_id']} variance is {as_decimal(row['variance'])} "
            f"({row['tie_status']})."
        )

    for row in _fetch_dicts(
        connection,
        """
        SELECT journal_no, total_debit, total_credit, variance, balance_status
        FROM journal_balance
        WHERE balance_status <> 'BALANCED'
        ORDER BY journal_date, journal_no
        """,
    ):
        issues.append(
            f"Journal {row['journal_no']} debits {as_decimal(row['total_debit'])} "
            f"credits {as_decimal(row['total_credit'])} "
            f"({row['balance_status']})."
        )

    for row in _fetch_dicts(
        connection,
        """
        SELECT month_end, variance, tie_status
        FROM stripe_clearing_rollforward
        WHERE tie_status <> 'TIED'
        ORDER BY month_end
        """,
    ):
        issues.append(
            f"Stripe Clearing rollforward does not tie at {row['month_end']} "
            f"(variance {as_decimal(row['variance'])})."
        )

    clearing_gap = connection.execute(
        """
        SELECT
            r.month_end,
            r.pending_net,
            CAST(COALESCE(SUM(l.debit - l.credit), 0) AS DECIMAL(18, 2)) AS journal_clearing
        FROM stripe_clearing_rollforward r
        LEFT JOIN gl_journal_lines l
            ON l.bucket = 'stripe_clearing'
           AND l.journal_date <= r.month_end
        GROUP BY r.month_end, r.pending_net
        HAVING r.pending_net <> CAST(COALESCE(SUM(l.debit - l.credit), 0) AS DECIMAL(18, 2))
        ORDER BY r.month_end
        """
    ).fetchall()
    for month_end, pending_net, journal_clearing in clearing_gap:
        issues.append(
            f"Stripe Clearing journal balance at {month_end} is {journal_clearing}, "
            f"pending activity is {pending_net}."
        )

    missing_buckets = connection.execute(
        """
        SELECT DISTINCT g.bucket
        FROM gl_journal_lines g
        WHERE NOT EXISTS (
            SELECT 1 FROM coa_mapping c WHERE c.bucket = g.bucket
        )
        ORDER BY g.bucket
        """
    ).fetchall()
    for (bucket,) in missing_buckets:
        issues.append(f"Chart of accounts is missing bucket '{bucket}'.")

    return issues


def _write_reconciliation(path: Path, rows: list[dict]) -> None:
    output_rows = []
    for row in rows:
        rendered = []
        for column in RECONCILIATION_COLUMNS:
            value = row[column]
            if column == "arrival_date":
                rendered.append(format_iso_date(value))
            elif column in MONEY_RECON_COLUMNS:
                rendered.append(format_amount(value))
            else:
                rendered.append("" if value is None else str(value))
        output_rows.append(rendered)
    _write_csv(path, RECONCILIATION_COLUMNS, output_rows)


def _write_qbo(connection: duckdb.DuckDBPyConnection, path: Path) -> None:
    rows = connection.execute(
        """
        SELECT
            "JournalNo",
            sort_date,
            "AccountName",
            "Debits",
            "Credits",
            "Description",
            "Name",
            sort_order
        FROM qbo_journal_entries
        ORDER BY sort_date, "JournalNo", sort_order, "AccountName"
        """
    ).fetchall()
    output_rows = [
        [
            journal_no,
            format_us_date(sort_date),
            account_name,
            format_amount(debit, blank_zero=True),
            format_amount(credit, blank_zero=True),
            description,
            name,
        ]
        for journal_no, sort_date, account_name, debit, credit, description, name, _sort in rows
    ]
    _write_csv(path, QBO_COLUMNS, output_rows)


def _write_netsuite(connection: duckdb.DuckDBPyConnection, path: Path) -> None:
    rows = connection.execute(
        """
        SELECT
            "External ID",
            sort_date,
            "Account",
            "Debit",
            "Credit",
            "Memo",
            "Subsidiary",
            sort_order
        FROM netsuite_journal_entries
        ORDER BY sort_date, "External ID", sort_order, "Account"
        """
    ).fetchall()
    output_rows = [
        [
            external_id,
            format_us_date(sort_date),
            account,
            format_amount(debit, blank_zero=True),
            format_amount(credit, blank_zero=True),
            memo,
            subsidiary,
        ]
        for external_id, sort_date, account, debit, credit, memo, subsidiary, _sort in rows
    ]
    _write_csv(path, NETSUITE_COLUMNS, output_rows)


def _write_csv(path: Path, headers: tuple[str, ...], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def _fetch_dicts(connection: duckdb.DuckDBPyConnection, sql: str) -> list[dict]:
    cursor = connection.execute(sql)
    columns = [item[0] for item in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
