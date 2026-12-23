"""ASC 606 deferred revenue waterfall: roll-forward, schedule, credits, journals."""

from __future__ import annotations

import csv
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from stripe_payout_gl.cli import main
from stripe_payout_gl.errors import InputError
from stripe_payout_gl.revrec import INVOICE_LINE_COLUMNS, RevrecResult, run_revrec
from tests.helpers import ROOT, dec, write_csv

SAMPLE = ROOT / "sample_data" / "revrec"
ZERO = Decimal("0.00")

# Independent expected roll-forward for the committed sample, computed in
# Python with Decimal rounding, in cents.
EXPECTED_SAMPLE = {
    "2025-12": (0, 124900, 7486, 0, 117414),
    "2026-01": (117414, 73400, 34782, 5333, 150699),
    "2026-02": (150699, 43900, 49617, 6000, 138982),
    "2026-03": (138982, 0, 21960, 18250, 98772),
    "2026-04": (98772, 0, 11363, 0, 87409),
    "2026-05": (87409, 0, 11742, 0, 75667),
    "2026-06": (75667, 0, 11363, 0, 64304),
    "2026-07": (64304, 0, 11742, 0, 52562),
    "2026-08": (52562, 0, 11741, 0, 40821),
    "2026-09": (40821, 0, 11363, 0, 29458),
    "2026-10": (29458, 0, 11742, 0, 17716),
    "2026-11": (17716, 0, 11363, 0, 6353),
    "2026-12": (6353, 0, 6153, 0, 200),
    "2027-01": (200, 0, 200, 0, 0),
}


def line(**overrides: object) -> dict[str, str]:
    row = {column: "" for column in INVOICE_LINE_COLUMNS}
    row.update({"currency": "usd", "line_type": "subscription", "plan_interval": "month"})
    for key, value in overrides.items():
        row[key] = "" if value is None else str(value)
    return row


def run_revrec_dir(
    tmp_path: Path,
    rows: list[dict[str, str]] | None = None,
    *,
    input_dir: Path | None = None,
    amount_unit: str | None = None,
    name: str = "revrec",
) -> RevrecResult:
    if input_dir is None:
        input_dir = tmp_path / name
        write_csv(input_dir / "invoice_lines.csv", INVOICE_LINE_COLUMNS, rows or [])
    return run_revrec(
        input_dir=input_dir,
        output_dir=tmp_path / f"{name}-out",
        settings_path=ROOT / "config" / "settings.toml",
        coa_path=ROOT / "config" / "revrec_coa_mapping.csv",
        sql_dir=ROOT / "sql" / "revrec",
        amount_unit=amount_unit,
    )


@pytest.fixture(scope="module")
def revrec_sample(tmp_path_factory: pytest.TempPathFactory):
    result = run_revrec(
        input_dir=SAMPLE,
        output_dir=tmp_path_factory.mktemp("revrec-sample"),
        settings_path=ROOT / "config" / "settings.toml",
        coa_path=ROOT / "config" / "revrec_coa_mapping.csv",
        sql_dir=ROOT / "sql" / "revrec",
    )
    yield result
    result.connection.close()


def rollforward(result: RevrecResult) -> list[dict]:
    cols = [
        "month", "beginning_deferred_rev", "billings", "recognized_rev",
        "credits_adjustments", "ending_deferred_rev", "variance", "tie_status",
        "net_billings_to_date", "recognized_to_date", "credit_to_revenue", "credit_to_deferred",
    ]
    rows = result.connection.execute(
        f"SELECT {', '.join(cols)} FROM deferred_revenue_rollforward ORDER BY month_start"
    ).fetchall()
    return [dict(zip(cols, row, strict=True)) for row in rows]


def cents(value: object) -> int:
    return int(dec(value) * 100)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def month_end_of(result: RevrecResult, month: str) -> date:
    return result.connection.execute(
        "SELECT month_end FROM deferred_revenue_rollforward WHERE month = ?", [month]
    ).fetchone()[0]


