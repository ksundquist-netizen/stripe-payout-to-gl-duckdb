"""CLI contract, generated sample, and the no-em-dash rule."""

from __future__ import annotations

import csv
from pathlib import Path

from stripe_payout_gl.cli import main
from tests.helpers import ROOT

EM_DASH = "\u2014"
EN_DASH = "\u2013"

SKIP_DIRS = {".git", ".pytest_cache", ".venv", "__pycache__", "output", "dist", "build"}
TEXT_SUFFIXES = {".py", ".sql", ".md", ".toml", ".csv", ".txt", ".yml", ".yaml"}
TEXT_NAMES = {"Makefile", "LICENSE", "requirements.txt"}


def test_cli_writes_balanced_outputs(tmp_path, capsys):
    code = main(
        [
            "--input-dir",
            str(ROOT / "sample_data"),
            "--output-dir",
            str(tmp_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert EM_DASH not in captured.out
    assert EN_DASH not in captured.out
    assert "RevRecGL" in captured.out
    assert "$0.00" in captured.out
    assert "TIED" in captured.out
    assert "BALANCED" in captured.out
    assert "Payout variance: $0.00 on every payout." in captured.out
    assert "total debits equal total credits" in captured.out
    for name in (
        "payout_reconciliation.csv",
        "qbo_journal_entries.csv",
        "netsuite_journal_entries.csv",
    ):
        assert (tmp_path / name).is_file()


def test_cli_missing_input_exits_2(tmp_path, capsys):
    code = main(["--input-dir", str(tmp_path / "missing")])
    captured = capsys.readouterr()
    assert code == 2
    assert "error:" in captured.err
    assert EM_DASH not in captured.err


def test_reconciliation_csv_shows_zero_variance(sample):
    with sample.output_paths["payout_reconciliation"].open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 5
    for row in rows:
        assert row["variance"] == "0.00"
        assert row["tie_status"] == "TIED"
        assert row["bank_deposit"] == row["component_sum"]


def test_sample_csv_matches_the_generator():
    from scripts.build_sample_data import build_tables

    expected_balance, expected_payouts = build_tables()
    balance = _read(ROOT / "sample_data" / "balance_transactions.csv")
    payouts = _read(ROOT / "sample_data" / "payouts.csv")
    assert balance == expected_balance
    assert payouts == expected_payouts


def test_sql_models_are_present():
    for name in (
        "01_stg_stripe_balance_transactions.sql",
        "02_payout_reconciliation.sql",
        "03_gl_journal_entries.sql",
    ):
        text = (ROOT / "sql" / name).read_text(encoding="utf-8")
        assert text.strip()
        assert EM_DASH not in text


def test_readme_quickstart_and_closing_section():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "pip install -r requirements.txt" in readme
    assert "python3 run.py" in readme
    assert "RevRecGL" in readme
    assert "revrecgl.com" in readme
    assert "RevRecSQL" not in readme
    assert "revrecsql.com" not in readme
    assert "0.00" in readme
    assert (
        "Need full ASC 606 deferred revenue, daily amortization, and MRR/ARR waterfalls "
        "in Snowflake, BigQuery, Postgres, or DuckDB? Check out the full RevRecGL "
        "dbt/SQL codebase at revrecgl.com (150+ edge-case tests)."
    ) in readme
    assert EM_DASH not in readme


def test_repository_text_has_no_em_dash():
    offenders: list[str] = []
    for path in _text_files(ROOT):
        text = path.read_text(encoding="utf-8")
        if EM_DASH in text or EN_DASH in text:
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _text_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.name in TEXT_NAMES or path.suffix in TEXT_SUFFIXES:
            found.append(path)
    return found
