#!/usr/bin/env python3
"""Write sample_data/balance_transactions.csv and sample_data/payouts.csv.

Amounts in this file are major units (dollars). The CSV stores integer minor
units, the same convention as the Stripe API and Sigma exports.

    python3 scripts/build_sample_data.py

The payout balance transaction net is the opposite of the bank deposit, so
each payout group sums to zero on the Stripe balance. Bank deposit equals the
sum of the other nets in the payout.
"""

from __future__ import annotations

import csv
import sys
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stripe_payout_gl.schema import BALANCE_TRANSACTION_COLUMNS, PAYOUT_COLUMNS

CENT = Decimal("0.01")
ZERO = Decimal("0.00")

# Hand-checked anchors. build_tables() refuses to write if a payout drifts.
EXPECTED_BANK = {
    "po_1Dec15Std": Decimal("269.04"),
    "po_2Jan02Std": Decimal("685.32"),
    "po_3Jan16Std": Decimal("247.77"),
    "po_4Jan20Neg": Decimal("-486.46"),
    "po_5Jan22Inst": Decimal("95.80"),
}

KIND_TO_TYPE = {
    "charge": ("charge", "charge"),
    "refund": ("refund", "refund"),
    "dispute": ("adjustment", "dispute"),
    "dispute_reversal": ("adjustment", "dispute_reversal"),
    "dispute_fee": ("stripe_fee", "fee"),
    "reserve": ("reserve_transaction", "risk_reserved_funds"),
    "instant_fee": ("stripe_fee", "fee"),
    "payout": ("payout", "payout"),
}


def money(value: str) -> Decimal:
    amount = Decimal(value)
    quantized = amount.quantize(CENT, rounding=ROUND_HALF_UP)
    if amount != quantized:
        raise ValueError(f"{value} is not an exact cent amount.")
    return quantized


def minor_units(amount: Decimal) -> str:
    minor = (amount.quantize(CENT) * Decimal("100")).to_integral_value(rounding=ROUND_HALF_UP)
    return format(minor, "f")


@dataclass(frozen=True)
class Activity:
    id: str
    kind: str
    created: str
    amount: Decimal
    fee: Decimal
    description: str
    presentment: Decimal | None = None
    presentment_currency: str | None = None
    exchange_rate: str | None = None
    available_on: str = ""
    status: str = "available"
    source: str = ""
    charge_id: str = ""
    customer_id: str = ""
    payment_intent_id: str = ""

    @property
    def net(self) -> Decimal:
        return (self.amount - self.fee).quantize(CENT)


@dataclass(frozen=True)
class PayoutSpec:
    id: str
    arrival_date: str
    created: str
    method: str
    description: str
    automatic: str
    activities: tuple[Activity, ...]

    @property
    def bank_deposit(self) -> Decimal:
        return sum((row.net for row in self.activities), ZERO).quantize(CENT)


def _fx_checks() -> None:
    """Lock the pennies the SQL model must reproduce. Half away from zero."""
    eur = (Decimal("50.00") * Decimal("1.084320")).quantize(CENT, rounding=ROUND_HALF_UP)
    eur_refund = (Decimal("20.00") * Decimal("1.084320")).quantize(CENT, rounding=ROUND_HALF_UP)
    gbp = (Decimal("40.00") * Decimal("1.271850")).quantize(CENT, rounding=ROUND_HALF_UP)
    if eur != Decimal("54.22"):
        raise AssertionError(eur)
    if eur_refund != Decimal("21.69"):
        raise AssertionError(eur_refund)
    if gbp != Decimal("50.87"):
        raise AssertionError(gbp)


