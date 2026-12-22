-- Normalize Stripe balance transactions into settlement-currency DECIMAL(18, 2)
-- amounts and accounting buckets.
--
-- Inputs:
--   raw_balance_transactions  all columns VARCHAR, loaded by run.py
--   run_settings              amount_unit is 'cents' or 'decimal'
--
-- Identity for every non-payout row:
--   gross_charges + refunds + disputes + dispute_fees + processing_fees
--   + fx_gain_loss + reserve_holds + other_adjustments
--   = line_net
--   = amount_dollars - fee_dollars
--
-- Money rules:
--   * cents mode stores integer minor units, matching the Stripe API and Sigma.
--     Conversion multiplies by DECIMAL 0.01. It does not divide by 100, because
--     DuckDB decimal division widens to DOUBLE and would reintroduce float drift.
--   * decimal mode casts the text straight to DECIMAL(18, 2).
--   * Foreign-currency presentment is converted with ROUND(presentment * rate, 2),
--     half away from zero. The penny between that rounded amount and the settled
--     amount is fx_gain_loss, not revenue and not a fee.
--
-- Bucket rules, first match wins:
--   payout                         excluded from P&L buckets (the bank line is booked
--                                  from payouts.csv, not from this row)
--   reporting_category dispute or
--     dispute_reversal             principal in disputes; fee column is a dispute fee
--   dispute fee row                description contains "dispute fee", or category
--                                  dispute_fee, and the row is not itself a dispute
--   reserve                        balance-sheet hold, not an expense
--   refund                         economic amount in refunds; fee column in processing fees
--   charge                         economic amount in gross charges; fee column in fees
--   stripe fee                     whole net in processing fees (instant payout fee)
--   anything else                  whole net in other adjustments

CREATE OR REPLACE MACRO minor_to_money(raw_value, amount_unit) AS (
    CASE
        WHEN raw_value IS NULL OR length(trim(CAST(raw_value AS VARCHAR))) = 0 THEN NULL
        WHEN amount_unit = 'decimal' THEN
            CAST(replace(trim(CAST(raw_value AS VARCHAR)), ',', '') AS DECIMAL(18, 2))
        ELSE
            CAST(
                CAST(replace(trim(CAST(raw_value AS VARCHAR)), ',', '') AS DECIMAL(38, 0))
                * CAST('0.01' AS DECIMAL(10, 2))
                AS DECIMAL(18, 2)
            )
    END
);

