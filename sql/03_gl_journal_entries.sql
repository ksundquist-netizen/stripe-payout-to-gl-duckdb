-- Balanced double-entry journals for QuickBooks Online and NetSuite.
--
-- Policy (UTC dates):
--   Activity is recognized in the calendar month it is created.
--   * If the payout that contains the activity arrives in that same month,
--     the payout journal records the P&L (or reserve) components and the bank
--     deposit together. Stripe Clearing is not used, because the cash and the
--     activity are in the same period.
--   * If the payout arrives in a later month, or the activity is still unpaid,
--     a month-end journal dated the last day of the created month records the
--     components against Stripe Clearing (undeposited funds).
--   * The later payout journal then moves Stripe Clearing to the bank for the
--     accrued net only. It does not book those components to P&L again.
--
-- A payout that straddles month-end therefore has three kinds of lines:
--   debit (or credit) the bank for the full deposit,
--   credit (or debit) Stripe Clearing for the prior-month net,
--   P&L lines for the current-month net only.
-- Those three pieces add up because bank = prior-month net + current-month net.
--
-- Posting sign:
--   Bucket columns are signed the way they change the Stripe balance.
--   A positive bucket amount credits that account. A negative amount debits it.
--   That credits revenue, debits refunds, debits fees, debits a reserve hold,
--   and credits an FX gain.
--   The bank deposit is the opposite direction of the Stripe payout balance
--   transaction: a positive deposit debits the bank, a negative payout credits it.
--   Month-end clearing is debited when the net held by Stripe is positive.
--
-- Journal numbers stay inside the QBO 21-character doc-number limit:
--   PO + YYMMDD + two-digit sequence within the arrival date, for example PO26010201.
--   ME + YYMMDD for the month-end accrual, for example ME251231.
-- The full Stripe payout id is in the line description.

CREATE OR REPLACE VIEW payout_journal_index AS
SELECT
    payout_id,
    arrival_date,
    CAST(bank_deposit AS DECIMAL(18, 2)) AS bank_deposit,
    method,
    'PO'
        || strftime(arrival_date, '%y%m%d')
        || printf(
            '%02d',
            ROW_NUMBER() OVER (PARTITION BY arrival_date ORDER BY payout_id)
        ) AS journal_no
FROM payouts_norm;

CREATE OR REPLACE VIEW activity_recognition AS
SELECT
    s.*,
    p.arrival_date,
    p.journal_no AS payout_journal_no,
    p.bank_deposit AS payout_bank_deposit,
    last_day(s.created_date) AS created_month_end,
    CASE
        WHEN p.arrival_date IS NOT NULL
            AND strftime(p.arrival_date, '%Y-%m') = strftime(s.created_date, '%Y-%m')
            THEN 'payout'
        ELSE 'month_end'
    END AS recognition
FROM stg_stripe_balance_transactions s
LEFT JOIN payout_journal_index p
    ON p.payout_id = s.automatic_payout_id
WHERE NOT s.is_payout;

CREATE OR REPLACE VIEW activity_bucket_amounts AS
SELECT * EXCLUDE (signed_amount), signed_amount
FROM (
    SELECT
        id,
        created_date,
        automatic_payout_id,
        recognition,
        payout_journal_no,
        arrival_date,
        created_month_end,
        'gross_charges' AS bucket,
        gross_charges AS signed_amount
    FROM activity_recognition
    UNION ALL
    SELECT
        id, created_date, automatic_payout_id, recognition, payout_journal_no,
        arrival_date, created_month_end, 'refunds', refunds
    FROM activity_recognition
    UNION ALL
    SELECT
        id, created_date, automatic_payout_id, recognition, payout_journal_no,
        arrival_date, created_month_end, 'disputes', disputes
    FROM activity_recognition
    UNION ALL
    SELECT
        id, created_date, automatic_payout_id, recognition, payout_journal_no,
        arrival_date, created_month_end, 'dispute_fees', dispute_fees
    FROM activity_recognition
    UNION ALL
    SELECT
        id, created_date, automatic_payout_id, recognition, payout_journal_no,
        arrival_date, created_month_end, 'processing_fees', processing_fees
    FROM activity_recognition
    UNION ALL
    SELECT
        id, created_date, automatic_payout_id, recognition, payout_journal_no,
        arrival_date, created_month_end, 'fx_gain_loss', fx_gain_loss
    FROM activity_recognition
    UNION ALL
    SELECT
        id, created_date, automatic_payout_id, recognition, payout_journal_no,
        arrival_date, created_month_end, 'reserve_holds', reserve_holds
    FROM activity_recognition
    UNION ALL
    SELECT
        id, created_date, automatic_payout_id, recognition, payout_journal_no,
        arrival_date, created_month_end, 'other_adjustments', other_adjustments
    FROM activity_recognition
) unpivoted
WHERE signed_amount <> CAST(0 AS DECIMAL(18, 2));

