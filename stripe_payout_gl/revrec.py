"""ASC 606 deferred revenue waterfall from Stripe invoice line items.

`python3 run.py revrec` calls this module. It loads invoice_lines.csv, runs
the SQL models in sql/revrec, and writes the roll-forward, the waterfall by
line, and balanced monthly QBO and NetSuite journal CSVs.
"""

from __future__ import annotations

import csv
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

import duckdb

from stripe_payout_gl.config import Settings, load_settings
from stripe_payout_gl.errors import InputError
from stripe_payout_gl.load import _load_csv
from stripe_payout_gl.money import as_decimal, format_iso_date, format_money_display, format_us_date
from stripe_payout_gl.pipeline import NETSUITE_COLUMNS, QBO_COLUMNS, _fetch_dicts
from stripe_payout_gl.schema import COA_ALIASES, COA_COLUMNS, COA_REQUIRED

INVOICE_LINE_COLUMNS: tuple[str, ...] = (
    "invoice_line_id",
    "invoice_id",
    "subscription_id",
    "customer_id",
    "line_type",
    "plan_interval",
    "description",
    "invoice_date",
    "period_start",
    "period_end",
    "amount",
    "currency",
    "related_line_id",
)

INVOICE_LINE_REQUIRED: tuple[str, ...] = (
    "invoice_line_id",
    "line_type",
    "invoice_date",
    "period_start",
    "period_end",
    "amount",
)

INVOICE_LINE_ALIASES: dict[str, tuple[str, ...]] = {
    "invoice_line_id": ("invoice_line_id", "line_id", "id"),
    "invoice_id": ("invoice_id", "invoice"),
    "subscription_id": ("subscription_id", "subscription"),
    "customer_id": ("customer_id", "customer"),
    "line_type": ("line_type", "type"),
    "plan_interval": ("plan_interval", "interval"),
    "description": ("description",),
    "invoice_date": ("invoice_date", "date", "created"),
    "period_start": ("period_start", "period_start_date"),
    "period_end": ("period_end", "period_end_date"),
    "amount": ("amount",),
    "currency": ("currency",),
    "related_line_id": ("related_line_id", "original_line_id"),
}

ROLLFORWARD_COLUMNS = (
    "month",
    "beginning_deferred_rev",
    "billings",
    "recognized_rev",
    "credits_adjustments",
    "ending_deferred_rev",
    "variance",
    "tie_status",
)

WATERFALL_COLUMNS = (
    "line_id",
    "invoice_id",
    "customer_id",
    "subscription_id",
    "line_type",
    "invoice_date",
    "period_start",
    "period_end",
    "service_days",
    "amount",
    "recognized_total",
    "unrecognized_remainder",
)

BREAK_MESSAGES = {
    "duplicate_line_id": "appears more than once",
    "missing_line_id": "has a blank invoice_line_id",
    "unknown_line_type": "has a line_type other than subscription, proration, proration_charge, proration_credit, or credit_note",
    "bad_date": "has a missing or unreadable invoice_date, period_start, or period_end",
    "period_end_before_start": "has period_end before period_start",
    "missing_or_zero_amount": "has a missing or zero amount",
    "billing_not_positive": "is a billing line with a negative amount",
    "credit_not_negative": "is a credit line with a positive amount",
    "currency_mismatch": (
        "is not in the settlement currency and was excluded from the "
        "settlement-currency roll-forward and journals"
    ),
}


@dataclass
class RevrecResult:
    connection: duckdb.DuckDBPyConnection
    input_dir: Path
    output_dir: Path
    settings: Settings
    exit_code: int
    summary_text: str
    issues: list[str] = field(default_factory=list)
    output_paths: dict[str, Path] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _invoice_lines_path(input_dir: Path) -> Path:
    """invoice_lines.csv, or invoice_line_items.csv when the first is absent."""
    primary = input_dir / "invoice_lines.csv"
    if primary.is_file():
        return primary
    fallback = input_dir / "invoice_line_items.csv"
    if fallback.is_file():
        return fallback
    return primary


