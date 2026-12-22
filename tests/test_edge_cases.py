"""Negative payouts, reserves, instant fees, bad inputs, and decimal mode."""

from __future__ import annotations

import csv
import shutil
from decimal import Decimal
from pathlib import Path

import pytest

from stripe_payout_gl.errors import InputError
from stripe_payout_gl.schema import BALANCE_TRANSACTION_COLUMNS, PAYOUT_COLUMNS
from tests.helpers import ROOT, bt, dec, payout, run_dir, scalar, write_csv


def test_negative_payout_credits_the_bank(sample):
    debit, credit = sample.connection.execute(
        """
        SELECT debit, credit
        FROM gl_journal_lines
        WHERE source_ref = 'po_4Jan20Neg' AND bucket = 'payout_transfer'
        """
    ).fetchone()
    assert dec(debit) == Decimal("0.00")
    assert dec(credit) == Decimal("486.46")
    variance = scalar(
        sample,
        "SELECT variance FROM payout_reconciliation WHERE payout_id = 'po_4Jan20Neg'",
    )
    assert dec(variance) == Decimal("0.00")


def test_reserve_hold_is_a_balance_sheet_account(sample):
    signed, kind = sample.connection.execute(
        """
        SELECT reserve_holds, row_kind
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_reserve_25'
        """
    ).fetchone()
    assert kind == "reserve"
    assert dec(signed) == Decimal("-25.00")
    debit, account = sample.connection.execute(
        """
        SELECT debit, qbo_account_name
        FROM gl_journal_lines
        WHERE source_ref = 'po_4Jan20Neg' AND bucket = 'reserve_holds'
        """
    ).fetchone()
    assert dec(debit) == Decimal("25.00")
    assert account == "Stripe Reserve"
    processing = scalar(
        sample,
        """
        SELECT processing_fees
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_reserve_25'
        """,
    )
    assert dec(processing) == Decimal("0.00")


def test_instant_payout_fee_is_a_processing_fee(sample):
    fees, kind = sample.connection.execute(
        """
        SELECT processing_fees, row_kind
        FROM stg_stripe_balance_transactions
        WHERE id = 'txn_instant_fee'
        """
    ).fetchone()
    assert kind == "processing_fee"
    assert dec(fees) == Decimal("-1.00")
    posted = scalar(
        sample,
        """
        SELECT debit
        FROM gl_journal_lines
        WHERE journal_no = 'PO26012201' AND bucket = 'processing_fees'
        """,
    )
    # 3.20 card fee plus the 1.00 instant payout fee.
    assert dec(posted) == Decimal("4.20")
    status = scalar(
        sample,
        "SELECT tie_status FROM payout_reconciliation WHERE payout_id = 'po_5Jan22Inst'",
    )
    assert status == "TIED"


def test_perturbed_payout_is_out_of_balance(tmp_path):
    source = tmp_path / "perturbed"
    shutil.copytree(ROOT / "sample_data", source)
    payout_path = source / "payouts.csv"
    with payout_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
        fieldnames = list(rows[0].keys()) if rows else []
    changed = False
    for row in rows:
        if row["id"] == "po_1Dec15Std":
            row["amount"] = str(int(row["amount"]) + 1)
            changed = True
    assert changed
    with payout_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    result = run_dir(tmp_path, input_dir=source, name="perturbed")
    try:
        assert result.exit_code == 1
        po_1 = result.connection.execute(
            """
            SELECT variance, tie_status
            FROM payout_reconciliation
            WHERE payout_id = 'po_1Dec15Std'
            """
        ).fetchone()
        assert dec(po_1[0]) == Decimal("-0.01")
        assert po_1[1] == "OUT_OF_BALANCE"
        others = result.connection.execute(
            """
            SELECT tie_status
            FROM payout_reconciliation
            WHERE payout_id <> 'po_1Dec15Std'
            """
        ).fetchall()
        assert others
        assert all(status == "TIED" for (status,) in others)
        unbalanced = result.connection.execute(
            """
            SELECT balance_status
            FROM journal_balance
            WHERE source_ref = 'po_1Dec15Std'
            """
        ).fetchone()[0]
        assert unbalanced == "UNBALANCED"
        assert any("po_1Dec15Std" in issue and "OUT_OF_BALANCE" in issue for issue in result.issues)
        assert "OUT OF BALANCE" in result.summary_text
    finally:
        result.connection.close()


