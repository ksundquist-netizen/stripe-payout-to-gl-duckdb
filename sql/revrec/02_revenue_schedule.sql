-- Daily straight-line revenue schedule and the credit split.
--
-- Cumulative method, in whole cents, so each line sums exactly to its amount:
--   cumulative through service day k = round_half_away_from_zero(amount * k / service_days)
--   day k amount                      = cumulative(k) - cumulative(k - 1)
-- The rounding uses integer arithmetic only. No value passes through DOUBLE.
--
-- Recognition date of a service day:
--   positive line   later of the service day and the invoice date
--                   (days served before a late invoice are caught up on the invoice date)
--   negative line, service day on or after the credit date
--                   the service day (negative revenue over the unused days)
--   negative line, service day before the credit date
--                   the credit date (revenue already recognized is reversed on that date)
--
-- Credit split, on the credit date:
--   credit_to_revenue   portion for service days before the credit date. Reverses
--                       recognized revenue. Does not change deferred revenue.
--   credit_to_deferred  portion for service days on or after the credit date.
--                       Reduces deferred revenue. The negative daily amounts on
--                       those later days release the reduction back out of
--                       deferred revenue as the days pass.

CREATE OR REPLACE MACRO revrec_round_div(numerator, denominator) AS (
    CASE
        WHEN numerator < 0 THEN -(((-numerator) * 2 + denominator) // (denominator * 2))
        ELSE (numerator * 2 + denominator) // (denominator * 2)
    END
);

CREATE OR REPLACE VIEW revrec_valid_lines AS
SELECT *
FROM stg_revrec_lines
WHERE line_id IS NOT NULL
  AND line_kind IN ('billing', 'credit')
  AND invoice_date IS NOT NULL
  AND period_start IS NOT NULL
  AND period_end IS NOT NULL
  AND period_end >= period_start
  AND amount IS NOT NULL
  AND amount <> CAST(0 AS DECIMAL(18, 2))
  AND ((line_kind = 'billing' AND amount > 0) OR (line_kind = 'credit' AND amount < 0))
  -- Never sum a foreign-currency amount into settlement-currency totals.
  AND (currency IS NULL OR currency = (SELECT settlement_currency FROM run_settings));

-- Lines left out of the settlement-currency totals because of their currency.
CREATE OR REPLACE VIEW revrec_excluded_currency_lines AS
SELECT line_id, currency, amount
FROM stg_revrec_lines
WHERE currency IS NOT NULL
  AND currency <> (SELECT settlement_currency FROM run_settings);

CREATE OR REPLACE VIEW revrec_daily_schedule AS
WITH days AS (
    SELECT
        l.line_id,
        l.line_kind,
        l.invoice_date,
        l.period_start,
        l.service_days,
        CAST(l.amount * 100 AS BIGINT) AS amount_cents,
        CAST(date_diff('day', l.period_start, CAST(g.service_day AS DATE)) + 1 AS BIGINT) AS day_index,
        CAST(g.service_day AS DATE) AS service_day
    FROM revrec_valid_lines l,
    unnest(generate_series(l.period_start, l.period_end, INTERVAL 1 DAY)) AS g(service_day)
),
cumulative AS (
    SELECT
        days.*,
        revrec_round_div(amount_cents * day_index, service_days) AS cumulative_cents,
        revrec_round_div(amount_cents * (day_index - 1), service_days) AS prior_cumulative_cents
    FROM days
)
SELECT
    line_id,
    line_kind,
    service_day,
    day_index,
    service_days,
    CASE
        WHEN line_kind = 'billing' THEN greatest(service_day, invoice_date)
        WHEN service_day >= invoice_date THEN service_day
        ELSE invoice_date
    END AS recognition_date,
    CAST(
        CAST(cumulative_cents - prior_cumulative_cents AS DECIMAL(38, 0)) * CAST('0.01' AS DECIMAL(10, 2))
        AS DECIMAL(18, 2)
    ) AS recognized_amount,
    CASE
        WHEN line_kind = 'credit' AND service_day < invoice_date THEN 'past'
        WHEN line_kind = 'credit' THEN 'future'
        ELSE 'billing'
    END AS credit_portion
FROM cumulative;

-- Recognized revenue by line and month. recognition_month is the first day of the month.
CREATE OR REPLACE VIEW revrec_line_month_recognition AS
SELECT
    line_id,
    CAST(date_trunc('month', recognition_date) AS DATE) AS recognition_month,
    CAST(SUM(recognized_amount) AS DECIMAL(18, 2)) AS recognized_amount
FROM revrec_daily_schedule
GROUP BY line_id, CAST(date_trunc('month', recognition_date) AS DATE);

-- One row per credit line: how the credit splits between revenue and deferred revenue.
CREATE OR REPLACE VIEW revrec_credit_split AS
SELECT
    l.line_id,
    l.invoice_date AS credit_date,
    CAST(-l.amount AS DECIMAL(18, 2)) AS credit_amount,
    CAST(-COALESCE(SUM(s.recognized_amount) FILTER (WHERE s.credit_portion = 'past'), 0) AS DECIMAL(18, 2))
        AS credit_to_revenue,
    CAST(-COALESCE(SUM(s.recognized_amount) FILTER (WHERE s.credit_portion = 'future'), 0) AS DECIMAL(18, 2))
        AS credit_to_deferred
FROM revrec_valid_lines l
LEFT JOIN revrec_daily_schedule s ON s.line_id = l.line_id
WHERE l.line_kind = 'credit'
GROUP BY l.line_id, l.invoice_date, l.amount;