CREATE OR REPLACE VIEW component_journal_amounts AS
SELECT
    CASE
        WHEN recognition = 'payout' THEN payout_journal_no
        ELSE 'ME' || strftime(created_month_end, '%y%m%d')
    END AS journal_no,
    CASE
        WHEN recognition = 'payout' THEN arrival_date
        ELSE created_month_end
    END AS journal_date,
    CASE
        WHEN recognition = 'payout' THEN 'payout'
        ELSE 'month_end'
    END AS source_kind,
    CASE
        WHEN recognition = 'payout' THEN automatic_payout_id
        ELSE 'month_end:' || strftime(created_month_end, '%Y-%m-%d')
    END AS source_ref,
    bucket,
    CAST(SUM(signed_amount) AS DECIMAL(18, 2)) AS signed_amount
FROM activity_bucket_amounts
GROUP BY 1, 2, 3, 4, 5
HAVING CAST(SUM(signed_amount) AS DECIMAL(18, 2)) <> CAST(0 AS DECIMAL(18, 2));

CREATE OR REPLACE VIEW journal_amount_lines AS
-- P&L, FX, and reserve components.
SELECT
    journal_no,
    journal_date,
    source_kind,
    source_ref,
    bucket,
    CASE
        WHEN signed_amount < CAST(0 AS DECIMAL(18, 2)) THEN -signed_amount
        ELSE CAST(0 AS DECIMAL(18, 2))
    END AS debit,
    CASE
        WHEN signed_amount > CAST(0 AS DECIMAL(18, 2)) THEN signed_amount
        ELSE CAST(0 AS DECIMAL(18, 2))
    END AS credit,
    CASE bucket
        WHEN 'gross_charges' THEN 'Gross charges'
        WHEN 'refunds' THEN 'Refunds'
        WHEN 'disputes' THEN 'Disputes and chargebacks'
        WHEN 'dispute_fees' THEN 'Dispute fees'
        WHEN 'processing_fees' THEN 'Stripe processing fees'
        WHEN 'fx_gain_loss' THEN 'FX rounding gain or loss'
        WHEN 'reserve_holds' THEN 'Stripe reserve hold or release'
        ELSE 'Other Stripe adjustments'
    END || ' (' || source_ref || ')' AS memo
FROM component_journal_amounts

UNION ALL

-- Month-end plug: debit Stripe Clearing when Stripe is holding a positive net.
SELECT
    'ME' || strftime(created_month_end, '%y%m%d') AS journal_no,
    created_month_end AS journal_date,
    'month_end' AS source_kind,
    'month_end:' || strftime(created_month_end, '%Y-%m-%d') AS source_ref,
    'stripe_clearing' AS bucket,
    CASE
        WHEN net_amount > CAST(0 AS DECIMAL(18, 2)) THEN net_amount
        ELSE CAST(0 AS DECIMAL(18, 2))
    END AS debit,
    CASE
        WHEN net_amount < CAST(0 AS DECIMAL(18, 2)) THEN -net_amount
        ELSE CAST(0 AS DECIMAL(18, 2))
    END AS credit,
    'Month-end Stripe Clearing accrual ('
        || 'month_end:' || strftime(created_month_end, '%Y-%m-%d')
        || ')' AS memo