CREATE OR REPLACE VIEW stg_stripe_balance_transactions AS
WITH raw AS (
    SELECT
        NULLIF(trim(id), '') AS id,
        lower(NULLIF(trim("type"), '')) AS bt_type,
        NULLIF(trim(source), '') AS source,
        NULLIF(trim(charge_id), '') AS charge_id,
        NULLIF(trim(customer_id), '') AS customer_id,
        NULLIF(trim(payment_intent_id), '') AS payment_intent_id,
        NULLIF(trim(description), '') AS description,
        lower(NULLIF(trim(currency), '')) AS currency,
        lower(NULLIF(trim(customer_facing_currency), '')) AS presentment_currency,
        NULLIF(trim(exchange_rate), '') AS exchange_rate_raw,
        lower(NULLIF(trim(reporting_category), '')) AS reporting_category,
        NULLIF(trim(automatic_payout_id), '') AS automatic_payout_id,
        lower(NULLIF(trim(status), '')) AS status,
        NULLIF(trim(created), '') AS created_raw,
        NULLIF(trim(available_on), '') AS available_on_raw,
        minor_to_money(amount, (SELECT amount_unit FROM run_settings)) AS amount_dollars,
        minor_to_money(fee, (SELECT amount_unit FROM run_settings)) AS fee_dollars,
        minor_to_money(net, (SELECT amount_unit FROM run_settings)) AS reported_net,
        minor_to_money(
            customer_facing_amount,
            (SELECT amount_unit FROM run_settings)
        ) AS presentment_dollars
    FROM raw_balance_transactions
),
typed AS (
    SELECT
        raw.*,
        CASE
            WHEN exchange_rate_raw IS NULL THEN NULL
            ELSE CAST(exchange_rate_raw AS DECIMAL(18, 8))
        END AS exchange_rate,
        CAST(CAST(created_raw AS TIMESTAMP) AS DATE) AS created_date,
        CAST(created_raw AS TIMESTAMP) AS created_at,
        CASE
            WHEN available_on_raw IS NULL THEN NULL
            ELSE CAST(CAST(available_on_raw AS TIMESTAMP) AS DATE)
        END AS available_on_date,
        CAST(amount_dollars - fee_dollars AS DECIMAL(18, 2)) AS line_net
    FROM raw
),
classified AS (
    SELECT
        typed.*,
        CASE
            WHEN bt_type = 'payout' OR reporting_category = 'payout' THEN 'payout'
            WHEN reporting_category IN ('dispute', 'dispute_reversal') THEN 'dispute'
            WHEN reporting_category = 'dispute_fee'
                OR (
                    bt_type IN ('stripe_fee', 'adjustment', 'stripe_fee_refund')
                    AND lower(COALESCE(description, '')) LIKE '%dispute fee%'
                )
                OR (
                    reporting_category IN ('fee', 'other_adjustment')
                    AND lower(COALESCE(description, '')) LIKE '%dispute fee%'
                )
                THEN 'dispute_fee'
            WHEN bt_type = 'reserve_transaction'
                OR reporting_category IN ('risk_reserved_funds', 'reserve')
                THEN 'reserve'
            WHEN bt_type IN ('refund', 'refund_failure', 'payment_refund')
                OR reporting_category IN ('refund', 'refund_failure', 'partial_capture_reversal')
                THEN 'refund'
            WHEN bt_type IN ('charge', 'payment')
                OR reporting_category = 'charge'
                THEN 'charge'
            WHEN bt_type IN ('stripe_fee', 'stripe_fee_refund')
                OR reporting_category = 'fee'
                THEN 'processing_fee'
            ELSE 'other'
        END AS row_kind
    FROM typed
),
economic AS (
    SELECT
        classified.*,
        (
            row_kind IN ('charge', 'refund', 'dispute')
            AND presentment_currency IS NOT NULL
            AND currency IS NOT NULL
            AND presentment_currency <> currency
            AND exchange_rate IS NOT NULL
            AND presentment_dollars IS NOT NULL
        ) AS is_foreign,
        (
            row_kind IN ('charge', 'refund', 'dispute')
            AND presentment_currency IS NOT NULL
            AND currency IS NOT NULL
            AND presentment_currency <> currency
            AND (exchange_rate IS NULL OR presentment_dollars IS NULL)
        ) AS fx_rate_missing,
        CASE
            WHEN row_kind IN ('charge', 'refund', 'dispute')
                AND presentment_currency IS NOT NULL
                AND currency IS NOT NULL
                AND presentment_currency <> currency
                AND exchange_rate IS NOT NULL
                AND presentment_dollars IS NOT NULL
                THEN CAST(ROUND(presentment_dollars * exchange_rate, 2) AS DECIMAL(18, 2))
            ELSE amount_dollars
        END AS economic_amount
    FROM classified
),
bucketed AS (
    SELECT
        economic.*,
        CAST(
            CASE
                WHEN is_foreign THEN amount_dollars - economic_amount
                ELSE 0
            END AS DECIMAL(18, 2)
        ) AS fx_delta,
        (row_kind = 'payout') AS is_payout
    FROM economic
)
SELECT
    id,
    bt_type AS type,
    source,
    charge_id,
    customer_id,
    payment_intent_id,
    description,
    currency,
    presentment_currency AS customer_facing_currency,
    exchange_rate,
    reporting_category,
    row_kind,
    status,
    automatic_payout_id,
    created_at,
    created_date,
    available_on_date,
    is_payout,
    is_foreign,
    fx_rate_missing,
    amount_dollars,
    fee_dollars,
    reported_net,
    line_net,
    CAST(
        CASE
            WHEN reported_net IS NULL OR line_net IS NULL THEN COALESCE(line_net, 0)
            ELSE line_net - reported_net
        END AS DECIMAL(18, 2)
    ) AS net_break,
    presentment_dollars,
    economic_amount,
    fx_delta,
    CAST(CASE WHEN row_kind = 'charge' THEN economic_amount ELSE 0 END AS DECIMAL(18, 2))
        AS gross_charges,
    CAST(CASE WHEN row_kind = 'refund' THEN economic_amount ELSE 0 END AS DECIMAL(18, 2))
        AS refunds,
    CAST(CASE WHEN row_kind = 'dispute' THEN economic_amount ELSE 0 END AS DECIMAL(18, 2))
        AS disputes,
    CAST(
        CASE
            WHEN row_kind = 'dispute_fee' THEN amount_dollars - fee_dollars
            WHEN row_kind = 'dispute' THEN -fee_dollars
            ELSE 0
        END AS DECIMAL(18, 2)
    ) AS dispute_fees,
    CAST(
        CASE
            WHEN row_kind IN ('charge', 'refund', 'reserve') THEN -fee_dollars
            WHEN row_kind = 'processing_fee' THEN amount_dollars - fee_dollars
            ELSE 0
        END AS DECIMAL(18, 2)
    ) AS processing_fees,
    CAST(
        CASE
            WHEN row_kind IN ('charge', 'refund', 'dispute') THEN fx_delta
            ELSE 0
        END AS DECIMAL(18, 2)
    ) AS fx_gain_loss,
    CAST(CASE WHEN row_kind = 'reserve' THEN amount_dollars ELSE 0 END AS DECIMAL(18, 2))
        AS reserve_holds,
    CAST(
        CASE
            WHEN row_kind = 'other' THEN amount_dollars - fee_dollars
            ELSE 0
        END AS DECIMAL(18, 2)
    ) AS other_adjustments,
    CAST(
        CASE WHEN row_kind = 'charge' THEN economic_amount ELSE 0 END
        + CASE WHEN row_kind = 'refund' THEN economic_amount ELSE 0 END
        + CASE WHEN row_kind = 'dispute' THEN economic_amount ELSE 0 END
        + CASE
            WHEN row_kind = 'dispute_fee' THEN amount_dollars - fee_dollars
            WHEN row_kind = 'dispute' THEN -fee_dollars
            ELSE 0
          END
        + CASE
            WHEN row_kind IN ('charge', 'refund', 'reserve') THEN -fee_dollars
            WHEN row_kind = 'processing_fee' THEN amount_dollars - fee_dollars
            ELSE 0
          END
        + CASE
            WHEN row_kind IN ('charge', 'refund', 'dispute') THEN fx_delta
            ELSE 0
          END
        + CASE WHEN row_kind = 'reserve' THEN amount_dollars ELSE 0 END
        + CASE WHEN row_kind = 'other' THEN amount_dollars - fee_dollars ELSE 0 END
        AS DECIMAL(18, 2)
    ) AS signed_components_total,
    CAST(
        CASE
            WHEN row_kind = 'payout' THEN 0
            ELSE (
                CASE WHEN row_kind = 'charge' THEN economic_amount ELSE 0 END
                + CASE WHEN row_kind = 'refund' THEN economic_amount ELSE 0 END
                + CASE WHEN row_kind = 'dispute' THEN economic_amount ELSE 0 END
                + CASE
                    WHEN row_kind = 'dispute_fee' THEN amount_dollars - fee_dollars
                    WHEN row_kind = 'dispute' THEN -fee_dollars
                    ELSE 0
                  END
                + CASE
                    WHEN row_kind IN ('charge', 'refund', 'reserve') THEN -fee_dollars
                    WHEN row_kind = 'processing_fee' THEN amount_dollars - fee_dollars
                    ELSE 0
                  END
                + CASE
                    WHEN row_kind IN ('charge', 'refund', 'dispute') THEN fx_delta
                    ELSE 0
                  END
                + CASE WHEN row_kind = 'reserve' THEN amount_dollars ELSE 0 END
                + CASE WHEN row_kind = 'other' THEN amount_dollars - fee_dollars ELSE 0 END
            ) - line_net
        END AS DECIMAL(18, 2)
    ) AS bucket_break
FROM bucketed;

CREATE OR REPLACE VIEW data_quality_breaks AS
SELECT id, 'reported_net' AS break_type, net_break AS break_amount
FROM stg_stripe_balance_transactions
WHERE net_break <> CAST(0 AS DECIMAL(18, 2))
   OR id IS NULL
   OR line_net IS NULL
UNION ALL
SELECT id, 'buckets' AS break_type, bucket_break AS break_amount
FROM stg_stripe_balance_transactions
WHERE NOT is_payout
  AND bucket_break <> CAST(0 AS DECIMAL(18, 2))
UNION ALL
SELECT id, 'fx_rate_missing' AS break_type, CAST(0 AS DECIMAL(18, 2)) AS break_amount
FROM stg_stripe_balance_transactions
WHERE fx_rate_missing;
