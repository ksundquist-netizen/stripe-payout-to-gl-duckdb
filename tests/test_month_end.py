"""December activity paid in January stays in Stripe Clearing at month-end."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from tests.helpers import dec, scalar


def test_dec31_charge_is_accrued_not_recognized_on_the_payout(sample):
    recognition, journal_no, month_end = sample.connection.execute(
        """
        SELECT recognition, payout_journal_no, created_month_end
        FROM activity_recognition
        WHERE id = 'txn_ch_dec31'
        """
    ).fetchone()
    assert recognition == "month_end"
    assert journal_no == "PO26010201"
    assert month_end == date(2025, 12, 31)
    payout_revenue = scalar(
        sample,
        """
        SELECT credit
        FROM gl_journal_lines
        WHERE journal_no = 'PO26010201' AND bucket = 'gross_charges'
        """,
    )
    # The January 1 charge is the only revenue on the payout journal.
    assert dec(payout_revenue) == Decimal("200.00")
    assert dec(scalar(
        sample,
        """
        SELECT gross_charges FROM stg_stripe_balance_transactions WHERE id = 'txn_ch_dec31'
        """,
    )) == Decimal("500.00")


def test_jan1_activity_is_recognized_on_the_payout(sample):
    recognition = scalar(
        sample,
        "SELECT recognition FROM activity_recognition WHERE id = 'txn_ch_jan1'",
    )
    assert recognition == "payout"
    december = scalar(
        sample,
        """
        SELECT COUNT(*)
        FROM gl_journal_lines
        WHERE journal_no = 'ME251231'
          AND memo LIKE '%txn_ch_jan1%'
        """,
    )
    assert december == 0
    refund = scalar(
        sample,
        "SELECT recognition FROM activity_recognition WHERE id = 'txn_re_jan1_20'",
    )
    assert refund == "payout"


def test_month_end_journal_holds_december_clearing(sample):
    revenue, fees, disputes, dispute_fees, clearing = sample.connection.execute(
        """
        SELECT
            SUM(credit) FILTER (WHERE bucket = 'gross_charges'),
            SUM(debit) FILTER (WHERE bucket = 'processing_fees'),
            SUM(debit) FILTER (WHERE bucket = 'disputes'),
            SUM(debit) FILTER (WHERE bucket = 'dispute_fees'),
            SUM(debit - credit) FILTER (WHERE bucket = 'stripe_clearing')
        FROM gl_journal_lines
        WHERE journal_no = 'ME251231'
        """
    ).fetchone()
    assert dec(revenue) == Decimal("710.00")
    assert dec(fees) == Decimal("21.49")
    assert dec(disputes) == Decimal("75.00")
    assert dec(dispute_fees) == Decimal("15.00")
    assert dec(clearing) == Decimal("598.51")
    journal_date = scalar(
        sample,
        "SELECT journal_date FROM journal_balance WHERE journal_no = 'ME251231'",
    )
    assert journal_date == date(2025, 12, 31)


def test_jan2_payout_releases_accrued_clearing_only(sample):
    release = scalar(
        sample,
        """
        SELECT credit
        FROM gl_journal_lines
        WHERE journal_no = 'PO26010201' AND bucket = 'stripe_clearing'
        """,
    )
    assert dec(release) == Decimal("511.42")
    dispute_lines = scalar(
        sample,
        """
        SELECT COUNT(*)
        FROM gl_journal_lines
        WHERE journal_no = 'PO26010201'
          AND bucket IN ('disputes', 'dispute_fees')
        """,
    )
    assert dispute_lines == 0
    bank = scalar(
        sample,
        """
        SELECT debit
        FROM gl_journal_lines
        WHERE journal_no = 'PO26010201' AND bucket = 'payout_transfer'
        """,
    )
    assert dec(bank) == Decimal("685.32")


def test_pending_december_charge_remains_after_the_jan2_payout(sample):
    """The paid Dec 31 charge clears on Jan 2. The pending Dec 31 charge does not."""
    pending_net = scalar(
        sample,
        """
        SELECT line_net
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_pend_dec31'
        """,
    )
    assert dec(pending_net) == Decimal("87.09")
    in_payout = scalar(
        sample,
        """
        SELECT automatic_payout_id
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_pend_dec31'
        """,
    )
    assert in_payout is None
    clearing_on_jan2 = scalar(
        sample,
        """
        SELECT CAST(SUM(debit - credit) AS DECIMAL(18, 2))
        FROM gl_journal_lines
        WHERE bucket = 'stripe_clearing'
          AND journal_date <= DATE '2026-01-02'
        """,
    )
    assert dec(clearing_on_jan2) == Decimal("87.09")
    clearing_at_dec31 = scalar(
        sample,
        """
        SELECT CAST(SUM(debit - credit) AS DECIMAL(18, 2))
        FROM gl_journal_lines
        WHERE bucket = 'stripe_clearing'
          AND journal_date <= DATE '2025-12-31'
        """,
    )
    assert dec(clearing_at_dec31) == Decimal("598.51")


def test_january_pending_charge_accrues_on_jan31(sample):
    recognition = scalar(
        sample,
        "SELECT recognition FROM activity_recognition WHERE id = 'txn_pend_jan15'",
    )
    assert recognition == "month_end"
    revenue, clearing = sample.connection.execute(
        """
        SELECT
            SUM(credit) FILTER (WHERE bucket = 'gross_charges'),
            SUM(debit) FILTER (WHERE bucket = 'stripe_clearing')
        FROM gl_journal_lines
        WHERE journal_no = 'ME260131'
        """
    ).fetchone()
    assert dec(revenue) == Decimal("55.00")
    assert dec(clearing) == Decimal("53.10")
    ending = scalar(
        sample,
        """
        SELECT ending_clearing
        FROM stripe_clearing_rollforward
        WHERE month_end = DATE '2026-01-31'
        """,
    )
    assert dec(ending) == Decimal("140.19")


def test_clearing_rollforward_ties_and_matches_the_journals(sample):
    rows = sample.connection.execute(
        """
        SELECT month_end, ending_clearing, pending_net, variance, tie_status
        FROM stripe_clearing_rollforward
        ORDER BY month_end
        """
    ).fetchall()
    assert [row[0] for row in rows] == [date(2025, 12, 31), date(2026, 1, 31)]
    assert dec(rows[0][1]) == dec(rows[0][2]) == Decimal("598.51")
    assert dec(rows[1][1]) == dec(rows[1][2]) == Decimal("140.19")
    assert dec(rows[0][3]) == dec(rows[1][3]) == Decimal("0.00")
    assert rows[0][4] == rows[1][4] == "TIED"
    for month_end, ending, pending, _variance, _status in rows:
        journal_clearing = scalar(
            sample,
            """
            SELECT CAST(COALESCE(SUM(debit - credit), 0) AS DECIMAL(18, 2))
            FROM gl_journal_lines
            WHERE bucket = 'stripe_clearing'
              AND journal_date <= ?
            """,
            [month_end],
        )
        assert dec(journal_clearing) == dec(ending) == dec(pending)