FROM (
    SELECT
        created_month_end,
        CAST(SUM(line_net) AS DECIMAL(18, 2)) AS net_amount
    FROM activity_recognition
    WHERE recognition = 'month_end'
    GROUP BY created_month_end
    HAVING CAST(SUM(line_net) AS DECIMAL(18, 2)) <> CAST(0 AS DECIMAL(18, 2))
) accrued

UNION ALL

-- Payout release: clear only the portion that was accrued at a prior month-end.
SELECT
    payout_journal_no AS journal_no,
    arrival_date AS journal_date,
    'payout' AS source_kind,
    automatic_payout_id AS source_ref,
    'stripe_clearing' AS bucket,
    CASE
        WHEN accrued_net < CAST(0 AS DECIMAL(18, 2)) THEN -accrued_net
        ELSE CAST(0 AS DECIMAL(18, 2))
    END AS debit,
    CASE
        WHEN accrued_net > CAST(0 AS DECIMAL(18, 2)) THEN accrued_net
        ELSE CAST(0 AS DECIMAL(18, 2))
    END AS credit,
    'Release Stripe Clearing to bank (' || automatic_payout_id || ')' AS memo
FROM (
    SELECT
        payout_journal_no,
        arrival_date,
        automatic_payout_id,
        CAST(SUM(line_net) AS DECIMAL(18, 2)) AS accrued_net
    FROM activity_recognition
    WHERE recognition = 'month_end'
      AND payout_journal_no IS NOT NULL
    GROUP BY payout_journal_no, arrival_date, automatic_payout_id
    HAVING CAST(SUM(line_net) AS DECIMAL(18, 2)) <> CAST(0 AS DECIMAL(18, 2))
) released

UNION ALL

-- Bank side of every payout, including negative payouts.
SELECT
    journal_no,
    arrival_date AS journal_date,
    'payout' AS source_kind,
    payout_id AS source_ref,
    'payout_transfer' AS bucket,
    CASE
        WHEN bank_deposit > CAST(0 AS DECIMAL(18, 2)) THEN bank_deposit
        ELSE CAST(0 AS DECIMAL(18, 2))
    END AS debit,
    CASE
        WHEN bank_deposit < CAST(0 AS DECIMAL(18, 2)) THEN -bank_deposit
        ELSE CAST(0 AS DECIMAL(18, 2))
    END AS credit,
    CASE
        WHEN bank_deposit < CAST(0 AS DECIMAL(18, 2))
            THEN 'Bank debit for negative Stripe payout (' || payout_id || ')'
        ELSE 'Bank deposit from Stripe payout (' || payout_id || ')'
    END AS memo
FROM payout_journal_index
WHERE bank_deposit <> CAST(0 AS DECIMAL(18, 2));

CREATE OR REPLACE VIEW gl_journal_lines AS
SELECT
    a.journal_no,
    a.journal_date,
    a.source_kind,
    a.source_ref,
    a.bucket,
    COALESCE(c.account_number, '') AS account_number,
    COALESCE(NULLIF(trim(c.account_name), ''), a.bucket) AS account_name,
    COALESCE(NULLIF(trim(c.qbo_account_name), ''), a.bucket) AS qbo_account_name,
    COALESCE(NULLIF(trim(c.netsuite_account), ''), a.bucket) AS netsuite_account,
    CAST(a.debit AS DECIMAL(18, 2)) AS debit,
    CAST(a.credit AS DECIMAL(18, 2)) AS credit,
    a.memo,
    CASE a.bucket
        WHEN 'payout_transfer' THEN 10
        WHEN 'reserve_holds' THEN 30
        WHEN 'gross_charges' THEN 40
        WHEN 'refunds' THEN 50
        WHEN 'disputes' THEN 60
        WHEN 'dispute_fees' THEN 70
        WHEN 'processing_fees' THEN 80
        WHEN 'fx_gain_loss' THEN 90
        WHEN 'other_adjustments' THEN 100
        WHEN 'stripe_clearing' THEN 110
        ELSE 999
    END AS line_order