def test_decimal_mode_matches_cents_mode(sample, tmp_path):
    decimal_dir = tmp_path / "decimal-input"
    decimal_dir.mkdir()
    _rewrite_money(
        ROOT / "sample_data" / "balance_transactions.csv",
        decimal_dir / "balance_transactions.csv",
        ("amount", "fee", "net", "customer_facing_amount"),
    )
    _rewrite_money(
        ROOT / "sample_data" / "payouts.csv",
        decimal_dir / "payouts.csv",
        ("amount",),
    )
    result = run_dir(tmp_path, input_dir=decimal_dir, amount_unit="decimal", name="decimal")
    try:
        cents = sample.connection.execute(
            """
            SELECT payout_id, bank_deposit, component_sum, variance, tie_status
            FROM payout_reconciliation
            ORDER BY payout_id
            """
        ).fetchall()
        decimals = result.connection.execute(
            """
            SELECT payout_id, bank_deposit, component_sum, variance, tie_status
            FROM payout_reconciliation
            ORDER BY payout_id
            """
        ).fetchall()
        assert len(cents) == len(decimals)
        for left, right in zip(cents, decimals, strict=True):
            assert left[0] == right[0]
            assert dec(left[1]) == dec(right[1])
            assert dec(left[2]) == dec(right[2])
            assert dec(left[3]) == dec(right[3]) == Decimal("0.00")
            assert left[4] == right[4] == "TIED"
        fx = result.connection.execute(
            """
            SELECT fx_gain_loss
            FROM stg_stripe_balance_transactions
            WHERE id = 'txn_ch_eur_50'
            """
        ).fetchone()[0]
        assert dec(fx) == Decimal("-0.01")
        assert result.exit_code == 0
    finally:
        result.connection.close()


def test_large_cent_amount_does_not_use_float(tmp_path):
    amount = 123_456_789
    fee = 1
    net = amount - fee
    balance = [
        bt(
            id="txn_charge",
            amount=amount,
            fee=fee,
            net=net,
            created="2026-05-04T12:00:00Z",
            automatic_payout_id="po_case",
            description="Large charge",
        ),
        bt(
            id="txn_payout",
            type="payout",
            reporting_category="payout",
            amount=-net,
            fee=0,
            net=-net,
            created="2026-05-06T12:00:00Z",
            automatic_payout_id="po_case",
            description="Payout",
            customer_facing_amount="",
            customer_facing_currency="",
        ),
    ]
    payouts = [
        payout(
            id="po_case",
            amount=net,
            arrival_date="2026-05-06",
            created="2026-05-06T12:00:00Z",
            balance_transaction_id="txn_payout",
        )
    ]
    result = run_dir(tmp_path, balance_rows=balance, payout_rows=payouts, name="large")
    try:
        gross, line_net, kind = result.connection.execute(
            """
            SELECT gross_charges, line_net, typeof(gross_charges)
            FROM stg_stripe_balance_transactions
            WHERE id = 'txn_charge'
            """
        ).fetchone()
        assert gross == Decimal("1234567.89")
        assert line_net == Decimal("1234567.88")
        assert str(kind).startswith("DECIMAL")
        assert result.exit_code == 0
        bank = (result.output_paths["payout_reconciliation"].read_text(encoding="utf-8"))
        assert "1234567.88" in bank
        assert "1234567.8800000001" not in bank
    finally:
        result.connection.close()


