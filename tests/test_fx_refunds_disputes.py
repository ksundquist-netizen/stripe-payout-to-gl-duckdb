"""FX rounding pennies, refunded and kept fees, lost and won disputes."""

from __future__ import annotations

from decimal import Decimal

from tests.helpers import dec


def _row(sample, bt_id: str):
    return sample.connection.execute(
        """
        SELECT gross_charges, refunds, disputes, dispute_fees, processing_fees,
               fx_gain_loss, amount_dollars, line_net, row_kind
        FROM stg_stripe_balance_transactions
        WHERE id = ?
        """,
        [bt_id],
    ).fetchone()


def test_eur_charge_fx_penny(sample):
    gross, _refunds, _disputes, _dispute_fees, fees, fx, amount, net, kind = _row(
        sample, "txn_ch_eur_50"
    )
    assert kind == "charge"
    assert dec(amount) == Decimal("54.21")
    assert dec(gross) == Decimal("54.22")
    assert dec(fx) == Decimal("-0.01")
    assert dec(fees) == Decimal("-1.87")
    assert dec(net) == Decimal("52.34")
    assert dec(gross) + dec(fx) + dec(fees) == dec(net)


def test_gbp_charge_fx_penny(sample):
    gross, _refunds, _disputes, _dispute_fees, fees, fx, amount, net, kind = _row(
        sample, "txn_ch_gbp_40"
    )
    assert kind == "charge"
    assert dec(amount) == Decimal("50.88")
    assert dec(gross) == Decimal("50.87")
    assert dec(fx) == Decimal("0.01")
    assert dec(fees) == Decimal("-1.78")
    assert dec(net) == Decimal("49.10")


def test_eur_refund_fx_penny(sample):
    _gross, refunds, _disputes, _dispute_fees, fees, fx, amount, net, kind = _row(
        sample, "txn_re_eur_20"
    )
    assert kind == "refund"
    assert dec(amount) == Decimal("-21.68")
    assert dec(refunds) == Decimal("-21.69")
    assert dec(fx) == Decimal("0.01")
    assert dec(fees) == Decimal("0.00")
    assert dec(net) == Decimal("-21.68")


def test_usd_charge_has_no_fx(sample):
    gross, _refunds, _disputes, _dispute_fees, fees, fx, amount, net, _kind = _row(
        sample, "txn_ch_100"
    )
    assert dec(fx) == Decimal("0.00")
    assert dec(gross) == dec(amount) == Decimal("100.00")
    assert dec(fees) == Decimal("-3.20")
    assert dec(net) == Decimal("96.80")


def test_full_refund_returns_processing_fee(sample):
    _gross, refunds, _disputes, _dispute_fees, fees, fx, _amount, net, kind = _row(
        sample, "txn_re_full_250"
    )
    assert kind == "refund"
    assert dec(refunds) == Decimal("-250.00")
    assert dec(fees) == Decimal("7.55")
    assert dec(fx) == Decimal("0.00")
    assert dec(net) == Decimal("-242.45")
    original_fee = sample.connection.execute(
        """
        SELECT processing_fees
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_ch_250'
        """
    ).fetchone()[0]
    assert dec(original_fee) == Decimal("-7.55")
    assert dec(original_fee) + dec(fees) == Decimal("0.00")


def test_partial_refund_keeps_processing_fee(sample):
    _gross, refunds, _disputes, _dispute_fees, fees, _fx, _amount, net, _kind = _row(
        sample, "txn_re_partial_30"
    )
    assert dec(refunds) == Decimal("-30.00")
    assert dec(fees) == Decimal("0.00")
    assert dec(net) == Decimal("-30.00")
    kept = sample.connection.execute(
        """
        SELECT processing_fees
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_ch_80'
        """
    ).fetchone()[0]
    assert dec(kept) == Decimal("-2.62")


def test_large_refund_does_not_return_original_fee(sample):
    _gross, refunds, _disputes, _dispute_fees, fees, _fx, _amount, net, _kind = _row(
        sample, "txn_re_full_500"
    )
    assert dec(refunds) == Decimal("-500.00")
    assert dec(fees) == Decimal("0.00")
    assert dec(net) == Decimal("-500.00")
    original = sample.connection.execute(
        """
        SELECT processing_fees
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_ch_dec31'
        """
    ).fetchone()[0]
    assert dec(original) == Decimal("-14.80")


def test_dispute_loss_and_separate_fee(sample):
    loss = _row(sample, "txn_dispute_75")
    fee = _row(sample, "txn_dispute_fee_15")
    assert loss[8] == "dispute"
    assert dec(loss[2]) == Decimal("-75.00")
    assert dec(loss[3]) == Decimal("0.00")
    assert dec(loss[4]) == Decimal("0.00")
    assert fee[8] == "dispute_fee"
    assert dec(fee[3]) == Decimal("-15.00")
    assert dec(fee[4]) == Decimal("0.00")
    assert dec(fee[7]) == Decimal("-15.00")


def test_dispute_win_reverses_principal_not_fee(sample):
    win = _row(sample, "txn_dispute_rev_75")
    assert win[8] == "dispute"
    assert dec(win[2]) == Decimal("75.00")
    assert dec(win[3]) == Decimal("0.00")
    signed = sample.connection.execute(
        """
        SELECT
            SUM(disputes) AS disputes,
            SUM(dispute_fees) AS dispute_fees
        FROM stg_stripe_balance_transactions
        """
    ).fetchone()
    assert dec(signed[0]) == Decimal("0.00")
    assert dec(signed[1]) == Decimal("-15.00")
    journal = sample.connection.execute(
        """
        SELECT
            SUM(debit - credit) FILTER (WHERE bucket = 'disputes'),
            SUM(debit - credit) FILTER (WHERE bucket = 'dispute_fees')
        FROM gl_journal_lines
        """
    ).fetchone()
    assert dec(journal[0]) == Decimal("0.00")
    assert dec(journal[1]) == Decimal("15.00")


def test_fx_posts_to_the_journal(sample):
    loss = sample.connection.execute(
        """
        SELECT debit, credit
        FROM gl_journal_lines
        WHERE journal_no = 'PO25121501' AND bucket = 'fx_gain_loss'
        """
    ).fetchone()
    gain = sample.connection.execute(
        """
        SELECT debit, credit
        FROM gl_journal_lines
        WHERE journal_no = 'PO26011601' AND bucket = 'fx_gain_loss'
        """
    ).fetchone()
    assert dec(loss[0]) == Decimal("0.01")
    assert dec(loss[1]) == Decimal("0.00")
    assert dec(gain[0]) == Decimal("0.00")
    assert dec(gain[1]) == Decimal("0.02")


def test_comma_in_description_survives_the_load(sample):
    description = sample.connection.execute(
        """
        SELECT description
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_re_full_250'
        """
    ).fetchone()[0]
    assert description == "Full refund of card charge, processing fee returned"
