-- Monthly ASC 606 deferred revenue roll-forward and waterfall.
--
-- Roll-forward identity, every month:
--   beginning_deferred_rev + billings - recognized_rev - credits_adjustments
--     = ending_deferred_rev
--
--   billings             positive invoice lines dated in the month
--   recognized_rev       revenue recognized in the month, net of negative
--                        recognition on credits and of revenue reversed by credits
--   credits_adjustments  full amount of credits dated in the month
--   ending_deferred_rev  net billed to date minus net recognized to date
--
-- A credit reverses revenue already recognized and reduces deferred revenue for
-- the days still to come. The reversed part lowers recognized_rev, so the full
-- credit is subtracted in credits_adjustments only once. See 02 for the split.
--
-- Deferred revenue here is contract liability net of any contract asset on the
-- same lines. It can be negative for a line billed after service started.

CREATE OR REPLACE VIEW revrec_months AS
WITH bounds AS (
    SELECT
        CAST(date_trunc('month', MIN(d)) AS DATE) AS first_month,
        CAST(date_trunc('month', MAX(d)) AS DATE) AS last_month
    FROM (
        SELECT invoice_date AS d FROM revrec_valid_lines
        UNION ALL
        SELECT recognition_date AS d FROM revrec_daily_schedule
    )
)
SELECT CAST(g.month_start AS DATE) AS month_start,
       last_day(CAST(g.month_start AS DATE)) AS month_end
FROM bounds,
unnest(generate_series(bounds.first_month, bounds.last_month, INTERVAL 1 MONTH)) AS g(month_start);

CREATE OR REPLACE VIEW revrec_month_activity AS
SELECT
    m.month_start,
    m.month_end,
    CAST(COALESCE((
        SELECT SUM(l.amount) FROM revrec_valid_lines l
        WHERE l.line_kind = 'billing'
          AND CAST(date_trunc('month', l.invoice_date) AS DATE) = m.month_start
    ), 0) AS DECIMAL(18, 2)) AS billings,
    CAST(COALESCE((
        SELECT SUM(s.recognized_amount) FROM revrec_daily_schedule s
        WHERE CAST(date_trunc('month', s.recognition_date) AS DATE) = m.month_start
    ), 0) AS DECIMAL(18, 2)) AS recognized_rev,
    CAST(COALESCE((
        SELECT SUM(c.credit_amount) FROM revrec_credit_split c
        WHERE CAST(date_trunc('month', c.credit_date) AS DATE) = m.month_start
    ), 0) AS DECIMAL(18, 2)) AS credits_adjustments,
    CAST(COALESCE((
        SELECT SUM(c.credit_to_revenue) FROM revrec_credit_split c
        WHERE CAST(date_trunc('month', c.credit_date) AS DATE) = m.month_start
    ), 0) AS DECIMAL(18, 2)) AS credit_to_revenue,
    CAST(COALESCE((
        SELECT SUM(c.credit_to_deferred) FROM revrec_credit_split c
        WHERE CAST(date_trunc('month', c.credit_date) AS DATE) = m.month_start
    ), 0) AS DECIMAL(18, 2)) AS credit_to_deferred
FROM revrec_months m;

CREATE OR REPLACE VIEW deferred_revenue_rollforward AS
WITH cumulative AS (
    SELECT
        a.*,
        CAST(SUM(billings - credits_adjustments) OVER w AS DECIMAL(18, 2)) AS net_billings_to_date,
        CAST(SUM(recognized_rev) OVER w AS DECIMAL(18, 2)) AS recognized_to_date
    FROM revrec_month_activity a
    WINDOW w AS (ORDER BY month_start ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
),
ending AS (
    SELECT
        c.*,
        CAST(net_billings_to_date - recognized_to_date AS DECIMAL(18, 2)) AS ending_deferred_rev
    FROM cumulative c
),
rolling AS (
    SELECT
        e.*,
        CAST(COALESCE(LAG(ending_deferred_rev) OVER (ORDER BY month_start), 0) AS DECIMAL(18, 2))
            AS beginning_deferred_rev
    FROM ending e
)
SELECT
    strftime(month_start, '%Y-%m') AS month,
    month_start,
    month_end,
    beginning_deferred_rev,
    billings,
    recognized_rev,
    credits_adjustments,
    ending_deferred_rev,
    CAST(
        beginning_deferred_rev + billings - recognized_rev - credits_adjustments - ending_deferred_rev
        AS DECIMAL(18, 2)
    ) AS variance,
    CASE
        WHEN beginning_deferred_rev + billings - recognized_rev - credits_adjustments = ending_deferred_rev
            THEN 'TIED'
        ELSE 'OUT_OF_BALANCE'
    END AS tie_status,
    CAST(billings - credits_adjustments AS DECIMAL(18, 2)) AS net_billings,
    net_billings_to_date,
    recognized_to_date,
    credit_to_revenue,
    credit_to_deferred
FROM rolling;

-- Waterfall by line: amount billed or credited, revenue recognized in each
-- month, and deferred revenue left on the line at the end of the schedule.
CREATE OR REPLACE VIEW deferred_revenue_waterfall_by_line AS
SELECT
    l.line_id,
    l.invoice_id,
    l.customer_id,
    l.subscription_id,
    l.line_type,
    l.invoice_date,
    l.period_start,
    l.period_end,
    l.service_days,
    l.amount,
    CAST(COALESCE(SUM(s.recognized_amount), 0) AS DECIMAL(18, 2)) AS recognized_total,
    CAST(l.amount - COALESCE(SUM(s.recognized_amount), 0) AS DECIMAL(18, 2)) AS unrecognized_remainder
FROM revrec_valid_lines l
LEFT JOIN revrec_daily_schedule s ON s.line_id = l.line_id
GROUP BY
    l.line_id, l.invoice_id, l.customer_id, l.subscription_id, l.line_type,
    l.invoice_date, l.period_start, l.period_end, l.service_days, l.amount;

-- Long waterfall: recognized revenue by line and month.
CREATE OR REPLACE VIEW deferred_revenue_waterfall AS
SELECT
    l.line_id,
    l.customer_id,
    l.line_type,
    strftime(r.recognition_month, '%Y-%m') AS month,
    r.recognition_month,
    r.recognized_amount
FROM revrec_line_month_recognition r
JOIN revrec_valid_lines l ON l.line_id = r.line_id;