def test_dispute_fee_in_the_fee_column(tmp_path):
    balance = [
        bt(
            id="txn_dispute",
            type="adjustment",
            reporting_category="dispute",
            amount=-10000,
            fee=1500,
            net=-11500,
            created="2026-02-02T00:00:00Z",
            automatic_payout_id="po_d",
            description="Dispute withdrawal",
            customer_facing_amount=-10000,
        ),
        bt(
            id="txn_payout",
            type="payout",
            reporting_category="payout",
            amount=11500,
            fee=0,
            net=11500,
            created="2026-02-04T00:00:00Z",
            automatic_payout_id="po_d",
            description="Negative payout",
            customer_facing_amount="",
            customer_facing_currency="",
        ),
    ]
    payouts = [
        payout(
            id="po_d",
            amount=-11500,
            arrival_date="2026-02-04",
            created="2026-02-04T00:00:00Z",
            balance_transaction_id="txn_payout",
            description="Negative payout",
        )
    ]
    result = run_dir(tmp_path, balance_rows=balance, payout_rows=payouts, name="dispute-fee")
    try:
        disputes, dispute_fees, processing = result.connection.execute(
            """
            SELECT disputes, dispute_fees, processing_fees
            FROM stg_stripe_balance_transactions
            WHERE id = 'txn_dispute'
            """
        ).fetchone()
        assert dec(disputes) == Decimal("-100.00")
        assert dec(dispute_fees) == Decimal("-15.00")
        assert dec(processing) == Decimal("0.00")
        assert result.exit_code == 0
        lines = result.connection.execute(
            """
            SELECT qbo_account_name, debit, credit
            FROM gl_journal_lines
            ORDER BY line_order
            """
        ).fetchall()
        posted = {(name, dec(debit), dec(credit)) for name, debit, credit in lines}
        assert ("Chargebacks", Decimal("100.00"), Decimal("0.00")) in posted
        assert ("Dispute Fees", Decimal("15.00"), Decimal("0.00")) in posted
        assert ("Operating Bank Account", Decimal("0.00"), Decimal("115.00")) in posted
    finally:
        result.connection.close()


def test_unmapped_adjustment_still_ties(tmp_path):
    balance = [
        bt(
            id="txn_adj",
            type="adjustment",
            reporting_category="other_adjustment",
            amount=-500,
            fee=0,
            net=-500,
            created="2026-04-01T00:00:00Z",
            automatic_payout_id="po_a",
            description="Manual adjustment",
        ),
        bt(
            id="txn_payout",
            type="payout",
            reporting_category="payout",
            amount=500,
            fee=0,
            net=500,
            created="2026-04-03T00:00:00Z",
            automatic_payout_id="po_a",
            description="Payout",
            customer_facing_amount="",
            customer_facing_currency="",
        ),
    ]
    payouts = [
        payout(
            id="po_a",
            amount=-500,
            arrival_date="2026-04-03",
            created="2026-04-03T00:00:00Z",
            balance_transaction_id="txn_payout",
        )
    ]
    result = run_dir(tmp_path, balance_rows=balance, payout_rows=payouts, name="other")
    try:
        other = scalar(
            result,
            "SELECT other_adjustments FROM stg_stripe_balance_transactions WHERE id = 'txn_adj'",
        )
        assert dec(other) == Decimal("-5.00")
        assert result.exit_code == 0
        account, debit = result.connection.execute(
            """
            SELECT qbo_account_name, debit
            FROM gl_journal_lines
            WHERE bucket = 'other_adjustments'
            """
        ).fetchone()
        assert account == "Other Stripe Adjustments"
        assert dec(debit) == Decimal("5.00")
    finally:
        result.connection.close()


def test_negative_accrual_clears_on_the_later_payout(tmp_path):
    balance = [
        bt(
            id="txn_refund",
            type="refund",
            reporting_category="refund",
            amount=-1000,
            fee=0,
            net=-1000,
            created="2026-03-31T18:00:00Z",
            automatic_payout_id="po_next",
            description="Refund across month end",
        ),
        bt(
            id="txn_payout",
            type="payout",
            reporting_category="payout",
            amount=1000,
            fee=0,
            net=1000,
            created="2026-04-02T00:00:00Z",
            automatic_payout_id="po_next",
            description="Negative payout",
            customer_facing_amount="",
            customer_facing_currency="",
        ),
    ]
    payouts = [
        payout(
            id="po_next",
            amount=-1000,
            arrival_date="2026-04-02",
            created="2026-04-02T00:00:00Z",
            balance_transaction_id="txn_payout",
            description="Negative payout",
        )
    ]
    result = run_dir(tmp_path, balance_rows=balance, payout_rows=payouts, name="accrual")
    try:
        assert result.exit_code == 0
        month_end = result.connection.execute(
            """
            SELECT bucket, debit, credit, journal_date
            FROM gl_journal_lines
            WHERE source_kind = 'month_end'
            ORDER BY line_order
            """
        ).fetchall()
        assert [(row[0], dec(row[1]), dec(row[2])) for row in month_end] == [
            ("refunds", Decimal("10.00"), Decimal("0.00")),
            ("stripe_clearing", Decimal("0.00"), Decimal("10.00")),
        ]
        assert month_end[0][3].isoformat() == "2026-03-31"
        payout_lines = result.connection.execute(
            """
            SELECT bucket, debit, credit
            FROM gl_journal_lines
            WHERE source_kind = 'payout'
            ORDER BY line_order
            """
        ).fetchall()
        assert [(row[0], dec(row[1]), dec(row[2])) for row in payout_lines] == [
            ("payout_transfer", Decimal("0.00"), Decimal("10.00")),
            ("stripe_clearing", Decimal("10.00"), Decimal("0.00")),
        ]
    finally:
        result.connection.close()