def _activities() -> tuple[PayoutSpec, ...]:
    # Card fees below are the Stripe fee column. Where 2.9% + 0.30 lands on an
    # exact cent, that is the fee used. FX fees are the settled USD fee, not a
    # recomputation of the presentment amount.
    return (
        PayoutSpec(
            id="po_1Dec15Std",
            arrival_date="2025-12-15",
            created="2025-12-15T02:00:00Z",
            method="standard",
            description="Standard payout",
            automatic="true",
            activities=(
                Activity(
                    id="txn_ch_100",
                    kind="charge",
                    created="2025-12-02T15:04:11Z",
                    amount=money("100.00"),
                    fee=money("3.20"),
                    description="Visa charge",
                    available_on="2025-12-04",
                    source="ch_100",
                    charge_id="ch_100",
                    customer_id="cus_acme",
                    payment_intent_id="pi_100",
                ),
                Activity(
                    id="txn_ch_250",
                    kind="charge",
                    created="2025-12-03T16:11:02Z",
                    amount=money("250.00"),
                    fee=money("7.55"),
                    description="Visa charge later refunded in full",
                    available_on="2025-12-05",
                    source="ch_250",
                    charge_id="ch_250",
                    customer_id="cus_acme",
                    payment_intent_id="pi_250",
                ),
                Activity(
                    id="txn_re_full_250",
                    kind="refund",
                    created="2025-12-05T18:22:40Z",
                    amount=money("-250.00"),
                    fee=money("-7.55"),
                    description="Full refund of card charge, processing fee returned",
                    available_on="2025-12-05",
                    source="re_250",
                    charge_id="ch_250",
                    customer_id="cus_acme",
                ),
                Activity(
                    id="txn_ch_80",
                    kind="charge",
                    created="2025-12-06T13:01:09Z",
                    amount=money("80.00"),
                    fee=money("2.62"),
                    description="Mastercard charge later partially refunded",
                    available_on="2025-12-08",
                    source="ch_80",
                    charge_id="ch_80",
                    customer_id="cus_northwind",
                    payment_intent_id="pi_80",
                ),
                Activity(
                    id="txn_re_partial_30",
                    kind="refund",
                    created="2025-12-07T19:44:18Z",
                    amount=money("-30.00"),
                    fee=ZERO,
                    description="Partial refund, processing fee not returned",
                    available_on="2025-12-07",
                    source="re_80",
                    charge_id="ch_80",
                    customer_id="cus_northwind",
                ),
                Activity(
                    id="txn_ch_eur_50",
                    kind="charge",
                    created="2025-12-08T09:17:33Z",
                    amount=money("54.21"),
                    fee=money("1.87"),
                    description="Card charge presentment EUR 50.00, settled in USD",
                    presentment=money("50.00"),
                    presentment_currency="eur",
                    exchange_rate="1.084320",
                    available_on="2025-12-10",
                    source="ch_eur_50",
                    charge_id="ch_eur_50",
                    customer_id="cus_eu_berlin",
                    payment_intent_id="pi_eur_50",
                ),
                Activity(
                    id="txn_ch_75",
                    kind="charge",
                    created="2025-12-10T11:05:47Z",
                    amount=money("75.00"),
                    fee=money("2.48"),
                    description="Visa charge later disputed",
                    available_on="2025-12-12",
                    source="ch_75",
                    charge_id="ch_75",
                    customer_id="cus_acme",
                    payment_intent_id="pi_75",
                ),
            ),
        ),
        PayoutSpec(
            id="po_2Jan02Std",
            arrival_date="2026-01-02",
            created="2026-01-02T02:00:00Z",
            method="standard",
            description="Standard payout crossing month end",
            automatic="true",
            activities=(
                Activity(
                    id="txn_dispute_75",
                    kind="dispute",
                    created="2025-12-20T10:00:00Z",
                    amount=money("-75.00"),
                    fee=ZERO,
                    description="Dispute withdrawal for charge ch_75",
                    available_on="2025-12-20",
                    source="du_75",
                    charge_id="ch_75",
                    customer_id="cus_acme",
                ),
                Activity(
                    id="txn_dispute_fee_15",
                    kind="dispute_fee",
                    created="2025-12-20T10:00:01Z",
                    amount=money("-15.00"),
                    fee=ZERO,
                    description="Dispute fee",
                    available_on="2025-12-20",
                    source="du_75",
                    charge_id="ch_75",
                    customer_id="cus_acme",
                ),
                Activity(
                    id="txn_ch_dec30",
                    kind="charge",
                    created="2025-12-30T14:12:00Z",
                    amount=money("120.00"),
                    fee=money("3.78"),
                    description="Visa charge created 2025-12-30, paid out 2026-01-02",
                    available_on="2026-01-01",
                    source="ch_dec30",
                    charge_id="ch_dec30",
                    customer_id="cus_northwind",
                    payment_intent_id="pi_dec30",
                ),
                Activity(
                    id="txn_ch_dec31",
                    kind="charge",
                    created="2025-12-31T16:05:00Z",
                    amount=money("500.00"),
                    fee=money("14.80"),
                    description="Visa charge created 2025-12-31, paid out 2026-01-02",
                    available_on="2026-01-02",
                    source="ch_dec31",
                    charge_id="ch_dec31",
                    customer_id="cus_acme",
                    payment_intent_id="pi_dec31",
                ),
                Activity(
                    id="txn_ch_jan1",
                    kind="charge",
                    created="2026-01-01T15:30:00Z",
                    amount=money("200.00"),
                    fee=money("6.10"),
                    description="Visa charge created 2026-01-01, T+1 availability, paid 2026-01-02",
                    available_on="2026-01-02",
                    source="ch_jan1",
                    charge_id="ch_jan1",
                    customer_id="cus_acme",
                    payment_intent_id="pi_jan1",
                ),
                Activity(
                    id="txn_re_jan1_20",
                    kind="refund",
                    created="2026-01-01T17:45:00Z",
                    amount=money("-20.00"),
                    fee=ZERO,
                    description="Partial refund of December charge, processing fee not returned",
                    available_on="2026-01-01",
                    source="re_dec30",
                    charge_id="ch_dec30",
                    customer_id="cus_northwind",
                ),
            ),
        ),
        PayoutSpec(
            id="po_3Jan16Std",
            arrival_date="2026-01-16",
            created="2026-01-16T02:00:00Z",
            method="standard",
            description="Standard payout with FX, dispute win, and refund",
            automatic="true",
            activities=(
                Activity(
                    id="txn_ch_jan8",
                    kind="charge",
                    created="2026-01-08T12:06:00Z",
                    amount=money("150.00"),
                    fee=money("4.65"),
                    description="Visa charge",
                    available_on="2026-01-10",
                    source="ch_jan8",
                    charge_id="ch_jan8",
                    customer_id="cus_northwind",
                    payment_intent_id="pi_jan8",
                ),
                Activity(
                    id="txn_ch_gbp_40",
                    kind="charge",
                    created="2026-01-09T08:41:12Z",
                    amount=money("50.88"),
                    fee=money("1.78"),
                    description="Card charge presentment GBP 40.00, settled in USD",
                    presentment=money("40.00"),
                    presentment_currency="gbp",
                    exchange_rate="1.271850",
                    available_on="2026-01-12",
                    source="ch_gbp_40",
                    charge_id="ch_gbp_40",
                    customer_id="cus_gb_london",
                    payment_intent_id="pi_gbp_40",
                ),
                Activity(
                    id="txn_dispute_rev_75",
                    kind="dispute_reversal",
                    created="2026-01-10T09:30:00Z",
                    amount=money("75.00"),
                    fee=ZERO,
                    description="Dispute won, principal returned, dispute fee not returned",
                    available_on="2026-01-10",
                    source="du_75",
                    charge_id="ch_75",
                    customer_id="cus_acme",
                ),
                Activity(
                    id="txn_re_eur_20",
                    kind="refund",
                    created="2026-01-12T13:15:00Z",
                    amount=money("-21.68"),
                    fee=ZERO,
                    description="Partial refund presentment EUR 20.00, processing fee not returned",
                    presentment=money("-20.00"),
                    presentment_currency="eur",
                    exchange_rate="1.084320",
                    available_on="2026-01-12",
                    source="re_eur_20",
                    charge_id="ch_eur_50",
                    customer_id="cus_eu_berlin",
                ),
            ),
        ),
        PayoutSpec(
            id="po_4Jan20Neg",
            arrival_date="2026-01-20",
            created="2026-01-20T02:00:00Z",
            method="standard",
            description="Negative payout: refunds and reserve exceeded charges",
            automatic="true",
            activities=(
                Activity(
                    id="txn_ch_40",
                    kind="charge",
                    created="2026-01-18T11:00:00Z",
                    amount=money("40.00"),
                    fee=money("1.46"),
                    description="Small Visa charge",
                    available_on="2026-01-20",
                    source="ch_40",
                    charge_id="ch_40",
                    customer_id="cus_northwind",
                    payment_intent_id="pi_40",
                ),
                Activity(
                    id="txn_re_full_500",
                    kind="refund",
                    created="2026-01-18T11:20:00Z",
                    amount=money("-500.00"),
                    fee=ZERO,
                    description="Full refund of 2025-12-31 charge, processing fee not returned",
                    available_on="2026-01-18",
                    source="re_dec31",
                    charge_id="ch_dec31",
                    customer_id="cus_acme",
                ),
                Activity(
                    id="txn_reserve_25",
                    kind="reserve",
                    created="2026-01-18T11:25:00Z",
                    amount=money("-25.00"),
                    fee=ZERO,
                    description="Reserve hold",
                    available_on="2026-01-18",
                    source="rs_25",
                    customer_id="cus_acme",
                ),
            ),
        ),
        PayoutSpec(
            id="po_5Jan22Inst",
            arrival_date="2026-01-22",
            created="2026-01-22T02:00:00Z",
            method="instant",
            description="Instant payout",
            automatic="false",
            activities=(
                Activity(
                    id="txn_ch_instant_100",
                    kind="charge",
                    created="2026-01-21T18:04:00Z",
                    amount=money("100.00"),
                    fee=money("3.20"),
                    description="Visa charge paid by instant payout",
                    available_on="2026-01-22",
                    source="ch_instant_100",
                    charge_id="ch_instant_100",
                    customer_id="cus_acme",
                    payment_intent_id="pi_instant_100",
                ),
                Activity(
                    id="txn_instant_fee",
                    kind="instant_fee",
                    created="2026-01-22T01:50:00Z",
                    amount=money("-1.00"),
                    fee=ZERO,
                    description="Instant payout fee",
                    available_on="2026-01-22",
                    source="po_5Jan22Inst",
                ),
            ),
        ),
    )


