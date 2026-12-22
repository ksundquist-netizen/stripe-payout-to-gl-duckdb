"""Canonical CSV columns and the header aliases accepted from Stripe exports.

Stripe API and Sigma files use snake_case. Dashboard exports sometimes rename
the same fields. The loader maps aliases onto one schema so the SQL stays
stable.
"""

from __future__ import annotations

BALANCE_TRANSACTION_COLUMNS: tuple[str, ...] = (
    "id",
    "type",
    "source",
    "amount",
    "fee",
    "net",
    "currency",
    "exchange_rate",
    "reporting_category",
    "automatic_payout_id",
    "available_on",
    "created",
    "description",
    "customer_facing_amount",
    "customer_facing_currency",
    "customer_id",
    "charge_id",
    "payment_intent_id",
    "status",
)

# Amount, fee, net, currency, and created are enough to tie a row out.
# reporting_category and type together drive the accounting bucket.
BALANCE_TRANSACTION_REQUIRED: tuple[str, ...] = (
    "id",
    "type",
    "amount",
    "fee",
    "net",
    "currency",
    "created",
)

BALANCE_TRANSACTION_ALIASES: dict[str, tuple[str, ...]] = {
    "id": ("id", "balance_transaction_id"),
    "type": ("type",),
    "source": ("source", "source_id"),
    "amount": ("amount", "gross"),
    "fee": ("fee",),
    "net": ("net",),
    "currency": ("currency",),
    "exchange_rate": ("exchange_rate",),
    "reporting_category": ("reporting_category",),
    "automatic_payout_id": ("automatic_payout_id", "payout_id"),
    "available_on": ("available_on", "available_on_utc"),
    "created": ("created", "created_utc", "created_at"),
    "description": ("description",),
    "customer_facing_amount": ("customer_facing_amount",),
    "customer_facing_currency": ("customer_facing_currency",),
    "customer_id": ("customer_id",),
    "charge_id": ("charge_id",),
    "payment_intent_id": ("payment_intent_id",),
    "status": ("status",),
}

PAYOUT_COLUMNS: tuple[str, ...] = (
    "id",
    "amount",
    "currency",
    "arrival_date",
    "created",
    "status",
    "type",
    "method",
    "balance_transaction_id",
    "description",
    "statement_descriptor",
    "destination",
    "automatic",
)

PAYOUT_REQUIRED: tuple[str, ...] = ("id", "amount", "arrival_date")

PAYOUT_ALIASES: dict[str, tuple[str, ...]] = {
    "id": ("id", "payout_id"),
    "amount": ("amount",),
    "currency": ("currency",),
    "arrival_date": ("arrival_date", "arrival_date_utc"),
    "created": ("created", "created_utc"),
    "status": ("status",),
    "type": ("type",),
    "method": ("method",),
    "balance_transaction_id": ("balance_transaction_id", "balance_transaction"),
    "description": ("description",),
    "statement_descriptor": ("statement_descriptor",),
    "destination": ("destination",),
    "automatic": ("automatic",),
}

COA_COLUMNS: tuple[str, ...] = (
    "bucket",
    "account_number",
    "account_name",
    "qbo_account_name",
    "netsuite_account",
)

COA_REQUIRED: tuple[str, ...] = ("bucket", "qbo_account_name", "netsuite_account")

COA_ALIASES: dict[str, tuple[str, ...]] = {column: (column,) for column in COA_COLUMNS}

# Buckets emitted by sql/01_stg_stripe_balance_transactions.sql and the
# balance-sheet lines added in sql/03_gl_journal_entries.sql.
ACCOUNTING_BUCKETS: tuple[str, ...] = (
    "gross_charges",
    "refunds",
    "disputes",
    "dispute_fees",
    "processing_fees",
    "fx_gain_loss",
    "reserve_holds",
    "other_adjustments",
    "payout_transfer",
    "stripe_clearing",
)