def test_coa_override_renames_the_qbo_account(tmp_path):
    coa_path = tmp_path / "coa.csv"
    text = (ROOT / "config" / "coa_mapping.csv").read_text(encoding="utf-8")
    coa_path.write_text(text.replace("Sales Revenue", "Product Revenue"), encoding="utf-8")
    # The replacement also rewrites the NetSuite label. QBO must follow the file.
    result = run_dir(
        tmp_path,
        input_dir=ROOT / "sample_data",
        coa_path=coa_path,
        name="coa",
    )
    try:
        names = {
            row[0]
            for row in result.connection.execute(
                'SELECT DISTINCT "AccountName" FROM qbo_journal_entries'
            ).fetchall()
        }
        assert "Product Revenue" in names
        assert "Sales Revenue" not in names
        assert result.exit_code == 0
    finally:
        result.connection.close()


def test_missing_required_column_is_an_input_error(tmp_path):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "balance_transactions.csv").write_text(
        "id,type,fee,net,currency,created\ntxn,charge,0,100,usd,2026-01-01T00:00:00Z\n",
        encoding="utf-8",
    )
    (bad / "payouts.csv").write_text(
        "id,amount,arrival_date\npo,100,2026-01-02\n",
        encoding="utf-8",
    )
    with pytest.raises(InputError, match="amount"):
        run_dir(tmp_path, input_dir=bad, name="missing-column")


def test_duplicate_balance_transaction_id_fails(tmp_path):
    balance = [
        bt(
            id="txn_dup",
            amount=1000,
            fee=0,
            net=1000,
            created="2026-05-01T00:00:00Z",
            automatic_payout_id="po_d",
            description="First",
        ),
        bt(
            id="txn_dup",
            amount=1000,
            fee=0,
            net=1000,
            created="2026-05-01T00:00:00Z",
            automatic_payout_id="po_d",
            description="Second",
        ),
        bt(
            id="txn_payout",
            type="payout",
            reporting_category="payout",
            amount=-1000,
            fee=0,
            net=-1000,
            created="2026-05-02T00:00:00Z",
            automatic_payout_id="po_d",
            description="Payout",
            customer_facing_amount="",
            customer_facing_currency="",
        ),
    ]
    payouts = [
        payout(
            id="po_d",
            amount=1000,
            arrival_date="2026-05-02",
            created="2026-05-02T00:00:00Z",
            balance_transaction_id="txn_payout",
        )
    ]
    result = run_dir(tmp_path, balance_rows=balance, payout_rows=payouts, name="dup")
    try:
        assert result.exit_code == 1
        assert any("Duplicate balance transaction id txn_dup" in issue for issue in result.issues)
    finally:
        result.connection.close()


def test_missing_fx_rate_is_reported(tmp_path):
    balance = [
        bt(
            id="txn_fx",
            amount=5000,
            fee=0,
            net=5000,
            created="2026-05-01T00:00:00Z",
            automatic_payout_id="po_fx",
            description="EUR charge without a rate",
            customer_facing_amount=4000,
            customer_facing_currency="eur",
            exchange_rate="",
        ),
        bt(
            id="txn_payout",
            type="payout",
            reporting_category="payout",
            amount=-5000,
            fee=0,
            net=-5000,
            created="2026-05-03T00:00:00Z",
            automatic_payout_id="po_fx",
            description="Payout",
            customer_facing_amount="",
            customer_facing_currency="",
        ),
    ]
    payouts = [
        payout(
            id="po_fx",
            amount=5000,
            arrival_date="2026-05-03",
            created="2026-05-03T00:00:00Z",
            balance_transaction_id="txn_payout",
        )
    ]
    result = run_dir(tmp_path, balance_rows=balance, payout_rows=payouts, name="fx-missing")
    try:
        assert result.exit_code == 1
        assert any("no exchange rate" in issue for issue in result.issues)
        status = scalar(
            result,
            "SELECT tie_status FROM payout_reconciliation WHERE payout_id = 'po_fx'",
        )
        assert status == "TIED"
    finally:
        result.connection.close()