ID_HEADERS = INVOICE_LINE_ALIASES["invoice_line_id"]
DATE_HEADERS = INVOICE_LINE_ALIASES["invoice_date"]


def _prepare_invoice_lines(source: Path, dest: Path) -> list[str]:
    """Fill optional fallbacks and return notes describing what was filled.

    * No invoice_line_id column, or a blank id: a synthetic id row_1, row_2, ...
      by file order. A synthetic id that clashes with a real id gets a suffix.
    * No invoice_date column, or a blank invoice_date: period_start is used.
    """
    notes: list[str] = []
    if not source.is_file():
        raise InputError(f"File was not found: {source}")
    with source.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise InputError(f"{source.name} is empty. Expected a header row.")
        fields = list(reader.fieldnames)
        rows = [dict(r) for r in reader]
    lower = {(f or "").strip().lower(): f for f in fields}

    def find(aliases: tuple[str, ...]) -> str | None:
        for alias in aliases:
            if alias.lower() in lower:
                return lower[alias.lower()]
        return None

    id_col = find(ID_HEADERS)
    date_col = find(DATE_HEADERS)
    start_col = find(INVOICE_LINE_ALIASES["period_start"])

    if id_col is None:
        id_col = "invoice_line_id"
        fields.append(id_col)
    existing = {(r.get(id_col) or "").strip() for r in rows}
    generated = 0
    for index, row in enumerate(rows, start=1):
        if (row.get(id_col) or "").strip():
            continue
        candidate = f"row_{index}"
        suffix = 0
        while candidate in existing:
            suffix += 1
            candidate = f"row_{index}_{suffix}"
        row[id_col] = candidate
        existing.add(candidate)
        generated += 1
    if generated:
        notes.append(
            f"{generated} line(s) had no invoice_line_id. Synthetic ids row_1, row_2, ... "
            "were assigned by file order."
        )

    if date_col is None:
        date_col = "invoice_date"
        fields.append(date_col)
    filled = 0
    if start_col is not None:
        for row in rows:
            if not (row.get(date_col) or "").strip() and (row.get(start_col) or "").strip():
                row[date_col] = row[start_col]
                filled += 1
    if filled:
        notes.append(f"{filled} line(s) had no invoice_date. period_start was used as the invoice date.")

    with dest.open("w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({f: (row.get(f) or "") for f in fields})
    return notes


def _detect_amount_unit(source: Path) -> str:
    """decimal when any amount value has a decimal point, otherwise cents."""
    with source.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        amount_col = None
        for f in reader.fieldnames or []:
            if (f or "").strip().lower() == "amount":
                amount_col = f
        if amount_col is None:
            return "cents"
        for row in reader:
            if "." in (row.get(amount_col) or ""):
                return "decimal"
    return "cents"


def run_revrec(
    *,
    input_dir: Path,
    output_dir: Path,
    settings_path: Path,
    coa_path: Path,
    sql_dir: Path,
    amount_unit: str | None = None,
) -> RevrecResult:
    settings = load_settings(settings_path)
    forced_unit = amount_unit
    connection = duckdb.connect(database=":memory:")
    connection.execute("SET enable_progress_bar = false")
    prep_dir = tempfile.TemporaryDirectory(prefix="revrec_prep_")
    try:
        source_path = _invoice_lines_path(input_dir)
        prepared = Path(prep_dir.name) / "invoice_lines.csv"
        notes = _prepare_invoice_lines(source_path, prepared) if source_path.is_file() else []
        if not source_path.is_file():
            prepared = source_path
        if forced_unit is not None and forced_unit.strip().lower() != "auto":
            settings = settings.with_amount_unit(forced_unit)
        elif forced_unit is None and settings.amount_unit == "decimal":
            pass
        elif prepared.is_file():
            detected = _detect_amount_unit(prepared)
            if detected != settings.amount_unit:
                notes.append(
                    "Amount unit: decimal detected because amount values contain a decimal point."
                )
            settings = replace(settings, amount_unit=detected)
        _load_csv(
            connection,
            source=prepared,
            table="raw_invoice_lines",
            columns=INVOICE_LINE_COLUMNS,
            required=INVOICE_LINE_REQUIRED,
            aliases=INVOICE_LINE_ALIASES,
        )
        _load_csv(
            connection,
            source=coa_path,
            table="revrec_coa_mapping",
            columns=COA_COLUMNS,
            required=COA_REQUIRED,
            aliases=COA_ALIASES,
        )
        connection.execute(
            """
            CREATE OR REPLACE TABLE run_settings AS
            SELECT ? AS amount_unit, ? AS vendor_name, ? AS subsidiary,
                   ? AS brand_name, ? AS settlement_currency
            """,
            [
                settings.amount_unit,
                settings.vendor_name,
                settings.subsidiary,
                settings.brand_name,
                settings.settlement_currency,
            ],
        )
        files = sorted(path for path in sql_dir.glob("*.sql") if path.is_file())
        if not files:
            raise InputError(f"No SQL files were found in {sql_dir}.")
        for path in files:
            try:
                connection.execute(path.read_text(encoding="utf-8"))
            except duckdb.ConversionException as exc:
                raise InputError(
                    f"Could not parse a money value while running {path.name}. "
                    "Amounts must be integer minor units when amount_unit is cents, "
                    f"or major units when amount_unit is decimal. DuckDB reported: {exc}"
                ) from exc
            except duckdb.Error as exc:
                raise InputError(f"SQL failed in {path.name}: {exc}") from exc

        issues = _collect_issues(connection)
        output_dir.mkdir(parents=True, exist_ok=True)
        output_paths = {
            "deferred_revenue_rollforward": output_dir / "deferred_revenue_rollforward.csv",
            "deferred_revenue_waterfall": output_dir / "deferred_revenue_waterfall.csv",
            "qbo_revrec_journal_entries": output_dir / "qbo_revrec_journal_entries.csv",
            "netsuite_revrec_journal_entries": output_dir / "netsuite_revrec_journal_entries.csv",
        }
        rollforward = _fetch_dicts(
            connection, "SELECT * FROM deferred_revenue_rollforward ORDER BY month_start"
        )
        waterfall = _fetch_dicts(
            connection,
            "SELECT * FROM deferred_revenue_waterfall_by_line ORDER BY invoice_date, line_id",
        )
        journals = _fetch_dicts(
            connection, "SELECT * FROM revrec_journal_balance ORDER BY journal_date"
        )
        _write_rollforward(output_paths["deferred_revenue_rollforward"], rollforward)
        _write_waterfall(output_paths["deferred_revenue_waterfall"], waterfall)
        _write_journal(
            connection,
            output_paths["qbo_revrec_journal_entries"],
            view="revrec_qbo_journal_entries",
            columns=QBO_COLUMNS,
            date_column="JournalDate",
            id_column="JournalNo",
            debit_column="Debits",
            credit_column="Credits",
            account_column="AccountName",
        )
        _write_journal(
            connection,
            output_paths["netsuite_revrec_journal_entries"],
            view="revrec_netsuite_journal_entries",
            columns=NETSUITE_COLUMNS,
            date_column="Date",
            id_column="External ID",
            debit_column="Debit",
            credit_column="Credit",
            account_column="Account",
        )
        summary = _render_summary(
            settings=settings,
            input_dir=input_dir,
            output_paths=output_paths,
            rollforward=rollforward,
            journals=journals,
            lines=len(waterfall),
            issues=issues,
            notes=notes,
        )
        return RevrecResult(
            connection=connection,
            input_dir=input_dir,
            output_dir=output_dir,
            settings=settings,
            exit_code=1 if issues else 0,
            summary_text=summary,
            issues=issues,
            output_paths=output_paths,
            notes=notes,
        )
    except Exception:
        connection.close()
        raise
    finally:
        prep_dir.cleanup()


def _collect_issues(connection: duckdb.DuckDBPyConnection) -> list[str]:
    issues: list[str] = []
    for line_id, break_type in connection.execute(
        "SELECT line_id, break_type FROM revrec_input_breaks ORDER BY line_id, break_type"
    ).fetchall():
        label = line_id if line_id is not None else "(blank)"
        issues.append(f"Invoice line {label} {BREAK_MESSAGES.get(break_type, break_type)}.")

    for row in _fetch_dicts(
        connection,
        "SELECT line_id, unrecognized_remainder FROM deferred_revenue_waterfall_by_line "
        "WHERE unrecognized_remainder <> 0 ORDER BY line_id",
    ):
        issues.append(
            f"Invoice line {row['line_id']} schedule does not sum to its amount "
            f"(remainder {as_decimal(row['unrecognized_remainder'])})."
        )

    for row in _fetch_dicts(
        connection,
        "SELECT line_id, credit_amount, credit_to_revenue, credit_to_deferred FROM revrec_credit_split "
        "WHERE credit_amount <> credit_to_revenue + credit_to_deferred ORDER BY line_id",
    ):
        issues.append(f"Credit line {row['line_id']} split does not sum to the credit amount.")

    for row in _fetch_dicts(
        connection,
        "SELECT month, variance FROM deferred_revenue_rollforward WHERE tie_status <> 'TIED' ORDER BY month_start",
    ):
        issues.append(
            f"Deferred revenue roll-forward does not tie in {row['month']} "
            f"(variance {as_decimal(row['variance'])})."
        )

    for row in _fetch_dicts(
        connection,
        "SELECT journal_no, total_debit, total_credit FROM revrec_journal_balance "
        "WHERE balance_status <> 'BALANCED' ORDER BY journal_date",
    ):
        issues.append(
            f"Journal {row['journal_no']} debits {as_decimal(row['total_debit'])} "
            f"credits {as_decimal(row['total_credit'])}."
        )

    for row in _fetch_dicts(
        connection,
        "SELECT month_end, ending_deferred_rev, deferred_gl_balance FROM revrec_deferred_gl_check "
        "WHERE ending_deferred_rev <> deferred_gl_balance ORDER BY month_end",
    ):
        issues.append(
            f"Deferred revenue journal balance at {row['month_end']} is {row['deferred_gl_balance']}, "
            f"roll-forward ending balance is {row['ending_deferred_rev']}."
        )

    for (bucket,) in connection.execute(
        """
        SELECT DISTINCT g.bucket FROM revrec_journal_lines g
        WHERE NOT EXISTS (SELECT 1 FROM revrec_coa_mapping c WHERE c.bucket = g.bucket)
        ORDER BY g.bucket
        """
    ).fetchall():
        issues.append(f"ASC 606 chart of accounts is missing bucket '{bucket}'.")
    return issues


def _money(value: object) -> str:
    return f"{as_decimal(value):.2f}"


def _write_rollforward(path: Path, rows: list[dict]) -> None:
    out = []
    for row in rows:
        out.append(
            [row["month"]]
            + [_money(row[c]) for c in ROLLFORWARD_COLUMNS[1:-1]]
            + [row["tie_status"]]
        )
    _write_csv(path, ROLLFORWARD_COLUMNS, out)


def _write_waterfall(path: Path, rows: list[dict]) -> None:
    out = []
    for row in rows:
        rendered = []
        for column in WATERFALL_COLUMNS:
            value = row[column]
            if column in ("invoice_date", "period_start", "period_end"):
                rendered.append(format_iso_date(value))
            elif column in ("amount", "recognized_total", "unrecognized_remainder"):
                rendered.append(_money(value))
            else:
                rendered.append("" if value is None else str(value))
        out.append(rendered)
    _write_csv(path, WATERFALL_COLUMNS, out)


def _write_journal(
    connection: duckdb.DuckDBPyConnection,
    path: Path,
    *,
    view: str,
    columns: tuple[str, ...],
    date_column: str,
    id_column: str,
    debit_column: str,
    credit_column: str,
    account_column: str,
) -> None:
    quoted = ", ".join(f'"{c}"' for c in columns)
    rows = connection.execute(
        f'SELECT {quoted}, sort_date FROM {view} '
        f'ORDER BY sort_date, "{id_column}", sort_order, "{account_column}"'
    ).fetchall()
    out = []
    for row in rows:
        record = dict(zip(columns, row[:-1], strict=True))
        rendered = []
        for column in columns:
            value = record[column]
            if column == date_column:
                rendered.append(format_us_date(row[-1]))
            elif column in (debit_column, credit_column):
                rendered.append("" if as_decimal(value) == 0 else _money(value))
            else:
                rendered.append("" if value is None else str(value))
        out.append(rendered)
    _write_csv(path, columns, out)


def _write_csv(path: Path, headers: tuple[str, ...], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def _table(headers: list[str], rows: list[list[str]], aligns: list[str]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    def fmt(row: list[str]) -> str:
        return "  ".join(
            cell.rjust(widths[i]) if aligns[i] == "right" else cell.ljust(widths[i])
            for i, cell in enumerate(row)
        )
    lines = [fmt(headers), "  ".join("-" * w for w in widths)]
    lines.extend(fmt(r) for r in rows)
    return "\n".join(lines)


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path.resolve())


def _render_summary(
    *,
    settings: Settings,
    input_dir: Path,
    output_paths: dict[str, Path],
    rollforward: list[dict],
    journals: list[dict],
    lines: int,
    issues: list[str],
    notes: list[str] | None = None,
) -> str:
    unit = "cents (integer minor units)" if settings.amount_unit == "cents" else "decimal (major units)"
    out = [
        "stripe-payout-to-gl-duckdb",
        f"{settings.brand_name} local DuckDB ASC 606 deferred revenue waterfall",
        "",
        f"Input:             {input_dir}",
        f"Amount unit:       {unit}",
        f"Currency:          {settings.settlement_currency.upper()}",
        f"Invoice lines:     {lines}",
        f"Journal entries:   {len(journals)}",
        *[f"Note: {note}" for note in (notes or [])],
        "",
        "Deferred revenue roll-forward",
    ]
    out.append(
        _table(
            ["month", "beginning", "billings", "recognized", "credits", "ending", "variance", "status"],
            [
                [
                    row["month"],
                    format_money_display(row["beginning_deferred_rev"]),
                    format_money_display(row["billings"]),
                    format_money_display(row["recognized_rev"]),
                    format_money_display(row["credits_adjustments"]),
                    format_money_display(row["ending_deferred_rev"]),
                    format_money_display(row["variance"]),
                    row["tie_status"],
                ]
                for row in rollforward
            ],
            ["left", "right", "right", "right", "right", "right", "right", "left"],
        )
    )
    out.extend(["", "Journal entry balance"])
    out.append(
        _table(
            ["journal_no", "date", "debits", "credits", "variance", "status"],
            [
                [
                    row["journal_no"],
                    format_iso_date(row["journal_date"]),
                    format_money_display(row["total_debit"]),
                    format_money_display(row["total_credit"]),
                    format_money_display(row["variance"]),
                    row["balance_status"],
                ]
                for row in journals
            ],
            ["left", "left", "right", "right", "right", "left"],
        )
    )
    out.append("")
    if issues:
        out.append(f"Result: {len(issues)} issue(s) found.")
        out.extend(f"  - {issue}" for issue in issues)
    else:
        tied = sum(1 for r in rollforward if r["tie_status"] == "TIED")
        balanced = sum(1 for j in journals if j["balance_status"] == "BALANCED")
        out.append(
            f"Result: {tied} month(s) tied, {balanced} journal entries balanced."
        )
        out.append("Roll-forward variance: $0.00 in every month.")
        out.append("Journal check: total debits equal total credits on every journal.")
        if rollforward:
            last = rollforward[-1]
            net = as_decimal(last["net_billings_to_date"])
            recognized = as_decimal(last["recognized_to_date"])
            ending = as_decimal(last["ending_deferred_rev"])
            out.append(
                f"Totals: recognized {format_money_display(recognized)} + ending deferred "
                f"{format_money_display(ending)} = net billings {format_money_display(net)}."
            )
    out.append("")
    for label, path in output_paths.items():
        out.append(f"Wrote {label}: {_display_path(path)}")
    out.append("")
    return "\n".join(out)
