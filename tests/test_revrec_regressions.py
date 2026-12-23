"""Regressions: foreign-currency exclusion, fallback filename, bare proration type."""

from __future__ import annotations

import shutil
from decimal import Decimal
from pathlib import Path

from stripe_payout_gl.cli import main
from tests.helpers import ROOT, dec, write_csv
from stripe_payout_gl.revrec import INVOICE_LINE_COLUMNS
from tests.test_revrec import SAMPLE, line, rollforward, run_revrec_dir


def sample_rows() -> list[dict[str, str]]:
    import csv

    with (SAMPLE / "invoice_lines.csv").open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def rollforward_signature(result):
    return [tuple(str(v) for v in r.values()) for r in rollforward(result)]


def journal_signature(result):
    return result.connection.execute(
        "SELECT journal_no, bucket, debit, credit FROM revrec_journal_lines "
        "ORDER BY journal_no, bucket, debit, credit, memo"
    ).fetchall()


def test_foreign_currency_rows_are_excluded_from_usd_totals(tmp_path):
    base = run_revrec_dir(tmp_path, sample_rows(), name="usd-only")
    mixed_rows = sample_rows() + [
        line(invoice_line_id="eur1", invoice_date="2026-01-12", period_start="2026-01-12",
             period_end="2027-01-11", amount="240000", currency="eur", plan_interval="year"),
        line(invoice_line_id="gbp1", invoice_date="2026-02-03", period_start="2026-02-03",
             period_end="2026-03-02", amount="8000", currency="gbp"),
        line(invoice_line_id="eur2", line_type="credit_note", invoice_date="2026-03-01",
             period_start="2026-01-12", period_end="2027-01-11", amount="-5000", currency="EUR"),
    ]
    mixed = run_revrec_dir(tmp_path, mixed_rows, name="mixed")
    try:
        assert base.exit_code == 0
        assert mixed.exit_code == 1
        currency_issues = [i for i in mixed.issues if "settlement currency" in i]
        assert len(currency_issues) == 3
        assert all("excluded" in i for i in currency_issues)
        for line_id in ("eur1", "gbp1", "eur2"):
            assert any(line_id in i for i in currency_issues)

        assert rollforward_signature(mixed) == rollforward_signature(base)
        assert journal_signature(mixed) == journal_signature(base)

        included = {
            r[0] for r in mixed.connection.execute("SELECT line_id FROM revrec_valid_lines").fetchall()
        }
        assert included.isdisjoint({"eur1", "gbp1", "eur2"})
        excluded = {
            r[0] for r in mixed.connection.execute(
                "SELECT line_id FROM revrec_excluded_currency_lines"
            ).fetchall()
        }
        assert excluded == {"eur1", "gbp1", "eur2"}
        waterfall_ids = {
            r[0] for r in mixed.connection.execute(
                "SELECT line_id FROM deferred_revenue_waterfall_by_line"
            ).fetchall()
        }
        assert waterfall_ids.isdisjoint({"eur1", "gbp1", "eur2"})
    finally:
        base.connection.close()
        mixed.connection.close()


def test_only_foreign_currency_rows_exit_1_with_no_usd_totals(tmp_path, capsys):
    folder = tmp_path / "eur"
    write_csv(
        folder / "invoice_lines.csv",
        INVOICE_LINE_COLUMNS,
        [line(invoice_line_id="eur1", invoice_date="2026-01-12", period_start="2026-01-12",
              period_end="2026-02-11", amount="10000", currency="eur")],
    )
    code = main(["revrec", "--input-dir", str(folder), "--output-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert code == 1
    assert "eur1" in out and "excluded" in out


def test_cli_mixed_currency_exit_code_and_message(tmp_path, capsys):
    folder = tmp_path / "mixed"
    rows = sample_rows() + [
        line(invoice_line_id="gbp9", invoice_date="2026-02-03", period_start="2026-02-03",
             period_end="2026-03-02", amount="8000", currency="gbp"),
    ]
    write_csv(folder / "invoice_lines.csv", INVOICE_LINE_COLUMNS, rows)
    code = main(["revrec", "--input-dir", str(folder), "--output-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert code == 1
    assert "gbp9" in out and "excluded" in out
    assert "net billings $2,126.17" not in out


def test_invoice_line_items_fallback_filename(tmp_path):
    folder = tmp_path / "fallback"
    folder.mkdir()
    shutil.copy(SAMPLE / "invoice_lines.csv", folder / "invoice_line_items.csv")
    fallback = run_revrec_dir(tmp_path, input_dir=folder, name="fallback")
    base = run_revrec_dir(tmp_path, input_dir=SAMPLE, name="base")
    try:
        assert fallback.exit_code == 0
        assert rollforward_signature(fallback) == rollforward_signature(base)
    finally:
        fallback.connection.close()
        base.connection.close()


def test_invoice_lines_wins_over_fallback(tmp_path):
    folder = tmp_path / "both"
    folder.mkdir()
    shutil.copy(SAMPLE / "invoice_lines.csv", folder / "invoice_lines.csv")
    write_csv(
        folder / "invoice_line_items.csv",
        INVOICE_LINE_COLUMNS,
        [line(invoice_line_id="other", invoice_date="2026-01-01", period_start="2026-01-01",
              period_end="2026-01-31", amount="100")],
    )
    result = run_revrec_dir(tmp_path, input_dir=folder, name="both")
    try:
        count = result.connection.execute("SELECT COUNT(*) FROM stg_revrec_lines").fetchone()[0]
        assert count == 13
    finally:
        result.connection.close()


def test_bare_proration_maps_by_sign(tmp_path):
    explicit = [
        line(invoice_line_id="p0", invoice_date="2026-01-10", period_start="2026-01-10",
             period_end="2026-02-09", amount="10000"),
        line(invoice_line_id="p1", line_type="proration_credit", invoice_date="2026-01-25",
             period_start="2026-01-25", period_end="2026-02-09", amount="-5333"),
        line(invoice_line_id="p2", line_type="proration_charge", invoice_date="2026-01-25",
             period_start="2026-01-25", period_end="2026-02-09", amount="16000"),
    ]
    bare = [dict(r) for r in explicit]
    bare[1]["line_type"] = "proration"
    bare[2]["line_type"] = "Proration"
    a = run_revrec_dir(tmp_path, explicit, name="explicit")
    b = run_revrec_dir(tmp_path, bare, name="bare")
    try:
        assert a.exit_code == 0
        assert b.exit_code == 0, b.issues
        types = dict(b.connection.execute("SELECT line_id, line_type FROM stg_revrec_lines").fetchall())
        assert types["p1"] == "proration_credit"
        assert types["p2"] == "proration_charge"
        assert rollforward_signature(a) == rollforward_signature(b)
        assert journal_signature(a) == journal_signature(b)
        credit = b.connection.execute(
            "SELECT credit_to_deferred FROM revrec_credit_split WHERE line_id = 'p1'"
        ).fetchone()[0]
        assert dec(credit) == Decimal("53.33")
    finally:
        a.connection.close()
        b.connection.close()


def test_bare_proration_with_zero_amount_is_reported(tmp_path):
    result = run_revrec_dir(
        tmp_path,
        [line(invoice_line_id="z", line_type="proration", invoice_date="2026-01-01",
              period_start="2026-01-01", period_end="2026-01-31", amount="0")],
    )
    try:
        assert result.exit_code == 1
        assert any("zero amount" in i for i in result.issues)
    finally:
        result.connection.close()
