"""Payout tie-out: every sample payout variance is 0.00."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from tests.helpers import dec, scalar

ANCHORS = [
    ("po_1Dec15Std", Decimal("269.04"), date(2025, 12, 15), "standard"),
    ("po_2Jan02Std", Decimal("685.32"), date(2026, 1, 2), "standard"),
    ("po_3Jan16Std", Decimal("247.77"), date(2026, 1, 16), "standard"),
    ("po_4Jan20Neg", Decimal("-486.46"), date(2026, 1, 20), "standard"),
    ("po_5Jan22Inst", Decimal("95.80"), date(2026, 1, 22), "instant"),
]


def test_sample_has_five_payouts_across_a_month_end(sample):
    count = scalar(sample, "SELECT COUNT(*) FROM payout_reconciliation")
    assert count >= 3
    assert count == 5
    boundary = scalar(
        sample,
        """
        SELECT COUNT(*)
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_ch_dec31'
          AND created_date = DATE '2025-12-31'
          AND automatic_payout_id = 'po_2Jan02Std'
        """,
    )
    assert boundary == 1
    arrival = scalar(
        sample,
        "SELECT arrival_date FROM payouts_norm WHERE payout_id = 'po_2Jan02Std'",
    )
    assert arrival == date(2026, 1, 2)


@pytest.mark.parametrize(("payout_id", "bank", "arrival", "method"), ANCHORS)
def test_payout_variance_is_zero(sample, payout_id, bank, arrival, method):
    row = sample.connection.execute(
        """
        SELECT arrival_date, method, bank_deposit, component_sum, variance, tie_status,
               typeof(variance)
        FROM payout_reconciliation
        WHERE payout_id = ?
        """,
        [payout_id],
    ).fetchone()
    assert row is not None
    assert row[0] == arrival
    assert row[1] == method
    assert dec(row[2]) == bank
    assert dec(row[3]) == bank
    assert dec(row[4]) == Decimal("0.00")
    assert isinstance(row[4], Decimal)
    assert row[5] == "TIED"
    assert str(row[6]).startswith("DECIMAL")


def test_component_columns_sum_to_bank_deposit(sample):
    mismatches = sample.connection.execute(
        """
        SELECT payout_id
        FROM payout_reconciliation
        WHERE gross_charges + refunds + disputes + dispute_fees + processing_fees
              + fx_gain_loss + reserve_holds + other_adjustments
              <> bank_deposit
           OR component_sum <> bank_deposit
        """
    ).fetchall()
    assert mismatches == []


def test_every_activity_row_buckets_sum_to_net(sample):
    bad = sample.connection.execute(
        """
        SELECT id
        FROM stg_stripe_balance_transactions
        WHERE NOT is_payout
          AND gross_charges + refunds + disputes + dispute_fees + processing_fees
              + fx_gain_loss + reserve_holds + other_adjustments
              <> line_net
        """
    ).fetchall()
    assert bad == []


def test_reported_net_equals_amount_minus_fee(sample):
    bad = sample.connection.execute(
        """
        SELECT id
        FROM stg_stripe_balance_transactions
        WHERE amount_dollars - fee_dollars <> reported_net
           OR line_net <> reported_net
           OR net_break <> 0
        """
    ).fetchall()
    assert bad == []


def test_payout_balance_transactions_offset_components(sample):
    """Components plus the payout balance transaction net to zero on the Stripe balance."""
    bad = sample.connection.execute(
        """
        SELECT payout_id, stripe_balance_delta
        FROM payout_reconciliation
        WHERE stripe_balance_delta <> 0
        """
    ).fetchall()
    assert bad == []


def test_no_orphan_payout_ids(sample):
    assert sample.connection.execute("SELECT * FROM orphan_payout_ids").fetchall() == []


def test_money_columns_are_decimal(sample):
    kinds = sample.connection.execute(
        """
        SELECT typeof(amount_dollars), typeof(fee_dollars), typeof(line_net), typeof(fx_delta)
        FROM stg_stripe_balance_transactions
        LIMIT 1
        """
    ).fetchone()
    assert kinds is not None
    assert all(str(kind).startswith("DECIMAL") for kind in kinds)


def test_sample_exit_code_is_clean(sample):
    assert sample.exit_code == 0
    assert sample.issues == []


def test_po_1_component_breakdown(sample):
    row = sample.connection.execute(
        """
        SELECT gross_charges, refunds, processing_fees, fx_gain_loss, component_count
        FROM payout_reconciliation
        WHERE payout_id = 'po_1Dec15Std'
        """
    ).fetchone()
    assert dec(row[0]) == Decimal("559.22")
    assert dec(row[1]) == Decimal("-280.00")
    assert dec(row[2]) == Decimal("-10.17")
    assert dec(row[3]) == Decimal("-0.01")
    assert row[4] == 7
