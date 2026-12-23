-- Balanced monthly ASC 606 journal entries, one journal per month, dated month end.
--
--   Billing       Dr Accounts Receivable      billings
--                 Cr Deferred Revenue         billings
--   Recognition   Dr Deferred Revenue         recognized_rev + credit_to_revenue
--                 Cr Subscription Revenue     recognized_rev + credit_to_revenue
--                 (sides flip when that amount is negative)
--   Credits       Dr Deferred Revenue         credit_to_deferred
--                 Dr Subscription Revenue     credit_to_revenue
--                 Cr Accounts Receivable      credits_adjustments
--
-- recognized_rev is net of credit reversals, so the recognition entry adds
-- credit_to_revenue back. Subscription Revenue then nets to recognized_rev.
-- Accounts Receivable stands in for the billing side. If invoices are paid
-- through Stripe before month end, that balance is Stripe Clearing instead.

CREATE OR REPLACE VIEW revrec_journal_amount_lines AS
WITH amounts AS (
    SELECT
        r.*,
        'RR' || strftime(r.month_end, '%y%m%d') AS journal_no,
        CAST(r.recognized_rev + r.credit_to_revenue AS DECIMAL(18, 2)) AS deferred_released
    FROM deferred_revenue_rollforward r
)
SELECT journal_no, month_end AS journal_date, 'accounts_receivable' AS bucket,
       billings AS debit, CAST(0 AS DECIMAL(18, 2)) AS credit,
       'Subscription billings (' || month || ')' AS memo, 10 AS line_order
FROM amounts WHERE billings <> 0
UNION ALL
SELECT journal_no, month_end, 'deferred_revenue',
       CAST(0 AS DECIMAL(18, 2)), billings,
       'Subscription billings to deferred revenue (' || month || ')', 20
FROM amounts WHERE billings <> 0
UNION ALL
SELECT journal_no, month_end, 'deferred_revenue',
       CASE WHEN deferred_released > 0 THEN deferred_released ELSE CAST(0 AS DECIMAL(18, 2)) END,
       CASE WHEN deferred_released < 0 THEN -deferred_released ELSE CAST(0 AS DECIMAL(18, 2)) END,
       'Revenue recognized from deferred revenue (' || month || ')', 30
FROM amounts WHERE deferred_released <> 0
UNION ALL
SELECT journal_no, month_end, 'subscription_revenue',
       CASE WHEN deferred_released < 0 THEN -deferred_released ELSE CAST(0 AS DECIMAL(18, 2)) END,
       CASE WHEN deferred_released > 0 THEN deferred_released ELSE CAST(0 AS DECIMAL(18, 2)) END,
       'Subscription revenue recognized (' || month || ')', 40
FROM amounts WHERE deferred_released <> 0
UNION ALL
SELECT journal_no, month_end, 'deferred_revenue',
       credit_to_deferred, CAST(0 AS DECIMAL(18, 2)),
       'Credits applied to deferred revenue (' || month || ')', 50
FROM amounts WHERE credit_to_deferred <> 0
UNION ALL
SELECT journal_no, month_end, 'subscription_revenue',
       credit_to_revenue, CAST(0 AS DECIMAL(18, 2)),
       'Credits reversing recognized revenue (' || month || ')', 60
FROM amounts WHERE credit_to_revenue <> 0
UNION ALL
SELECT journal_no, month_end, 'accounts_receivable',
       CAST(0 AS DECIMAL(18, 2)), credits_adjustments,
       'Credit notes and proration credits (' || month || ')', 70
FROM amounts WHERE credits_adjustments <> 0;

CREATE OR REPLACE VIEW revrec_journal_lines AS
SELECT
    a.journal_no,
    a.journal_date,
    a.bucket,
    COALESCE(NULLIF(trim(c.qbo_account_name), ''), a.bucket) AS qbo_account_name,
    COALESCE(NULLIF(trim(c.netsuite_account), ''), a.bucket) AS netsuite_account,
    CAST(a.debit AS DECIMAL(18, 2)) AS debit,
    CAST(a.credit AS DECIMAL(18, 2)) AS credit,
    a.memo,
    a.line_order
FROM revrec_journal_amount_lines a
LEFT JOIN revrec_coa_mapping c ON c.bucket = a.bucket;

CREATE OR REPLACE VIEW revrec_journal_balance AS
SELECT
    journal_no,
    journal_date,
    CAST(SUM(debit) AS DECIMAL(18, 2)) AS total_debit,
    CAST(SUM(credit) AS DECIMAL(18, 2)) AS total_credit,
    CAST(SUM(debit) - SUM(credit) AS DECIMAL(18, 2)) AS variance,
    CASE WHEN SUM(debit) = SUM(credit) THEN 'BALANCED' ELSE 'UNBALANCED' END AS balance_status
FROM revrec_journal_lines
GROUP BY journal_no, journal_date;

CREATE OR REPLACE VIEW revrec_qbo_journal_entries AS
SELECT
    journal_no AS "JournalNo",
    strftime(journal_date, '%m/%d/%Y') AS "JournalDate",
    qbo_account_name AS "AccountName",
    debit AS "Debits",
    credit AS "Credits",
    memo AS "Description",
    (SELECT vendor_name FROM run_settings) AS "Name",
    journal_date AS sort_date,
    line_order AS sort_order
FROM revrec_journal_lines;

CREATE OR REPLACE VIEW revrec_netsuite_journal_entries AS
SELECT
    journal_no AS "External ID",
    strftime(journal_date, '%m/%d/%Y') AS "Date",
    netsuite_account AS "Account",
    debit AS "Debit",
    credit AS "Credit",
    memo AS "Memo",
    (SELECT subsidiary FROM run_settings) AS "Subsidiary",
    journal_date AS sort_date,
    line_order AS sort_order
FROM revrec_journal_lines;

-- Deferred revenue on the balance sheet at each month end, rebuilt from the
-- journal lines, must equal the roll-forward ending balance.
CREATE OR REPLACE VIEW revrec_deferred_gl_check AS
SELECT
    r.month_end,
    r.ending_deferred_rev,
    CAST(COALESCE((
        SELECT SUM(l.credit - l.debit)
        FROM revrec_journal_lines l
        WHERE l.bucket = 'deferred_revenue' AND l.journal_date <= r.month_end
    ), 0) AS DECIMAL(18, 2)) AS deferred_gl_balance
FROM deferred_revenue_rollforward r;
