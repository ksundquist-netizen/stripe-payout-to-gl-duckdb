"""Round 2 ergonomics: one_time lines, id and date fallbacks, amount-unit detection."""

from __future__ import annotations

import csv
import shutil
from decimal import Decimal
from pathlib import Path

from stripe_payout_gl.cli import main
from stripe_payout_gl.revrec import INVOICE_LINE_COLUMNS
from tests.helpers import ROOT, dec, write_csv
from tests.test_revrec import SAMPLE, assert_clean_with_month_end, line, run_revrec_dir
from tests.test_revrec_regressions import journal_signature, rollforward_signature, sample_rows


def write_rows(folder: Path, columns: list[str], rows: list[dict[str, str]], name: str = "invoice_lines.csv") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


# 1. one_time


def test_one_time_single_day_recognized_in_full(tmp_path):
    result = run_revrec_dir(
        tmp_path,
        [line(invoice_line_id="ot1", line_type="one_time", invoice_date="2026-01-15",
              period_start="2026-01-15", period_end="2026-01-15", amount="50000")],
    )
    try:
        assert_clean_with_month_end(result)
        rows = rollforward_signature(result)
        assert len(rows) == 1
        accounts = result.connection.execute(
            "SELECT bucket, debit, credit FROM revrec_journal_lines ORDER BY line_order"
        ).fetchall()
        booked = {(b, dec(d_), dec(c)) for b, d_, c in accounts}
        assert ("accounts_receivable", Decimal("500.00"), Decimal("0.00")) in booked
        assert ("subscription_revenue", Decimal("0.00"), Decimal("500.00")) in booked
        kind = result.connection.execute("SELECT line_kind FROM stg_revrec_lines").fetchone()[0]
        assert kind == "billing"
    finally:
        result.connection.close()


def test_one_time_over_service_period_matches_subscription(tmp_path):
    base = dict(invoice_line_id="x", invoice_date="2026-01-20", period_start="2026-01-20",
                period_end="2026-04-19", amount="30000")
    sub = run_revrec_dir(tmp_path, [line(**base)], name="sub")
    one = run_revrec_dir(tmp_path, [line(**{**base, "line_type": "one_time"})], name="one")
    try:
        assert one.exit_code == 0
        assert rollforward_signature(sub) == rollforward_signature(one)
        assert journal_signature(sub) == journal_signature(one)
        assert len(rollforward_signature(one)) == 4
    finally:
        sub.connection.close()
        one.connection.close()


def test_one_time_within_single_month(tmp_path):
    result = run_revrec_dir(
        tmp_path,
        [line(invoice_line_id="ot2", line_type="one_time", invoice_date="2026-03-05",
              period_start="2026-03-05", period_end="2026-03-25", amount="21000")],
    )
    try:
        assert_clean_with_month_end(result)
        row = result.connection.execute(
            "SELECT billings, recognized_rev, ending_deferred_rev FROM deferred_revenue_rollforward"
        ).fetchone()
        assert tuple(dec(v) for v in row) == (Decimal("210.00"), Decimal("210.00"), Decimal("0.00"))
    finally:
        result.connection.close()


def test_negative_one_time_is_a_credit(tmp_path):
    result = run_revrec_dir(
        tmp_path,
        [
            line(invoice_line_id="ot3", line_type="one_time", invoice_date="2026-01-01",
                 period_start="2026-01-01", period_end="2026-01-31", amount="31000"),
            line(invoice_line_id="ot4", line_type="one_time", invoice_date="2026-02-05",
                 period_start="2026-01-01", period_end="2026-01-31", amount="-31000"),
        ],
    )
    try:
        assert_clean_with_month_end(result)
        split = result.connection.execute(
            "SELECT credit_to_revenue, credit_to_deferred FROM revrec_credit_split WHERE line_id = 'ot4'"
        ).fetchone()
        assert tuple(dec(v) for v in split) == (Decimal("310.00"), Decimal("0.00"))
    finally:
        result.connection.close()