def test_stripe_export_header_aliases(tmp_path):
    balance_path_dir = tmp_path / "aliases"
    balance_path_dir.mkdir()
    (balance_path_dir / "balance_transactions.csv").write_text(
        "\n".join(
            [
                "balance_transaction_id,type,gross,fee,net,currency,created,reporting_category,payout_id,description",
                "txn_c,charge,5000,150,4850,usd,2026-06-01T00:00:00Z,charge,po_a,Card charge",
                "txn_p,payout,-4850,0,-4850,usd,2026-06-03T00:00:00Z,payout,po_a,Payout",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (balance_path_dir / "payouts.csv").write_text(
        "\n".join(
            [
                "payout_id,amount,arrival_date,method",
                "po_a,4850,2026-06-03,standard",
                "",
            ]
        ),
        encoding="utf-8",
    )
    result = run_dir(tmp_path, input_dir=balance_path_dir, name="aliases")
    try:
        assert result.exit_code == 0
        gross, fee = result.connection.execute(
            """
            SELECT gross_charges, processing_fees
            FROM stg_stripe_balance_transactions
            WHERE id = 'txn_c'
            """
        ).fetchone()
        assert dec(gross) == Decimal("50.00")
        assert dec(fee) == Decimal("-1.50")
    finally:
        result.connection.close()


def test_brand_name_comes_from_settings(tmp_path):
    settings = tmp_path / "settings.toml"
    settings.write_text(
        "\n".join(
            [
                'brand_name = "Northwind Books"',
                'amount_unit = "cents"',
                'settlement_currency = "usd"',
                'vendor_name = "Stripe"',
                'subsidiary = "Parent Company"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    balance = [
        bt(
            id="txn_c",
            amount=100,
            fee=0,
            net=100,
            created="2026-05-01T00:00:00Z",
            automatic_payout_id="po_b",
            description="Charge",
        ),
        bt(
            id="txn_p",
            type="payout",
            reporting_category="payout",
            amount=-100,
            fee=0,
            net=-100,
            created="2026-05-02T00:00:00Z",
            automatic_payout_id="po_b",
            description="Payout",
            customer_facing_amount="",
            customer_facing_currency="",
        ),
    ]
    payouts = [
        payout(
            id="po_b",
            amount=100,
            arrival_date="2026-05-02",
            created="2026-05-02T00:00:00Z",
            balance_transaction_id="txn_p",
        )
    ]
    result = run_dir(
        tmp_path,
        balance_rows=balance,
        payout_rows=payouts,
        settings_path=settings,
        name="brand",
    )
    try:
        assert "Northwind Books" in result.summary_text
        assert result.settings.brand_name == "Northwind Books"
    finally:
        result.connection.close()


def _rewrite_money(source: Path, dest: Path, columns: tuple[str, ...]) -> None:
    with source.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        fieldnames = list(reader.fieldnames or [])
    for row in rows:
        for column in columns:
            raw = row.get(column, "")
            if raw == "":
                continue
            row[column] = f"{(Decimal(raw) / Decimal(100)).quantize(Decimal('0.01'))}"
    write_csv(dest, tuple(fieldnames), rows)


def test_schema_columns_cover_the_sample_header():
    with (ROOT / "sample_data" / "balance_transactions.csv").open(
        newline="", encoding="utf-8"
    ) as handle:
        balance_header = next(csv.reader(handle))
    with (ROOT / "sample_data" / "payouts.csv").open(newline="", encoding="utf-8") as handle:
        payout_header = next(csv.reader(handle))
    assert balance_header == list(BALANCE_TRANSACTION_COLUMNS)
    assert payout_header == list(PAYOUT_COLUMNS)
