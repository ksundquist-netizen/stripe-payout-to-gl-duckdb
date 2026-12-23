# stripe-payout-to-gl-duckdb

Tie a Stripe balance to the bank, penny for penny, and emit balanced QuickBooks Online and NetSuite journal entries. The runner is local DuckDB. No warehouse, no account, and no network call.

This repository is the open-source starter for **RevRecGL** ([revrecgl.com](https://revrecgl.com)). A controller or analytics engineer clones it, points it at Stripe `balance_transactions` and `payouts` exports, and sees each payout tie to the deposit at `$0.00` variance. Activity that crosses month-end sits in Stripe Clearing until the deposit arrives.

The product name used in the CLI lives in [`config/settings.toml`](config/settings.toml) as `brand_name`. The closing section of this file uses the same name. Change both to rebrand.

## Quickstart

```bash
git clone https://github.com/ksundquist-netizen/stripe-payout-to-gl-duckdb.git
cd stripe-payout-to-gl-duckdb
pip install -r requirements.txt
python3 run.py
```

`make demo` runs the same command. `pytest -v` (or `make test`) runs the accounting suite. Python 3.11 or newer is required.

Your own export:

```bash
python3 run.py --input-dir /path/to/stripe_export
```

Exit `0` means every payout ties and every journal balances. Exit `1` means a variance or an unbalanced journal was written anyway, so you can inspect it. Exit `2` means the CSVs or settings could not be read.

## Sample result

`python3 run.py` prints:

```text
stripe-payout-to-gl-duckdb
RevRecGL local DuckDB payout tie-out

Input:             sample_data
Amount unit:       cents (integer minor units)
Currency:          USD
Payouts:           5
Journal entries:   7

Payout reconciliation
payout_id      arrival     method    bank_deposit  components  variance  status
-------------  ----------  --------  ------------  ----------  --------  ------
po_1Dec15Std   2025-12-15  standard       $269.04     $269.04     $0.00  TIED
po_2Jan02Std   2026-01-02  standard       $685.32     $685.32     $0.00  TIED
po_3Jan16Std   2026-01-16  standard       $247.77     $247.77     $0.00  TIED
po_4Jan20Neg   2026-01-20  standard      -$486.46    -$486.46     $0.00  TIED
po_5Jan22Inst  2026-01-22  instant         $95.80      $95.80     $0.00  TIED

Journal entry balance
journal_no  date        source                 debits  credits  variance  status
----------  ----------  --------------------  -------  -------  --------  --------
PO25121501  2025-12-15  po_1Dec15Std          $559.22  $559.22     $0.00  BALANCED
ME251231    2025-12-31  month_end:2025-12-31  $710.00  $710.00     $0.00  BALANCED
PO26010201  2026-01-02  po_2Jan02Std          $711.42  $711.42     $0.00  BALANCED
PO26011601  2026-01-16  po_3Jan16Std          $275.89  $275.89     $0.00  BALANCED
PO26012001  2026-01-20  po_4Jan20Neg          $526.46  $526.46     $0.00  BALANCED
PO26012201  2026-01-22  po_5Jan22Inst         $100.00  $100.00     $0.00  BALANCED
ME260131    2026-01-31  month_end:2026-01-31   $55.00   $55.00     $0.00  BALANCED

Stripe Clearing rollforward
month_end   ending_clearing  pending_activity  variance  status
----------  ---------------  ----------------  --------  ------
2025-12-31          $598.51           $598.51     $0.00  TIED
2026-01-31          $140.19           $140.19     $0.00  TIED

Result: 5 payouts tied, 7 journal entries balanced, clearing rollforward tied.
Payout variance: $0.00 on every payout.
Journal check: total debits equal total credits on every journal.
```

Three files are written under `output/`:

| File | What it is |
| --- | --- |
| `payout_reconciliation.csv` | One row per payout: bank deposit, component sum, variance, and the signed buckets |
| `qbo_journal_entries.csv` | QuickBooks Online journal import |
| `netsuite_journal_entries.csv` | NetSuite journal import |

### Payout tie-out

| Payout | Arrival | Method | Bank deposit | Components | Variance | Status |
| --- | --- | --- | --- | --- | --- | --- |
| po_1Dec15Std | 2025-12-15 | standard | 269.04 | 269.04 | 0.00 | TIED |
| po_2Jan02Std | 2026-01-02 | standard | 685.32 | 685.32 | 0.00 | TIED |
| po_3Jan16Std | 2026-01-16 | standard | 247.77 | 247.77 | 0.00 | TIED |
| po_4Jan20Neg | 2026-01-20 | standard | -486.46 | -486.46 | 0.00 | TIED |
| po_5Jan22Inst | 2026-01-22 | instant | 95.80 | 95.80 | 0.00 | TIED |

`po_1Dec15Std` components (signed the way they change the Stripe balance):

| Gross charges | Refunds | Processing fees | FX gain/loss | Bank deposit |
| --- | --- | --- | --- | --- |
| 559.22 | -280.00 | -10.17 | -0.01 | 269.04 |

`559.22 - 280.00 - 10.17 - 0.01 = 269.04`.

### QBO journal for the month-end payout

`PO26010201` is the 2026-01-02 deposit. December activity in that payout was already accrued, so this entry only recognizes January activity and releases Stripe Clearing. Debits `711.42`, credits `711.42`.

| JournalNo | JournalDate | AccountName | Debits | Credits | Description |
| --- | --- | --- | --- | --- | --- |
| PO26010201 | 01/02/2026 | Operating Bank Account | 685.32 | | Bank deposit from Stripe payout (po_2Jan02Std) |
| PO26010201 | 01/02/2026 | Sales Revenue | | 200.00 | Gross charges (po_2Jan02Std) |
| PO26010201 | 01/02/2026 | Sales Returns and Allowances | 20.00 | | Refunds (po_2Jan02Std) |
| PO26010201 | 01/02/2026 | Stripe Processing Fees | 6.10 | | Stripe processing fees (po_2Jan02Std) |
| PO26010201 | 01/02/2026 | Stripe Clearing | | 511.42 | Release Stripe Clearing to bank (po_2Jan02Std) |

The reconciliation row for this payout shows gross charges of `820.00`, not `200.00`. The other `620.00` (the December charges inside the same payout) was credited to revenue on the December month-end journal. The payout journal does not book it again.

### Month-end Stripe Clearing accrual

`ME251231` picks up every non-payout balance transaction created in December that was not paid out in December. That includes the dispute, the dispute fee, charges paid on January 2, and a charge still pending review. Debits `710.00`, credits `710.00`.

| JournalNo | JournalDate | AccountName | Debits | Credits | Description |
| --- | --- | --- | --- | --- | --- |
| ME251231 | 12/31/2025 | Sales Revenue | | 710.00 | Gross charges (month_end:2025-12-31) |
| ME251231 | 12/31/2025 | Chargebacks | 75.00 | | Disputes and chargebacks (month_end:2025-12-31) |
| ME251231 | 12/31/2025 | Dispute Fees | 15.00 | | Dispute fees (month_end:2025-12-31) |
| ME251231 | 12/31/2025 | Stripe Processing Fees | 21.49 | | Stripe processing fees (month_end:2025-12-31) |
| ME251231 | 12/31/2025 | Stripe Clearing | 598.51 | | Month-end Stripe Clearing accrual (month_end:2025-12-31) |

After the January 2 release of `511.42`, Stripe Clearing still holds `87.09`, the December charge that is still `pending`. The January 31 accrual adds the January pending charge (`53.10`). Ending clearing on 2026-01-31 is `140.19`, which matches the unpaid nets.

NetSuite uses the same amounts, the same journal numbers in `External ID`, and account labels such as `1200 Stripe Clearing`. Dates are `MM/DD/YYYY`. The empty side of each line is blank, which is what both importers expect. Journal numbers are `PO` + `YYMMDD` + a two-digit sequence, or `ME` + `YYMMDD`, so they fit the QuickBooks 21-character doc-number limit. The Stripe payout id is in the description.

## What the sample covers

Dates are UTC. Amounts in `sample_data/` are integer cents, matching the Stripe API and Sigma.

| Piece | What it proves |
| --- | --- |
| `po_1Dec15Std` | Same-month card charges, a full refund that returns the processing fee, a partial refund that does not, and a EUR charge with a one-cent FX loss |
| `po_2Jan02Std` | A charge created 2025-12-31 and paid 2026-01-02. December P&L and Stripe Clearing hit on 12/31. The deposit on 01/02 clears that balance and books only the January 1 activity |
| `po_3Jan16Std` | Dispute won (principal comes back), the $15.00 dispute fee does not, GBP FX gain of $0.01, EUR refund FX gain of $0.01 |
| `po_4Jan20Neg` | Refunds and a reserve hold exceed charges. The bank is credited. The reserve is a balance-sheet hold, not an expense. The refund of the December $500.00 charge does not return the original fee |
| `po_5Jan22Inst` | Instant payout fee is its own balance transaction of $1.00, so the bank receives $95.80 rather than the $96.80 charge net |
| `txn_pend_dec31`, `txn_pend_jan15` | Still `pending` (availability is in February, after the last payout). They stay in Stripe Clearing |

Regenerate the CSVs with `python3 scripts/build_sample_data.py` after editing the fixture. The script checks the payout anchors before it writes.

## Why spreadsheet tie-out breaks

Four mechanical reasons, all present in the sample:

1. **Settlement timing.** A charge created on December 31 can be in the January 2 payout. Booking revenue on the payout date misses December. Booking revenue on the created date and cash on the payout date, with no clearing account, leaves one of the months unbalanced. Stripe Clearing holds the net until the bank deposit.

2. **FX rounding.** `customer_facing_amount * exchange_rate`, rounded half away from zero to the cent, is not always the settled USD `amount`. EUR 50.00 times `1.084320` is 54.216, which rounds to 54.22, while Stripe settled 54.21. That cent is FX gain or loss. It is not revenue and it is not a fee. A spreadsheet that multiplies the displayed rate in binary float often invents a second, different cent.

3. **Dispute fees.** A lost dispute removes the charge principal and also a flat 15.00 dispute fee. When the dispute is won, the sample returns the 75.00 principal and keeps the fee. One "disputes" column hides that.

4. **Processing fees on refunds.** A full refund may return the Stripe fee (the `fee` column is negative). A partial refund often does not. Net sales is not gross minus a single rate, and the original fee on a later refund can already sit in a closed month.

## Accounting policy

Amounts are settlement currency (USD in the sample). Dates are the UTC calendar date of `created` and of payout `arrival_date`.

* Activity is recognized in the month it is created.
* If the payout arrives in that same month, the payout journal records the components and the bank deposit together. Clearing is not used.
* If the payout arrives in a later month, or the balance transaction is still unpaid, a month-end journal dated the last day of the created month debits or credits the components and plugs the net to Stripe Clearing.
* The later payout journal moves that accrued net from Stripe Clearing to the bank. It does not book those components to the P&L again.

Bucket columns are signed the way they change the Stripe balance. A positive amount credits the account. A negative amount debits it. That credits revenue, debits refunds and fees, debits a reserve hold, and credits an FX gain. A positive bank deposit debits cash. A negative payout credits cash.

The identity for every non-payout row is:

```text
gross_charges + refunds + disputes + dispute_fees + processing_fees
    + fx_gain_loss + reserve_holds + other_adjustments
    = amount - fee
    = net
```

Sum of `net` for the non-payout rows in a payout equals `payouts.amount` (the bank deposit, negative when Stripe debits the bank). The payout balance transaction itself is excluded from that sum. Its net is the opposite of the deposit, so the whole Stripe balance group nets to zero.

Classification, first match wins:

| Row | Bucket |
| --- | --- |
| `type` or `reporting_category` of `payout` | Bank line, from `payouts.csv`, not from this row's amount |
| `reporting_category` `dispute` or `dispute_reversal` | Principal in Chargebacks. A non-zero `fee` column is a dispute fee |
| Description contains "dispute fee", or category `dispute_fee` | Dispute Fees for the whole net |
| `reserve_transaction` or `risk_reserved_funds` | Stripe Reserve |
| Refund | Sales Returns for the economic amount. The `fee` column hits processing fees (a negative fee returns the fee) |
| Charge | Sales Revenue for the economic amount. The `fee` column hits processing fees |
| `stripe_fee` | Stripe Processing Fees (this is where the instant payout fee lands) |
| Anything else | Other Stripe Adjustments |

FX is computed only when `customer_facing_currency` differs from `currency` and `exchange_rate` is present. The economic amount is `ROUND(presentment * exchange_rate, 2)` using half away from zero, after converting presentment minor units to major units. `fx_gain_loss` is settled amount minus that rounded amount. If the currencies differ and the rate is missing, the run fails with an explicit message instead of burying the difference in revenue.

## Money

`amount_unit` in `config/settings.toml`:

| Value | Input |
| --- | --- |
| `cents` (default) | Integer minor units. `10050` is 100.50. This is the Stripe API and Sigma shape. |
| `decimal` | Major units. `100.50` is 100.50. Set this for a dashboard export that already converted. |

When `--amount-unit` is not given and `settings.toml` is left at `cents`, the unit is detected: if any amount value contains a decimal point, the file is read as decimal, otherwise as cents. `--amount-unit auto` forces that detection. An explicit `--amount-unit cents` or `--amount-unit decimal` is always used as given. The same detection applies to `python3 run.py revrec`.

Override one run with `--amount-unit cents` or `--amount-unit decimal`.

Cents become dollars by multiplying `DECIMAL` by `0.01`. The SQL does not divide by 100: DuckDB decimal division widens to `DOUBLE`, which is the float drift this project exists to avoid. Every journal amount is `DECIMAL(18, 2)`.

## Chart of accounts

Edit [`config/coa_mapping.csv`](config/coa_mapping.csv). `bucket` is the key the SQL emits. The other columns are labels.

| Bucket | QBO account | NetSuite account |
| --- | --- | --- |
| gross_charges | Sales Revenue | 4000 Sales Revenue |
| refunds | Sales Returns and Allowances | 4100 Sales Returns and Allowances |
| disputes | Chargebacks | 4200 Chargebacks |
| dispute_fees | Dispute Fees | 6110 Dispute Fees |
| processing_fees | Stripe Processing Fees | 6100 Stripe Processing Fees |
| fx_gain_loss | FX Gain/Loss | 7200 FX Gain/Loss |
| reserve_holds | Stripe Reserve | 1250 Stripe Reserve |
| other_adjustments | Other Stripe Adjustments | 6300 Other Stripe Adjustments |
| payout_transfer | Operating Bank Account | 1010 Operating Bank Account |
| stripe_clearing | Stripe Clearing | 1200 Stripe Clearing |

`vendor_name` (QBO Name) and `subsidiary` (NetSuite Subsidiary) are in `config/settings.toml`.

## Expected CSV columns

`balance_transactions.csv` (aliases in parentheses are accepted):

`id` (`balance_transaction_id`), `type`, `amount` (`gross`), `fee`, `net`, `currency`, `exchange_rate`, `reporting_category`, `automatic_payout_id` (`payout_id`), `available_on`, `created`, `description`, plus optional `source`, `customer_facing_amount`, `customer_facing_currency`, `customer_id`, `charge_id`, `payment_intent_id`, `status`.

`payouts.csv`:

`id` (`payout_id`), `amount`, `arrival_date`, and optional `currency`, `created`, `status`, `type`, `method`, `balance_transaction_id`, `description`, `statement_descriptor`, `destination`, `automatic`.

Dates are ISO-8601. A missing optional column is treated as blank.

## ASC 606 deferred revenue waterfall

`python3 run.py revrec` builds a monthly ASC 606 deferred revenue roll-forward from Stripe invoice line items and writes balanced monthly journal entries. It is a separate command, so the payout tie-out above is unchanged.

```bash
python3 run.py revrec
python3 run.py revrec --input-dir /path/to/csv_folder
```

The folder needs `invoice_lines.csv`, one row per invoice line or credit note line:

| Column | Meaning |
| --- | --- |
| `invoice_line_id` | Unique line id |
| `line_type` | `subscription` or `proration_charge` (positive), `proration_credit` or `credit_note` (negative) |
| `invoice_date` | Billing date, or the credit date for a credit line |
| `period_start`, `period_end` | First and last service day, both inclusive |
| `amount` | Line amount. Cents by default, like the payout files |

If `invoice_lines.csv` is missing, `invoice_line_items.csv` is used instead. A `line_type` of `proration` counts as `proration_credit` when the amount is negative and `proration_charge` when it is positive.

`line_type` can also be `one_time` for onboarding, setup, or other one-time charges. It is recognized daily straight-line over its service period, so a one-day period is recognized in full on that day. If the CSV has no `invoice_line_id` column, ids `row_1`, `row_2`, ... are assigned by file order. If it has no `invoice_date` column, or the value is blank, `period_start` is used. Both fallbacks are listed as notes in the summary.

Amounts are summed in the settlement currency only (USD by default). A line in another currency is left out of the roll-forward and the journals, listed as excluded in the output, and the run exits `1`.

Optional columns: `invoice_id`, `subscription_id`, `customer_id`, `plan_interval`, `description`, `currency`, `related_line_id`.

How it works:

* **Daily straight-line.** Each line is spread over the exact number of service days in its period. Day k uses the cumulative amount rounded half away from zero, so the days of a line always sum to the line amount.
* **Plans across boundaries.** An annual plan from Dec 15 to Dec 14 and a monthly plan from Dec 20 to Jan 19 are split by the days that fall in each month.
* **Mid-cycle upgrade.** The proration credit is negative revenue over the unused days, which offsets the old tier, and the proration charge recognizes the new tier over the same days.
* **Credit notes and refunds.** A credit is split on the credit date. The part for service days already passed reverses recognized revenue. The part for days still to come reduces deferred revenue.
* **Roll-forward.** `beginning_deferred_rev + billings - recognized_rev - credits_adjustments = ending_deferred_rev`. `credits_adjustments` is the full credit amount, and `recognized_rev` is net of credit reversals.

Sample roll-forward from `python3 run.py revrec`:

```text
month    beginning   billings  recognized  credits     ending  variance  status
-------  ---------  ---------  ----------  -------  ---------  --------  ------
2025-12      $0.00  $1,249.00      $74.86    $0.00  $1,174.14     $0.00  TIED
2026-01  $1,174.14    $734.00     $347.82   $53.33  $1,506.99     $0.00  TIED
2026-02  $1,506.99    $439.00     $496.17   $60.00  $1,389.82     $0.00  TIED
2026-03  $1,389.82      $0.00     $219.60  $182.50    $987.72     $0.00  TIED
2026-04    $987.72      $0.00     $113.63    $0.00    $874.09     $0.00  TIED
2026-05    $874.09      $0.00     $117.42    $0.00    $756.67     $0.00  TIED
2026-06    $756.67      $0.00     $113.63    $0.00    $643.04     $0.00  TIED
2026-07    $643.04      $0.00     $117.42    $0.00    $525.62     $0.00  TIED
2026-08    $525.62      $0.00     $117.41    $0.00    $408.21     $0.00  TIED
2026-09    $408.21      $0.00     $113.63    $0.00    $294.58     $0.00  TIED
2026-10    $294.58      $0.00     $117.42    $0.00    $177.16     $0.00  TIED
2026-11    $177.16      $0.00     $113.63    $0.00     $63.53     $0.00  TIED
2026-12     $63.53      $0.00      $61.53    $0.00      $2.00     $0.00  TIED
2027-01      $2.00      $0.00       $2.00    $0.00      $0.00     $0.00  TIED
```

The sample has 13 lines: an annual plan from 2025-12-15 to 2026-12-14, monthly plans crossing month and year end, a mid-cycle upgrade on 2026-01-25, a full refund after service ended, and a partial refund halfway through an annual plan.

Four files are written under `output/`:

| File | What it is |
| --- | --- |
| `deferred_revenue_rollforward.csv` | One row per month with the columns above, variance, and status |
| `deferred_revenue_waterfall.csv` | One row per line: amount, service days, total recognized, remainder |
| `qbo_revrec_journal_entries.csv` | QuickBooks Online journal import, one journal per month (`RR` + `YYMMDD`) |
| `netsuite_revrec_journal_entries.csv` | NetSuite journal import, same journals |

Each monthly journal books billings (Dr Accounts Receivable, Cr Deferred Revenue), recognition (Dr Deferred Revenue, Cr Subscription Revenue), and credits (Dr Deferred Revenue and/or Subscription Revenue, Cr Accounts Receivable). Account labels are in [`config/revrec_coa_mapping.csv`](config/revrec_coa_mapping.csv). If invoices are paid through Stripe before month end, Accounts Receivable stands in for Stripe Clearing.

Exit codes match the payout tie-out: `0` tied and balanced, `1` an issue was found, `2` the input could not be read.

Run both on one folder that holds all three CSVs:

```bash
python3 run.py --input-dir /path/to/csv_folder
python3 run.py revrec --input-dir /path/to/csv_folder --output-dir output/revrec
```

## Layout

```text
run.py                      CLI entry
stripe_payout_gl/           loader, orchestration, summary
sql/01_stg_stripe_balance_transactions.sql
sql/02_payout_reconciliation.sql
sql/03_gl_journal_entries.sql
sql/revrec/                 ASC 606 waterfall models (01 to 04)
config/settings.toml        brand name, amount unit, subsidiary
config/coa_mapping.csv      account labels
config/revrec_coa_mapping.csv  ASC 606 account labels
sample_data/                synthetic Stripe exports
sample_data/revrec/         synthetic Stripe invoice line items
scripts/build_sample_data.py
tests/                      pytest + DuckDB
```

The SQL is the source of truth. `run.py` loads the CSVs as text, runs the three files in order, and writes the outputs. Useful views if you open the same SQL in DuckDB: `stg_stripe_balance_transactions`, `payout_reconciliation`, `activity_recognition`, `gl_journal_lines`, `journal_balance`, `stripe_clearing_rollforward`.

## Tests

```bash
pytest -v
```

That runs 132 tests, including 55 for the ASC 606 waterfall. Warnings are treated as errors. The suite covers payout tie-out at `Decimal("0.00")`, double-entry balance of every QBO and NetSuite journal, FX rounding, full and partial refunds, a lost dispute plus the 15.00 fee, a dispute win that does not return the fee, the December 31 / January 2 cutoff, pending clearing, a negative payout, a reserve hold, an instant payout fee, a one-cent perturbed payout that must alert, decimal-mode exports, a large cent amount that must not pass through float, a dispute fee stored in the `fee` column, and an unmapped adjustment.

## License

[MIT](LICENSE).

## Full revenue recognition

This starter ties cash settlement and builds a daily straight-line ASC 606 deferred revenue waterfall.

Need full ASC 606 deferred revenue, daily amortization, and MRR/ARR waterfalls in Snowflake, BigQuery, Postgres, or DuckDB? Check out the full RevRecGL dbt/SQL codebase at revrecgl.com (150+ edge-case tests).