def test_sample_plus_one_time_still_ties(tmp_path):
    rows = sample_rows() + [
        line(invoice_line_id="ot5", line_type="one_time", invoice_date="2026-02-14",
             period_start="2026-02-14", period_end="2026-02-14", amount="150000"),
    ]
    result = run_revrec_dir(tmp_path, rows)
    try:
        assert_clean_with_month_end(result)
        feb = result.connection.execute(
            "SELECT billings FROM deferred_revenue_rollforward WHERE month = '2026-02'"
        ).fetchone()[0]
        assert dec(feb) == Decimal("1939.00")
    finally:
        result.connection.close()


# 2. id and date fallbacks


def test_missing_id_column_gets_synthetic_ids(tmp_path):
    folder = tmp_path / "noid"
    columns = [c for c in INVOICE_LINE_COLUMNS if c != "invoice_line_id"]
    write_rows(folder, columns, sample_rows())
    result = run_revrec_dir(tmp_path, input_dir=folder, name="noid")
    base = run_revrec_dir(tmp_path, input_dir=SAMPLE, name="base")
    try:
        assert result.exit_code == 0, result.issues
        ids = [r[0] for r in result.connection.execute(
            "SELECT line_id FROM stg_revrec_lines ORDER BY line_id"
        ).fetchall()]
        assert sorted(ids, key=lambda x: int(x.split("_")[1])) == [f"row_{i}" for i in range(1, 14)]
        assert rollforward_signature(result) == rollforward_signature(base)
        assert any("invoice_line_id" in n for n in result.notes)
        assert "Synthetic ids" in result.summary_text
    finally:
        result.connection.close()
        base.connection.close()


def test_blank_ids_are_filled_without_clashing(tmp_path):
    rows = sample_rows()
    rows[0]["invoice_line_id"] = ""
    rows[3]["invoice_line_id"] = "row_1"
    result = run_revrec_dir(tmp_path, rows)
    try:
        assert result.exit_code == 0, result.issues
        ids = {r[0] for r in result.connection.execute("SELECT line_id FROM stg_revrec_lines").fetchall()}
        assert "row_1" in ids and "row_1_1" in ids
    finally:
        result.connection.close()


def test_missing_invoice_date_column_falls_back_to_period_start(tmp_path):
    folder = tmp_path / "nodate"
    columns = [c for c in INVOICE_LINE_COLUMNS if c != "invoice_date"]
    write_rows(folder, columns, sample_rows())
    result = run_revrec_dir(tmp_path, input_dir=folder, name="nodate")
    base = run_revrec_dir(tmp_path, input_dir=SAMPLE, name="base")
    try:
        assert result.exit_code == 0, result.issues
        dates = result.connection.execute(
            "SELECT COUNT(*) FROM stg_revrec_lines WHERE invoice_date <> period_start"
        ).fetchone()[0]
        assert dates == 0
        assert_clean_with_month_end(result)
        assert any("period_start was used as the invoice date" in n for n in result.notes)
        assert "period_start was used as the invoice date" in result.summary_text
    finally:
        result.connection.close()
        base.connection.close()


def test_blank_invoice_date_falls_back_to_period_start(tmp_path):
    rows = [line(invoice_line_id="b1", invoice_date="", period_start="2026-05-01",
                 period_end="2026-05-31", amount="3100")]
    result = run_revrec_dir(tmp_path, rows)
    try:
        assert result.exit_code == 0, result.issues
        assert result.connection.execute("SELECT invoice_date FROM stg_revrec_lines").fetchone()[0].isoformat() == "2026-05-01"
    finally:
        result.connection.close()


