-- Stage Stripe invoice and credit note line items for the ASC 606 waterfall.
--
-- Inputs:
--   raw_invoice_lines      all columns VARCHAR, loaded by run.py revrec
--   run_settings           amount_unit is 'cents' or 'decimal'
--   revrec_coa_mapping     account labels for the 606 journals
--
-- One row per invoice line or credit note line:
--   subscription, proration_charge   positive amounts (billings)
--   proration_credit, credit_note    negative amounts (credits)
--
-- period_start and period_end are the first and last service day, both
-- inclusive. A Stripe export whose period end is exclusive should subtract
-- one day before loading.
--
-- Money rules match sql/01_stg_stripe_balance_transactions.sql: cents mode
-- multiplies integer minor units by DECIMAL 0.01, decimal mode casts text.

CREATE OR REPLACE MACRO revrec_minor_to_money(raw_value, amount_unit) AS (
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

-- Parse an ISO date or an ISO timestamp. Returns NULL when the text is not a date.
CREATE OR REPLACE MACRO revrec_parse_date(raw_value) AS (
    COALESCE(
        TRY_CAST(NULLIF(trim(CAST(raw_value AS VARCHAR)), '') AS DATE),
        CAST(TRY_CAST(NULLIF(trim(CAST(raw_value AS VARCHAR)), '') AS TIMESTAMP) AS DATE)
    )
);

CREATE OR REPLACE VIEW stg_revrec_lines AS
WITH raw AS (
    SELECT
        NULLIF(trim(invoice_line_id), '') AS line_id,
        NULLIF(trim(invoice_id), '') AS invoice_id,
        NULLIF(trim(subscription_id), '') AS subscription_id,
        NULLIF(trim(customer_id), '') AS customer_id,
        CASE
            -- A bare 'proration' takes its side from the sign of the amount.
            WHEN lower(trim(line_type)) = 'proration'
                 AND revrec_minor_to_money(amount, (SELECT amount_unit FROM run_settings)) < 0
                THEN 'proration_credit'
            WHEN lower(trim(line_type)) = 'proration'
                 AND revrec_minor_to_money(amount, (SELECT amount_unit FROM run_settings)) > 0
                THEN 'proration_charge'
            ELSE lower(NULLIF(trim(line_type), ''))
        END AS line_type,
        lower(NULLIF(trim(line_type), '')) AS line_type_raw,
        lower(NULLIF(trim(plan_interval), '')) AS plan_interval,
        NULLIF(trim(description), '') AS description,
        NULLIF(trim(invoice_date), '') AS invoice_date_raw,
        NULLIF(trim(period_start), '') AS period_start_raw,
        NULLIF(trim(period_end), '') AS period_end_raw,
        revrec_minor_to_money(amount, (SELECT amount_unit FROM run_settings)) AS amount,
        lower(NULLIF(trim(currency), '')) AS currency,
        NULLIF(trim(related_line_id), '') AS related_line_id
    FROM raw_invoice_lines
)
SELECT
    line_id,
    invoice_id,
    subscription_id,
    customer_id,
    line_type,
    line_type_raw,
    plan_interval,
    description,
    revrec_parse_date(invoice_date_raw) AS invoice_date,
    revrec_parse_date(period_start_raw) AS period_start,
    revrec_parse_date(period_end_raw) AS period_end,
    amount,
    currency,
    related_line_id,
    CASE
        WHEN line_type IN ('subscription', 'proration_charge') THEN 'billing'
        WHEN line_type = 'one_time' AND amount > 0 THEN 'billing'
        WHEN line_type = 'one_time' AND amount < 0 THEN 'credit'
        WHEN line_type IN ('proration_credit', 'credit_note') THEN 'credit'
        ELSE 'unknown'
    END AS line_kind,
    CAST(date_diff('day', revrec_parse_date(period_start_raw), revrec_parse_date(period_end_raw)) + 1 AS BIGINT)
        AS service_days
FROM raw;

-- Input problems that stop the waterfall from being meaningful. The runner
-- reports each one and exits 1.
--
-- Currency: amounts are summed in the settlement currency only. A line in
-- another currency is excluded from revrec_valid_lines, so it never enters
-- the schedule, the roll-forward, or the journals. It is listed as a
-- currency_mismatch and the run exits 1. A blank currency is treated as the
-- settlement currency.
--
-- line_type 'proration' maps to proration_credit when the amount is negative
-- and proration_charge when it is positive.
--
-- line_type 'one_time' (onboarding, setup, or other one-time charges) is a
-- billing when positive and a credit when negative. It is recognized daily
-- straight-line over its service period. A one-day period
-- (period_start = period_end) is recognized 100% on that day, or on the
-- invoice date when the invoice comes later.
CREATE OR REPLACE VIEW revrec_input_breaks AS
SELECT line_id, 'duplicate_line_id' AS break_type
FROM stg_revrec_lines
WHERE line_id IS NOT NULL
GROUP BY line_id
HAVING COUNT(*) > 1
UNION ALL
SELECT line_id, 'missing_line_id'
FROM stg_revrec_lines
WHERE line_id IS NULL
UNION ALL
SELECT line_id, 'unknown_line_type'
FROM stg_revrec_lines
WHERE line_kind = 'unknown'
UNION ALL
SELECT line_id, 'bad_date'
FROM stg_revrec_lines
WHERE invoice_date IS NULL OR period_start IS NULL OR period_end IS NULL
UNION ALL
SELECT line_id, 'period_end_before_start'
FROM stg_revrec_lines
WHERE period_end < period_start
UNION ALL
SELECT line_id, 'missing_or_zero_amount'
FROM stg_revrec_lines
WHERE amount IS NULL OR amount = CAST(0 AS DECIMAL(18, 2))
UNION ALL
SELECT line_id, 'billing_not_positive'
FROM stg_revrec_lines
WHERE line_kind = 'billing' AND amount < CAST(0 AS DECIMAL(18, 2))
UNION ALL
SELECT line_id, 'credit_not_negative'
FROM stg_revrec_lines
WHERE line_kind = 'credit' AND amount > CAST(0 AS DECIMAL(18, 2))
UNION ALL
SELECT line_id, 'currency_mismatch'
FROM stg_revrec_lines
WHERE currency IS NOT NULL
  AND currency <> (SELECT settlement_currency FROM run_settings);