# The journal revenue check above needs month_end, so fetch rows with it.
def test_sample_runs_clean(revrec_sample):
    assert revrec_sample.issues == []
    assert revrec_sample.exit_code == 0


def test_sample_rollforward_ties_every_month(revrec_sample):
    rows = rollforward(revrec_sample)
    assert len(rows) == 14
    previous_end = ZERO
    for row in rows:
        assert dec(row["beginning_deferred_rev"]) == previous_end
        assert (
            dec(row["beginning_deferred_rev"])
            + dec(row["billings"])
            - dec(row["recognized_rev"])
            - dec(row["credits_adjustments"])
            == dec(row["ending_deferred_rev"])
        )
        assert dec(row["variance"]) == ZERO
        assert row["tie_status"] == "TIED"
        previous_end = dec(row["ending_deferred_rev"])
    assert previous_end == ZERO


def test_sample_rollforward_matches_independent_decimal_model(revrec_sample):
    got = {
        row["month"]: tuple(
            cents(row[c])
            for c in (
                "beginning_deferred_rev",
                "billings",
                "recognized_rev",
                "credits_adjustments",
                "ending_deferred_rev",
            )
        )
        for row in rollforward(revrec_sample)
    }
    assert got == EXPECTED_SAMPLE
    assert got == _independent_model(SAMPLE / "invoice_lines.csv")