def test_missing_both_columns_cli(tmp_path, capsys):
    folder = tmp_path / "neither"
    columns = [c for c in INVOICE_LINE_COLUMNS if c not in ("invoice_line_id", "invoice_date")]
    write_rows(folder, columns, sample_rows(), name="invoice_line_items.csv")
    code = main(["revrec", "--input-dir", str(folder), "--output-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert code == 0
    assert "Synthetic ids" in out
    assert "period_start was used as the invoice date" in out


# 3. amount-unit detection


def decimal_rows() -> list[dict[str, str]]:
    rows = sample_rows()
    for row in rows:
        row["amount"] = f"{Decimal(row['amount']) / 100:.2f}"
    return rows


def test_revrec_decimal_export_detected_without_flag(tmp_path):
    detected = run_revrec_dir(tmp_path, decimal_rows(), name="dec")
    base = run_revrec_dir(tmp_path, input_dir=SAMPLE, name="base")
    forced = run_revrec_dir(tmp_path, decimal_rows(), amount_unit="decimal", name="forced")
    try:
        assert detected.exit_code == 0, detected.issues
        assert detected.settings.amount_unit == "decimal"
        assert rollforward_signature(detected) == rollforward_signature(base)
        assert rollforward_signature(detected) == rollforward_signature(forced)
        assert journal_signature(detected) == journal_signature(base)
        assert any("decimal detected" in n for n in detected.notes)
    finally:
        for r in (detected, base, forced):
            r.connection.close()


def test_revrec_integer_export_stays_cents(tmp_path):
    result = run_revrec_dir(tmp_path, input_dir=SAMPLE)
    auto = run_revrec_dir(tmp_path, input_dir=SAMPLE, amount_unit="auto", name="auto")
    try:
        assert result.settings.amount_unit == "cents"
        assert auto.settings.amount_unit == "cents"
        assert result.notes == []
    finally:
        result.connection.close()
        auto.connection.close()


def test_revrec_explicit_cents_is_not_overridden(tmp_path, capsys):
    folder = tmp_path / "dec"
    write_csv(folder / "invoice_lines.csv", INVOICE_LINE_COLUMNS, decimal_rows())
    from stripe_payout_gl.revrec import run_revrec

    forced = run_revrec(
        input_dir=folder,
        output_dir=tmp_path / "o1",
        settings_path=ROOT / "config" / "settings.toml",
        coa_path=ROOT / "config" / "revrec_coa_mapping.csv",
        sql_dir=ROOT / "sql" / "revrec",
        amount_unit="cents",
    )
    try:
        assert forced.settings.amount_unit == "cents"
        assert not any("decimal detected" in n for n in forced.notes)
    finally:
        forced.connection.close()
    code = main(["revrec", "--input-dir", str(folder), "--output-dir", str(tmp_path / "o2"), "--amount-unit", "auto"])
    assert code == 0
    code = main(["revrec", "--input-dir", str(folder), "--output-dir", str(tmp_path / "o3")])
    assert code == 0


def _decimal_payout_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "po-decimal"
    folder.mkdir()
    for name, cols in (
        ("balance_transactions.csv", ("amount", "fee", "net", "customer_facing_amount")),
        ("payouts.csv", ("amount",)),
    ):
        with (ROOT / "sample_data" / name).open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            fields = list(reader.fieldnames or [])
            rows = list(reader)
        for row in rows:
            for col in cols:
                if row.get(col):
                    row[col] = f"{Decimal(row[col]) / 100:.2f}"
        with (folder / name).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    return folder


def test_payout_decimal_export_detected_without_flag(tmp_path, capsys):
    folder = _decimal_payout_dir(tmp_path)
    code = main(["--input-dir", str(folder), "--output-dir", str(tmp_path / "o1")])
    out = capsys.readouterr().out
    assert code == 0
    assert "Amount unit:       decimal" in out
    assert "Payout variance: $0.00 on every payout." in out
    detected = (tmp_path / "o1" / "payout_reconciliation.csv").read_text(encoding="utf-8")

    code = main(["--input-dir", str(ROOT / "sample_data"), "--output-dir", str(tmp_path / "o2")])
    assert code == 0
    assert detected == (tmp_path / "o2" / "payout_reconciliation.csv").read_text(encoding="utf-8")

    from stripe_payout_gl.pipeline import run_pipeline

    forced = run_pipeline(
        input_dir=folder,
        output_dir=tmp_path / "o3",
        settings_path=ROOT / "config" / "settings.toml",
        coa_path=ROOT / "config" / "coa_mapping.csv",
        sql_dir=ROOT / "sql",
        amount_unit="cents",
    )
    try:
        assert forced.settings.amount_unit == "cents"
    finally:
        forced.connection.close()


def test_payout_integer_export_stays_cents(tmp_path, capsys):
    code = main(["--output-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "Amount unit:       cents" in out
