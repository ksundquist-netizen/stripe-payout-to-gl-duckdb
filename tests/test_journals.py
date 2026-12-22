"""Double-entry balance for every journal, in SQL and in the import CSVs."""

from __future__ import annotations

import csv
from decimal import Decimal

import pytest

from tests.helpers import dec

JOURNAL_NOS = [
    "PO25121501",
    "ME251231",
    "PO26010201",
    "PO26011601",
    "PO26012001",
    "PO26012201",
    "ME260131",
]


def _csv_totals(path, journal_field, debit_field, credit_field):
    totals: dict[str, list[Decimal]] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            journal = row[journal_field]
            bucket = totals.setdefault(journal, [Decimal("0.00"), Decimal("0.00")])
            debit = Decimal(row[debit_field]) if row[debit_field] else Decimal("0.00")
            credit = Decimal(row[credit_field]) if row[credit_field] else Decimal("0.00")
            assert debit >= 0
            assert credit >= 0
            assert not (debit > 0 and credit > 0)
            bucket[0] += debit
            bucket[1] += credit
    return totals


@pytest.mark.parametrize("journal_no", JOURNAL_NOS)
def test_qbo_journal_balances(sample, journal_no):
    row = sample.connection.execute(
        """
        SELECT total_debit, total_credit, variance, balance_status, typeof(total_debit)
        FROM journal_balance
        WHERE journal_no = ?
        """,
        [journal_no],
    ).fetchone()
    assert row is not None
    assert dec(row[0]) == dec(row[1])
    assert dec(row[2]) == Decimal("0.00")
    assert row[3] == "BALANCED"
    assert str(row[4]).startswith("DECIMAL")
    assert dec(row[0]) > 0


@pytest.mark.parametrize("journal_no", JOURNAL_NOS)
def test_netsuite_journal_balances(sample, journal_no):
    row = sample.connection.execute(
        """
        SELECT SUM("Debit") AS debit, SUM("Credit") AS credit
        FROM netsuite_journal_entries
        WHERE "External ID" = ?
        """,
        [journal_no],
    ).fetchone()
    assert row is not None
    assert dec(row[0]) == dec(row[1])
    assert dec(row[0]) > 0


def test_grand_totals_match_across_ledgers(sample):
    qbo = sample.connection.execute(
        'SELECT SUM("Debits"), SUM("Credits") FROM qbo_journal_entries'
    ).fetchone()
    netsuite = sample.connection.execute(
        'SELECT SUM("Debit"), SUM("Credit") FROM netsuite_journal_entries'
    ).fetchone()
    assert dec(qbo[0]) == dec(qbo[1])
    assert dec(netsuite[0]) == dec(netsuite[1])
    assert dec(qbo[0]) == dec(netsuite[0])
    assert dec(qbo[0]) == Decimal("2937.99")


def test_qbo_and_netsuite_share_journal_numbers(sample):
    qbo = {
        row[0]
        for row in sample.connection.execute(
            'SELECT DISTINCT "JournalNo" FROM qbo_journal_entries'
        ).fetchall()
    }
    netsuite = {
        row[0]
        for row in sample.connection.execute(
            'SELECT DISTINCT "External ID" FROM netsuite_journal_entries'
        ).fetchall()
    }
    assert qbo == netsuite == set(JOURNAL_NOS)


def test_qbo_csv_each_journal_balances(sample):
    totals = _csv_totals(
        sample.output_paths["qbo_journal_entries"],
        "JournalNo",
        "Debits",
        "Credits",
    )
    assert set(totals) == set(JOURNAL_NOS)
    for journal_no, (debit, credit) in totals.items():
        assert debit == credit, journal_no


def test_netsuite_csv_each_journal_balances(sample):
    totals = _csv_totals(
        sample.output_paths["netsuite_journal_entries"],
        "External ID",
        "Debit",
        "Credit",
    )
    assert set(totals) == set(JOURNAL_NOS)
    for journal_no, (debit, credit) in totals.items():
        assert debit == credit, journal_no


def test_import_headers(sample):
    with sample.output_paths["qbo_journal_entries"].open(newline="", encoding="utf-8") as handle:
        qbo_header = next(csv.reader(handle))
    with sample.output_paths["netsuite_journal_entries"].open(newline="", encoding="utf-8") as handle:
        netsuite_header = next(csv.reader(handle))
    assert qbo_header == [
        "JournalNo",
        "JournalDate",
        "AccountName",
        "Debits",
        "Credits",
        "Description",
        "Name",
    ]
    assert netsuite_header == [
        "External ID",
        "Date",
        "Account",
        "Debit",
        "Credit",
        "Memo",
        "Subsidiary",
    ]


def test_names_and_dates(sample):
    row = sample.connection.execute(
        """
        SELECT "JournalDate", "Name", "Description"
        FROM qbo_journal_entries
        WHERE "JournalNo" = 'PO26010201'
          AND "AccountName" = 'Operating Bank Account'
        """
    ).fetchone()
    assert row[0] == "01/02/2026"
    assert row[1] == "Stripe"
    assert "po_2Jan02Std" in row[2]
    subsidiary = sample.connection.execute(
        'SELECT DISTINCT "Subsidiary" FROM netsuite_journal_entries'
    ).fetchall()
    assert subsidiary == [("Parent Company",)]


def test_same_month_payout_does_not_touch_clearing(sample):
    clearing = sample.connection.execute(
        """
        SELECT COUNT(*)
        FROM gl_journal_lines
        WHERE journal_no = 'PO25121501'
          AND bucket = 'stripe_clearing'
        """
    ).fetchone()[0]
    assert clearing == 0


def test_no_journal_line_is_both_debit_and_credit(sample):
    bad = sample.connection.execute(
        """
        SELECT journal_no, bucket
        FROM gl_journal_lines
        WHERE debit <> 0 AND credit <> 0
           OR debit < 0
           OR credit < 0
        """
    ).fetchall()
    assert bad == []
