"""Terminal summary for a completed tie-out run."""

from __future__ import annotations

from pathlib import Path

from stripe_payout_gl.config import Settings
from stripe_payout_gl.money import as_decimal, format_iso_date, format_money_display


def render_summary(
    *,
    settings: Settings,
    input_dir: Path,
    output_paths: dict[str, Path],
    payouts: list[dict],
    journals: list[dict],
    rollforward: list[dict],
    issues: list[str],
) -> str:
    amount_label = (
        "cents (integer minor units)"
        if settings.amount_unit == "cents"
        else "decimal (major units)"
    )
    lines = [
        "stripe-payout-to-gl-duckdb",
        f"{settings.brand_name} local DuckDB payout tie-out",
        "",
        f"Input:             {_display_path(input_dir)}",
        f"Amount unit:       {amount_label}",
        f"Currency:          {settings.settlement_currency.upper()}",
        f"Payouts:           {len(payouts)}",
        f"Journal entries:   {len(journals)}",
        "",
        "Payout reconciliation",
        _table(
            ["payout_id", "arrival", "method", "bank_deposit", "components", "variance", "status"],
            [
                [
                    row["payout_id"],
                    format_iso_date(row["arrival_date"]),
                    row["method"] or "",
                    format_money_display(row["bank_deposit"]),
                    format_money_display(row["component_sum"]),
                    format_money_display(row["variance"]),
                    row["tie_status"],
                ]
                for row in payouts
            ],
            ["left", "left", "left", "right", "right", "right", "left"],
        ),
        "",
        "Journal entry balance",
        _table(
            ["journal_no", "date", "source", "debits", "credits", "variance", "status"],
            [
                [
                    row["journal_no"],
                    format_iso_date(row["journal_date"]),
                    row["source_ref"],
                    format_money_display(row["total_debit"]),
                    format_money_display(row["total_credit"]),
                    format_money_display(row["variance"]),
                    row["balance_status"],
                ]
                for row in journals
            ],
            ["left", "left", "left", "right", "right", "right", "left"],
        ),
        "",
        "Stripe Clearing rollforward",
        _table(
            ["month_end", "ending_clearing", "pending_activity", "variance", "status"],
            [
                [
                    format_iso_date(row["month_end"]),
                    format_money_display(row["ending_clearing"]),
                    format_money_display(row["pending_net"]),
                    format_money_display(row["variance"]),
                    row["tie_status"],
                ]
                for row in rollforward
            ],
            ["left", "right", "right", "right", "left"],
        ),
        "",
    ]

    if issues:
        noun = "issue" if len(issues) == 1 else "issues"
        lines.append(f"Result: OUT OF BALANCE ({len(issues)} {noun}).")
        for issue in issues:
            lines.append(f"  - {issue}")
    else:
        payout_label = "payout" if len(payouts) == 1 else "payouts"
        journal_label = "journal entry" if len(journals) == 1 else "journal entries"
        lines.append(
            f"Result: {len(payouts)} {payout_label} tied, "
            f"{len(journals)} {journal_label} balanced, "
            "clearing rollforward tied."
        )
        # Show the penny check explicitly so a quick read does not depend on the table.
        if payouts and all(as_decimal(row["variance"]) == 0 for row in payouts):
            lines.append("Payout variance: $0.00 on every payout.")
        if journals and all(as_decimal(row["variance"]) == 0 for row in journals):
            lines.append("Journal check: total debits equal total credits on every journal.")

    lines.append("")
    for label, path in output_paths.items():
        lines.append(f"Wrote {label}: {_display_path(path)}")
    lines.append("")
    return "\n".join(lines)


def _display_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return str(resolved.relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(resolved)


def _table(headers: list[str], rows: list[list[str]], aligns: list[str]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def format_row(row: list[str]) -> str:
        cells = []
        for index, cell in enumerate(row):
            if aligns[index] == "right":
                cells.append(cell.rjust(widths[index]))
            else:
                cells.append(cell.ljust(widths[index]))
        return "  ".join(cells)

    separator = "  ".join("-" * width for width in widths)
    rendered = [format_row(headers), separator]
    rendered.extend(format_row(row) for row in rows)
    if not rows:
        rendered.append("(none)")
    return "\n".join(rendered)