def _pending() -> tuple[Activity, ...]:
    # Still status=pending, so no payout has swept them. Availability is in
    # February, after the last payout in this extract. December's pending
    # charge therefore stays in Stripe Clearing across month-end.
    return (
        Activity(
            id="txn_pend_dec31",
            kind="charge",
            created="2025-12-31T21:40:00Z",
            amount=money("90.00"),
            fee=money("2.91"),
            description="Charge created 2025-12-31, held in review, not yet available for payout",
            available_on="2026-02-01",
            status="pending",
            source="ch_pend_dec31",
            charge_id="ch_pend_dec31",
            customer_id="cus_northwind",
            payment_intent_id="pi_pend_dec31",
        ),
        Activity(
            id="txn_pend_jan15",
            kind="charge",
            created="2026-01-15T19:12:00Z",
            amount=money("55.00"),
            fee=money("1.90"),
            description="Charge created 2026-01-15, not yet available for payout",
            available_on="2026-02-01",
            status="pending",
            source="ch_pend_jan15",
            charge_id="ch_pend_jan15",
            customer_id="cus_acme",
            payment_intent_id="pi_pend_jan15",
        ),
    )


def _bt_row(activity: Activity, payout_id: str) -> dict[str, str]:
    bt_type, category = KIND_TO_TYPE[activity.kind]
    if activity.presentment is None:
        presentment_amount = "" if activity.kind == "payout" else minor_units(activity.amount)
        presentment_currency = "" if activity.kind == "payout" else "usd"
    else:
        presentment_amount = minor_units(activity.presentment)
        presentment_currency = activity.presentment_currency or ""
    return {
        "id": activity.id,
        "type": bt_type,
        "source": activity.source,
        "amount": minor_units(activity.amount),
        "fee": minor_units(activity.fee),
        "net": minor_units(activity.net),
        "currency": "usd",
        "exchange_rate": activity.exchange_rate or "",
        "reporting_category": category,
        "automatic_payout_id": payout_id,
        "available_on": activity.available_on,
        "created": activity.created,
        "description": activity.description,
        "customer_facing_amount": presentment_amount,
        "customer_facing_currency": presentment_currency,
        "customer_id": activity.customer_id,
        "charge_id": activity.charge_id,
        "payment_intent_id": activity.payment_intent_id,
        "status": activity.status,
    }


