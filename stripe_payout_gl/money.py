"""Decimal formatting for CSV cells and the terminal summary.

DuckDB DECIMAL values arrive as decimal.Decimal. These helpers never pass
money through float.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

MONEY_QUANTUM = Decimal("0.01")
ZERO = Decimal("0.00")


def as_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, str):
        amount = Decimal(value)
    elif value is None:
        raise ValueError("Cannot format a null money amount.")
    else:
        # Reject float on purpose. A float here would mean a SQL cast leaked.
        raise TypeError(f"Money value must be Decimal or int, got {type(value).__name__}.")
    return amount.quantize(MONEY_QUANTUM)


def format_amount(value: Any, *, blank_zero: bool = False) -> str:
    if value is None or value == "":
        return ""
    amount = as_decimal(value)
    if blank_zero and amount == ZERO:
        return ""
    return f"{amount:.2f}"


def format_money_display(value: Any) -> str:
    """Terminal display such as $1,234.56 or -$486.46."""
    amount = as_decimal(value)
    sign = "-" if amount < 0 else ""
    absolute = -amount if amount < 0 else amount
    return f"{sign}${absolute:,.2f}"


def as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise TypeError(f"Expected a date, got {type(value).__name__}.")


def format_iso_date(value: Any) -> str:
    return as_date(value).isoformat()


def format_us_date(value: Any) -> str:
    """MM/DD/YYYY, which is what QBO and NetSuite journal imports expect."""
    return as_date(value).strftime("%m/%d/%Y")