FROM journal_amount_lines a
LEFT JOIN coa_mapping c
    ON c.bucket = a.bucket;

CREATE OR REPLACE VIEW journal_balance AS
SELECT
    journal_no,
    journal_date,
    source_kind,
    source_ref,
    CAST(SUM(debit) AS DECIMAL(18, 2)) AS total_debit,
    CAST(SUM(credit) AS DECIMAL(18, 2)) AS total_credit,
    CAST(SUM(debit) - SUM(credit) AS DECIMAL(18, 2)) AS variance,
    CASE
        WHEN SUM(debit) = SUM(credit) THEN 'BALANCED'
        ELSE 'UNBALANCED'
    END AS balance_status
FROM gl_journal_lines
GROUP BY journal_no, journal_date, source_kind, source_ref;

-- Import column names match the QBO journal CSV. Debits and Credits are
-- numeric here; run.py writes a blank instead of 0.00 on the empty side.
CREATE OR REPLACE VIEW qbo_journal_entries AS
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
FROM gl_journal_lines;

CREATE OR REPLACE VIEW netsuite_journal_entries AS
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
FROM gl_journal_lines;

-- Ending Stripe Clearing at each created-month end equals activity to date
-- minus bank deposits to date, and also equals the net of balance transactions
-- that were created by that date and not yet paid out.
CREATE OR REPLACE VIEW stripe_clearing_rollforward AS
WITH month_ends AS (
    SELECT DISTINCT last_day(created_date) AS month_end
    FROM stg_stripe_balance_transactions
    WHERE NOT is_payout
),
activity AS (
    SELECT
        m.month_end,
        CAST(COALESCE(SUM(s.line_net), 0) AS DECIMAL(18, 2)) AS activity_to_date
    FROM month_ends m
    LEFT JOIN stg_stripe_balance_transactions s
        ON NOT s.is_payout
       AND s.created_date <= m.month_end
    GROUP BY m.month_end
),
deposits AS (
    SELECT
        m.month_end,
        CAST(COALESCE(SUM(p.bank_deposit), 0) AS DECIMAL(18, 2)) AS bank_deposits_to_date
    FROM month_ends m
    LEFT JOIN payouts_norm p
        ON p.arrival_date <= m.month_end
    GROUP BY m.month_end
),
pending AS (
    SELECT
        m.month_end,
        CAST(COALESCE(SUM(s.line_net), 0) AS DECIMAL(18, 2)) AS pending_net
    FROM month_ends m
    LEFT JOIN stg_stripe_balance_transactions s
        ON NOT s.is_payout
       AND s.created_date <= m.month_end
       AND (
            s.automatic_payout_id IS NULL
            OR NOT EXISTS (
                SELECT 1
                FROM payouts_norm p
                WHERE p.payout_id = s.automatic_payout_id
                  AND p.arrival_date <= m.month_end
            )
       )
    GROUP BY m.month_end
)
SELECT
    a.month_end,
    a.activity_to_date,
    d.bank_deposits_to_date,
    CAST(a.activity_to_date - d.bank_deposits_to_date AS DECIMAL(18, 2)) AS ending_clearing,
    p.pending_net,
    CAST(
        a.activity_to_date - d.bank_deposits_to_date - p.pending_net AS DECIMAL(18, 2)
    ) AS variance,
    CASE
        WHEN a.activity_to_date - d.bank_deposits_to_date = p.pending_net THEN 'TIED'
        ELSE 'OUT_OF_BALANCE'
    END AS tie_status
FROM activity a
JOIN deposits d ON d.month_end = a.month_end
JOIN pending p ON p.month_end = a.month_end;