def build_tables() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return balance-transaction rows and payout rows in minor units."""
    _fx_checks()
    payouts = _activities()
    banks = {spec.id: spec.bank_deposit for spec in payouts}
    if banks != EXPECTED_BANK:
        raise AssertionError(f"Payout anchors drifted: {banks}")

    balance_rows: list[dict[str, str]] = []
    payout_rows: list[dict[str, str]] = []
    for spec in payouts:
        for activity in spec.activities:
            balance_rows.append(_bt_row(activity, spec.id))
        payout_bt_amount = (-spec.bank_deposit).quantize(CENT)
        balance_rows.append(
            _bt_row(
                Activity(
                    id=f"txn_{spec.id}",
                    kind="payout",
                    created=spec.created,
                    amount=payout_bt_amount,
                    fee=ZERO,
                    description=spec.description,
                    available_on=spec.arrival_date,
                    source=spec.id,
                    status="available",
                ),
                spec.id,
            )
        )
        payout_rows.append(
            {
                "id": spec.id,
                "amount": minor_units(spec.bank_deposit),
                "currency": "usd",
                "arrival_date": spec.arrival_date,
                "created": spec.created,
                "status": "paid",
                "type": "bank_account",
                "method": spec.method,
                "balance_transaction_id": f"txn_{spec.id}",
                "description": spec.description,
                "statement_descriptor": "REVREC SAMPLE",
                "destination": "ba_operating_sample",
                "automatic": spec.automatic,
            }
        )

    for activity in _pending():
        balance_rows.append(_bt_row(activity, ""))

    balance_rows.sort(key=lambda row: (row["created"], row["id"]))
    payout_rows.sort(key=lambda row: (row["arrival_date"], row["id"]))
    return balance_rows, payout_rows


def write_csv(path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in columns})


def main() -> None:
    balance_rows, payout_rows = build_tables()
    sample_dir = ROOT / "sample_data"
    write_csv(sample_dir / "balance_transactions.csv", BALANCE_TRANSACTION_COLUMNS, balance_rows)
    write_csv(sample_dir / "payouts.csv", PAYOUT_COLUMNS, payout_rows)
    print(f"Wrote {len(balance_rows)} balance transactions and {len(payout_rows)} payouts.")


if __name__ == "__main__":
    main()
