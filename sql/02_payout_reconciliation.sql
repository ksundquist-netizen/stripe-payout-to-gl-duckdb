-- Tie every payout to the balance transactions Stripe included in it.
--
-- Bank deposit (payouts.amount, signed) must equal the sum of line_net for
-- every non-payout balance transaction with that automatic_payout_id.
--
-- The payout balance transaction itself is excluded from the component sum.
-- Its net is the opposite of the bank deposit, so components + payout BT = 0
-- on the Stripe balance. variance is components - bank_deposit. A tied payout
-- has variance 0.00. A negative payout (refunds and reserves larger than
-- charges) has a negative bank deposit and still ties at 0.00.

CREATE OR REPLACE VIEW payouts_norm AS
SELECT
    NULLIF(trim(id), '') AS payout_id,
    minor_to_money(amount, (SELECT amount_unit FROM run_settings)) AS bank_deposit,
    lower(NULLIF(trim(currency), '')) AS currency,
    CAST(CAST(NULLIF(trim(arrival_date), '') AS TIMESTAMP) AS DATE) AS arrival_date,
    CASE
        WHEN NULLIF(trim(created), '') IS NULL THEN NULL
        ELSE CAST(created AS TIMESTAMP)
    END AS created_at,
    lower(NULLIF(trim(status), '')) AS status,
    lower(NULLIF(trim("type"), '')) AS payout_type,
    lower(NULLIF(trim(method), '')) AS method,
    NULLIF(trim(balance_transaction_id), '') AS balance_transaction_id,
    NULLIF(trim(description), '') AS description,
    NULLIF(trim(statement_descriptor), '') AS statement_descriptor,
    NULLIF(trim(destination), '') AS destination,
    lower(NULLIF(trim(automatic), '')) AS automatic
FROM raw_payouts;

CREATE OR REPLACE VIEW payout_reconciliation AS
WITH components AS (
    SELECT
        automatic_payout_id AS payout_id,
        CAST(SUM(line_net) AS DECIMAL(18, 2)) AS component_sum,
        CAST(SUM(gross_charges) AS DECIMAL(18, 2)) AS gross_charges,
        CAST(SUM(refunds) AS DECIMAL(18, 2)) AS refunds,
        CAST(SUM(disputes) AS DECIMAL(18, 2)) AS disputes,
        CAST(SUM(dispute_fees) AS DECIMAL(18, 2)) AS dispute_fees,
        CAST(SUM(processing_fees) AS DECIMAL(18, 2)) AS processing_fees,
        CAST(SUM(fx_gain_loss) AS DECIMAL(18, 2)) AS fx_gain_loss,
        CAST(SUM(reserve_holds) AS DECIMAL(18, 2)) AS reserve_holds,
        CAST(SUM(other_adjustments) AS DECIMAL(18, 2)) AS other_adjustments,
        COUNT(*) AS component_count
    FROM stg_stripe_balance_transactions
    WHERE NOT is_payout
      AND automatic_payout_id IS NOT NULL
    GROUP BY automatic_payout_id
),
payout_bt AS (
    SELECT
        automatic_payout_id AS payout_id,
        CAST(SUM(line_net) AS DECIMAL(18, 2)) AS payout_bt_net
    FROM stg_stripe_balance_transactions
    WHERE is_payout
      AND automatic_payout_id IS NOT NULL
    GROUP BY automatic_payout_id
)
SELECT
    p.payout_id,
    p.arrival_date,
    COALESCE(p.method, '') AS method,
    COALESCE(p.currency, '') AS currency,
    p.status AS payout_status,
    CAST(p.bank_deposit AS DECIMAL(18, 2)) AS bank_deposit,
    CAST(COALESCE(c.component_sum, 0) AS DECIMAL(18, 2)) AS component_sum,
    CAST(COALESCE(c.component_sum, 0) - p.bank_deposit AS DECIMAL(18, 2)) AS variance,
    CASE
        WHEN CAST(COALESCE(c.component_sum, 0) - p.bank_deposit AS DECIMAL(18, 2))
            = CAST(0 AS DECIMAL(18, 2))
            THEN 'TIED'
        ELSE 'OUT_OF_BALANCE'
    END AS tie_status,
    CAST(COALESCE(b.payout_bt_net, 0) AS DECIMAL(18, 2)) AS payout_bt_net,
    CAST(
        COALESCE(c.component_sum, 0) + COALESCE(b.payout_bt_net, 0) AS DECIMAL(18, 2)
    ) AS stripe_balance_delta,
    CAST(COALESCE(c.gross_charges, 0) AS DECIMAL(18, 2)) AS gross_charges,
    CAST(COALESCE(c.refunds, 0) AS DECIMAL(18, 2)) AS refunds,
    CAST(COALESCE(c.disputes, 0) AS DECIMAL(18, 2)) AS disputes,
    CAST(COALESCE(c.dispute_fees, 0) AS DECIMAL(18, 2)) AS dispute_fees,
    CAST(COALESCE(c.processing_fees, 0) AS DECIMAL(18, 2)) AS processing_fees,
    CAST(COALESCE(c.fx_gain_loss, 0) AS DECIMAL(18, 2)) AS fx_gain_loss,
    CAST(COALESCE(c.reserve_holds, 0) AS DECIMAL(18, 2)) AS reserve_holds,
    CAST(COALESCE(c.other_adjustments, 0) AS DECIMAL(18, 2)) AS other_adjustments,
    CAST(COALESCE(c.component_count, 0) AS BIGINT) AS component_count
FROM payouts_norm p
LEFT JOIN components c ON c.payout_id = p.payout_id
LEFT JOIN payout_bt b ON b.payout_id = p.payout_id;

CREATE OR REPLACE VIEW orphan_payout_ids AS
SELECT DISTINCT s.automatic_payout_id AS payout_id
FROM stg_stripe_balance_transactions s
WHERE s.automatic_payout_id IS NOT NULL
  AND NOT EXISTS (
      SELECT 1
      FROM payouts_norm p
      WHERE p.payout_id = s.automatic_payout_id
  );