def _independent_model(path: Path) -> dict[str, tuple[int, ...]]:
    """Recompute the roll-forward from the CSV with Python Decimal only."""

    def rounded(numerator: int, denominator: int) -> int:
        return int((Decimal(numerator) / Decimal(denominator)).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    recognized: dict[str, int] = {}
    billings: dict[str, int] = {}
    credits: dict[str, int] = {}
    for row in read_csv(path):
        amount = int(row["amount"])
        start = date.fromisoformat(row["period_start"])
        end = date.fromisoformat(row["period_end"])
        invoice = date.fromisoformat(row["invoice_date"])
        days = (end - start).days + 1
        month = invoice.strftime("%Y-%m")
        if amount > 0:
            billings[month] = billings.get(month, 0) + amount
        else:
            credits[month] = credits.get(month, 0) - amount
        for k in range(1, days + 1):
            day = start + timedelta(days=k - 1)
            daily = rounded(amount * k, days) - rounded(amount * (k - 1), days)
            if amount > 0:
                rec_day = max(day, invoice)
            else:
                rec_day = day if day >= invoice else invoice
            key = rec_day.strftime("%Y-%m")
            recognized[key] = recognized.get(key, 0) + daily
    keys = sorted(set(recognized) | set(billings) | set(credits))
    year, mon = (int(x) for x in keys[0].split("-"))
    last_year, last_mon = (int(x) for x in keys[-1].split("-"))
    months = []
    while (year, mon) <= (last_year, last_mon):
        months.append(f"{year}-{mon:02d}")
        mon += 1
        if mon == 13:
            year, mon = year + 1, 1
    out = {}
    beginning = 0
    for m in months:
        b, r, c = billings.get(m, 0), recognized.get(m, 0), credits.get(m, 0)
        ending = beginning + b - r - c
        out[m] = (beginning, b, r, c, ending)
        beginning = ending
    return out


def test_sample_totals_recognized_plus_ending_equals_net_billings(revrec_sample):
    last = rollforward(revrec_sample)[-1]
    assert dec(last["recognized_to_date"]) + dec(last["ending_deferred_rev"]) == dec(
        last["net_billings_to_date"]
    )
    assert dec(last["net_billings_to_date"]) == Decimal("2126.17")


def test_sample_every_journal_balances(revrec_sample):
    rows = revrec_sample.connection.execute(
        "SELECT journal_no, total_debit, total_credit, variance, balance_status FROM revrec_journal_balance"
    ).fetchall()
    assert len(rows) == 14
    for _no, debit, credit, variance, status in rows:
        assert dec(debit) == dec(credit)
        assert dec(variance) == ZERO
        assert status == "BALANCED"


def test_sample_journal_csvs_balance_per_journal(revrec_sample):
    for key, debit_col, credit_col, id_col in (
        ("qbo_revrec_journal_entries", "Debits", "Credits", "JournalNo"),
        ("netsuite_revrec_journal_entries", "Debit", "Credit", "External ID"),
    ):
        totals: dict[str, list[Decimal]] = {}
        for row in read_csv(revrec_sample.output_paths[key]):
            bucket = totals.setdefault(row[id_col], [ZERO, ZERO])
            bucket[0] += dec(row[debit_col] or "0")
            bucket[1] += dec(row[credit_col] or "0")
            assert not (row[debit_col] and row[credit_col])
        assert len(totals) == 14
        for journal, (debit, credit) in totals.items():
            assert debit == credit, journal


def test_sample_deferred_gl_balance_equals_rollforward(revrec_sample):
    for month_end, ending, gl in revrec_sample.connection.execute(
        "SELECT month_end, ending_deferred_rev, deferred_gl_balance FROM revrec_deferred_gl_check"
    ).fetchall():
        assert dec(ending) == dec(gl), month_end


def test_sample_revenue_account_equals_recognized(revrec_sample):
    for row in rollforward(revrec_sample):
        month_end = month_end_of(revrec_sample, row["month"])
        revenue = revrec_sample.connection.execute(
            "SELECT COALESCE(SUM(credit - debit), 0) FROM revrec_journal_lines "
            "WHERE bucket = 'subscription_revenue' AND journal_date = ?",
            [month_end],
        ).fetchone()[0]
        assert dec(revenue) == dec(row["recognized_rev"]), row["month"]


def test_every_line_schedule_sums_to_its_amount(revrec_sample):
    rows = revrec_sample.connection.execute(
        "SELECT line_id, amount, recognized_total, unrecognized_remainder "
        "FROM deferred_revenue_waterfall_by_line"
    ).fetchall()
    assert len(rows) == 13
    for _id, amount, recognized, remainder in rows:
        assert dec(amount) == dec(recognized)
        assert dec(remainder) == ZERO


def test_annual_plan_crossing_year_boundary_uses_exact_days(revrec_sample):
    days = revrec_sample.connection.execute(
        "SELECT service_days FROM deferred_revenue_waterfall_by_line WHERE line_id = 'il_1001'"
    ).fetchone()[0]
    assert days == 365
    by_month = dict(
        revrec_sample.connection.execute(
            "SELECT month, recognized_amount FROM deferred_revenue_waterfall WHERE line_id = 'il_1001'"
        ).fetchall()
    )
    # Dec 15 to Dec 31 is 17 days: 1200 * 17 / 365 = 55.8904, rounds to 55.89.
    assert dec(by_month["2025-12"]) == Decimal("55.89")
    # Through Jan 31 is 48 days: 1200 * 48 / 365 = 157.8082, rounds to 157.81.
    assert dec(by_month["2026-01"]) == Decimal("101.92")
    assert sum(dec(v) for v in by_month.values()) == Decimal("1200.00")
    assert "2026-12" in by_month


def test_monthly_plan_crossing_month_and_year(revrec_sample):
    by_month = {
        m: dec(v)
        for m, v in revrec_sample.connection.execute(
            "SELECT month, recognized_amount FROM deferred_revenue_waterfall WHERE line_id = 'il_1002'"
        ).fetchall()
    }
    # Dec 20 to Jan 19 is 31 days. December has 12 service days: 49 * 12 / 31 = 18.9677.
    assert by_month == {"2025-12": Decimal("18.97"), "2026-01": Decimal("30.03")}


def test_daily_amounts_differ_by_at_most_one_cent(revrec_sample):
    rows = revrec_sample.connection.execute(
        "SELECT line_id, MIN(recognized_amount), MAX(recognized_amount) "
        "FROM revrec_daily_schedule GROUP BY line_id"
    ).fetchall()
    for _id, low, high in rows:
        assert abs(dec(high) - dec(low)) <= Decimal("0.01")


def test_mid_cycle_upgrade_proration(revrec_sample):
    split = revrec_sample.connection.execute(
        "SELECT credit_amount, credit_to_revenue, credit_to_deferred FROM revrec_credit_split "
        "WHERE line_id = 'il_1005'"
    ).fetchone()
    # The proration credit starts on the upgrade date, so all of it reduces deferred revenue.
    assert tuple(dec(v) for v in split) == (Decimal("53.33"), ZERO, Decimal("53.33"))
    after = dict(
        revrec_sample.connection.execute(
            "SELECT line_id, SUM(recognized_amount) FROM revrec_daily_schedule "
            "WHERE line_id IN ('il_1003', 'il_1005', 'il_1006') "
            "AND service_day >= DATE '2026-01-25' GROUP BY line_id"
        ).fetchall()
    )
    # From the upgrade date on, the old tier keeps recognizing and the credit
    # recognizes negative revenue over the same days.
    assert dec(after["il_1003"]) == Decimal("51.61")
    assert dec(after["il_1005"]) == Decimal("-53.33")
    new_tier = revrec_sample.connection.execute(
        "SELECT SUM(recognized_amount) FROM revrec_daily_schedule WHERE line_id = 'il_1006'"
    ).fetchone()[0]
    assert dec(new_tier) == Decimal("160.00")


def test_full_refund_after_service_ended_reverses_revenue_only(revrec_sample):
    split = revrec_sample.connection.execute(
        "SELECT credit_amount, credit_to_revenue, credit_to_deferred FROM revrec_credit_split "
        "WHERE line_id = 'cn_2001'"
    ).fetchone()
    assert tuple(dec(v) for v in split) == (Decimal("60.00"), Decimal("60.00"), ZERO)
    feb = revrec_sample.connection.execute(
        "SELECT SUM(recognized_amount) FROM deferred_revenue_waterfall "
        "WHERE line_id = 'cn_2001' AND month = '2026-02'"
    ).fetchone()[0]
    assert dec(feb) == Decimal("-60.00")


def test_partial_refund_mid_term_splits_revenue_and_deferred(revrec_sample):
    split = revrec_sample.connection.execute(
        "SELECT credit_amount, credit_to_revenue, credit_to_deferred FROM revrec_credit_split "
        "WHERE line_id = 'cn_2002'"
    ).fetchone()
    amount, to_revenue, to_deferred = (dec(v) for v in split)
    # Jan 5 to Mar 9 is 64 of 365 days: 182.50 * 64 / 365 = 32.00.
    assert (amount, to_revenue, to_deferred) == (Decimal("182.50"), Decimal("32.00"), Decimal("150.50"))


def test_leap_year_annual_plan_has_366_days(tmp_path):
    result = run_revrec_dir(
        tmp_path,
        [
            line(
                invoice_line_id="leap",
                invoice_date="2027-12-15",
                period_start="2027-12-15",
                period_end="2028-12-14",
                amount="120000",
                plan_interval="year",
            )
        ],
    )
    try:
        assert_clean_with_month_end(result)
        days = result.connection.execute("SELECT service_days FROM deferred_revenue_waterfall_by_line").fetchone()[0]
        assert days == 366
        feb = result.connection.execute(
            "SELECT recognized_amount FROM deferred_revenue_waterfall WHERE month = '2028-02'"
        ).fetchone()[0]
        # 1200 * 29 / 366 = 95.08.
        assert dec(feb) == Decimal("95.08")
    finally:
        result.connection.close()


def assert_clean_with_month_end(result: RevrecResult) -> None:
    assert result.issues == []
    assert result.exit_code == 0
    previous_end = ZERO
    rows = result.connection.execute(
        "SELECT month, month_end, beginning_deferred_rev, billings, recognized_rev, credits_adjustments, "
        "ending_deferred_rev, variance, tie_status, net_billings_to_date, recognized_to_date "
        "FROM deferred_revenue_rollforward ORDER BY month_start"
    ).fetchall()
    assert rows
    for month, month_end, beginning, billings, recognized, credits, ending, variance, status, _nb, _rt in rows:
        assert dec(beginning) == previous_end
        assert dec(beginning) + dec(billings) - dec(recognized) - dec(credits) == dec(ending), month
        assert dec(variance) == ZERO
        assert status == "TIED"
        revenue = result.connection.execute(
            "SELECT COALESCE(SUM(credit - debit), 0) FROM revrec_journal_lines "
            "WHERE bucket = 'subscription_revenue' AND journal_date = ?",
            [month_end],
        ).fetchone()[0]
        assert dec(revenue) == dec(recognized), month
        previous_end = dec(ending)
    _m, _me, _b, _bi, _r, _c, ending, _v, _s, net, recognized_total = rows[-1]
    assert dec(recognized_total) + dec(ending) == dec(net)
    for _no, debit, credit, status in result.connection.execute(
        "SELECT journal_no, total_debit, total_credit, balance_status FROM revrec_journal_balance"
    ).fetchall():
        assert dec(debit) == dec(credit)
        assert status == "BALANCED"
    for _me, ending, gl in result.connection.execute(
        "SELECT month_end, ending_deferred_rev, deferred_gl_balance FROM revrec_deferred_gl_check"
    ).fetchall():
        assert dec(ending) == dec(gl)


def test_late_invoice_catches_up_on_invoice_date(tmp_path):
    result = run_revrec_dir(
        tmp_path,
        [
            line(
                invoice_line_id="late",
                invoice_date="2026-02-03",
                period_start="2026-01-01",
                period_end="2026-01-31",
                amount="3100",
            )
        ],
    )
    try:
        assert_clean_with_month_end(result)
        rows = rollforward_months(result)
        assert rows == [("2026-02", Decimal("31.00"), Decimal("31.00"))]
    finally:
        result.connection.close()


def rollforward_months(result: RevrecResult):
    return [
        (m, dec(b), dec(r))
        for m, b, r in result.connection.execute(
            "SELECT month, billings, recognized_rev FROM deferred_revenue_rollforward ORDER BY month_start"
        ).fetchall()
    ]


def test_partial_credit_before_service_starts_hits_deferred_only(tmp_path):
    result = run_revrec_dir(
        tmp_path,
        [
            line(
                invoice_line_id="a1",
                invoice_date="2026-01-01",
                period_start="2026-02-01",
                period_end="2026-02-28",
                amount="28000",
            ),
            line(
                invoice_line_id="c1",
                line_type="credit_note",
                invoice_date="2026-01-15",
                period_start="2026-02-01",
                period_end="2026-02-28",
                amount="-7000",
            ),
        ],
    )
    try:
        assert_clean_with_month_end(result)
        split = result.connection.execute(
            "SELECT credit_to_revenue, credit_to_deferred FROM revrec_credit_split"
        ).fetchone()
        assert tuple(dec(v) for v in split) == (ZERO, Decimal("70.00"))
        months = {row["month"]: row for row in rollforward(result)}
        assert dec(months["2026-01"]["ending_deferred_rev"]) == Decimal("210.00")
        assert dec(months["2026-02"]["recognized_rev"]) == Decimal("210.00")
    finally:
        result.connection.close()


def test_one_day_service_period(tmp_path):
    result = run_revrec_dir(
        tmp_path,
        [line(invoice_line_id="d1", invoice_date="2026-03-31", period_start="2026-03-31", period_end="2026-03-31", amount="1234")],
    )
    try:
        assert_clean_with_month_end(result)
        assert rollforward_months(result) == [("2026-03", Decimal("12.34"), Decimal("12.34"))]
    finally:
        result.connection.close()


def test_decimal_mode_matches_cents_mode(tmp_path):
    rows = read_csv(SAMPLE / "invoice_lines.csv")
    decimal_rows = []
    for row in rows:
        copy = dict(row)
        copy["amount"] = f"{Decimal(row['amount']) / 100:.2f}"
        decimal_rows.append(copy)
    cents_result = run_revrec_dir(tmp_path, rows, name="cents")
    decimal_result = run_revrec_dir(tmp_path, decimal_rows, amount_unit="decimal", name="decimal")
    try:
        left = [tuple(r[k] for k in r) for r in rollforward(cents_result)]
        right = [tuple(r[k] for k in r) for r in rollforward(decimal_result)]
        assert left == right
        assert_clean_with_month_end(decimal_result)
    finally:
        cents_result.connection.close()
        decimal_result.connection.close()


def test_large_amount_does_not_drift(tmp_path):
    result = run_revrec_dir(
        tmp_path,
        [line(invoice_line_id="big", invoice_date="2026-01-01", period_start="2026-01-01", period_end="2026-12-31", amount="99999999999")],
    )
    try:
        assert_clean_with_month_end(result)
        total = result.connection.execute("SELECT SUM(recognized_amount) FROM revrec_daily_schedule").fetchone()[0]
        assert dec(total) == Decimal("999999999.99")
    finally:
        result.connection.close()


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"line_type": "discount"}, "line_type"),
        ({"period_end": "2025-12-31"}, "period_end before period_start"),
        ({"amount": "0"}, "zero amount"),
        ({"amount": "-500"}, "negative amount"),
        ({"line_type": "credit_note", "amount": "500"}, "positive amount"),
        ({"invoice_date": "not a date"}, "unreadable"),
        ({"currency": "eur"}, "settlement currency"),
    ],
)
def test_bad_lines_are_reported(tmp_path, overrides, fragment):
    base = dict(invoice_line_id="x1", invoice_date="2026-01-01", period_start="2026-01-01", period_end="2026-01-31", amount="3100")
    base.update(overrides)
    result = run_revrec_dir(tmp_path, [line(**base)])
    try:
        assert result.exit_code == 1
        assert any(fragment in issue for issue in result.issues), result.issues
    finally:
        result.connection.close()


def test_duplicate_line_id_is_reported(tmp_path):
    row = line(invoice_line_id="dup", invoice_date="2026-01-01", period_start="2026-01-01", period_end="2026-01-31", amount="3100")
    result = run_revrec_dir(tmp_path, [row, dict(row)])
    try:
        assert result.exit_code == 1
        assert any("more than once" in issue for issue in result.issues)
    finally:
        result.connection.close()


def test_cli_revrec_sample(tmp_path, capsys):
    code = main(["revrec", "--output-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "ASC 606 deferred revenue waterfall" in out
    assert "Roll-forward variance: $0.00 in every month." in out
    assert "recognized $2,126.17 + ending deferred $0.00 = net billings $2,126.17." in out
    for name in (
        "deferred_revenue_rollforward.csv",
        "deferred_revenue_waterfall.csv",
        "qbo_revrec_journal_entries.csv",
        "netsuite_revrec_journal_entries.csv",
    ):
        assert (tmp_path / name).is_file()
    rows = read_csv(tmp_path / "deferred_revenue_rollforward.csv")
    assert list(rows[0]) == [
        "month", "beginning_deferred_rev", "billings", "recognized_rev",
        "credits_adjustments", "ending_deferred_rev", "variance", "tie_status",
    ]
    assert all(row["variance"] == "0.00" for row in rows)


def test_cli_revrec_missing_file_exits_2(tmp_path, capsys):
    code = main(["revrec", "--input-dir", str(tmp_path / "missing")])
    err = capsys.readouterr().err
    assert code == 2
    assert "invoice_lines.csv" in err


def test_cli_payout_default_is_unchanged(tmp_path, capsys):
    code = main(["--output-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "payout tie-out" in out
    assert (tmp_path / "payout_reconciliation.csv").is_file()


def test_missing_required_column_raises(tmp_path):
    folder = tmp_path / "bad"
    folder.mkdir()
    (folder / "invoice_lines.csv").write_text("invoice_line_id,amount\n", encoding="utf-8")
    with pytest.raises(InputError):
        run_revrec_dir(tmp_path, input_dir=folder)
