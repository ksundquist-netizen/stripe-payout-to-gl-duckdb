"""Run settings. The product name lives here so a rebrand is one edit."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from stripe_payout_gl.errors import InputError

AMOUNT_UNITS = ("cents", "decimal")


@dataclass(frozen=True)
class Settings:
    """Controls money units, the journal name columns, and the CLI brand line.

    `brand_name` is a placeholder. The README closing section uses the same
    name. Change both when the product name changes.
    """

    brand_name: str = "RevRecGL"
    amount_unit: str = "cents"
    settlement_currency: str = "usd"
    vendor_name: str = "Stripe"
    subsidiary: str = "Parent Company"

    def with_amount_unit(self, amount_unit: str | None) -> Settings:
        if amount_unit is None:
            return self
        unit = amount_unit.strip().lower()
        if unit not in AMOUNT_UNITS:
            allowed = ", ".join(AMOUNT_UNITS)
            raise InputError(f"amount_unit must be one of: {allowed}. Got '{amount_unit}'.")
        return replace(self, amount_unit=unit)


def load_settings(path: Path) -> Settings:
    if not path.is_file():
        raise InputError(f"Settings file was not found: {path}")
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise InputError(f"Could not parse settings file {path}: {exc}") from exc

    amount_unit = str(raw.get("amount_unit", "cents")).strip().lower()
    if amount_unit not in AMOUNT_UNITS:
        allowed = ", ".join(AMOUNT_UNITS)
        raise InputError(
            f"amount_unit in {path} must be one of: {allowed}. Got '{amount_unit}'."
        )

    brand_name = str(raw.get("brand_name", "RevRecGL")).strip() or "RevRecGL"
    settlement = str(raw.get("settlement_currency", "usd")).strip().lower() or "usd"
    vendor_name = str(raw.get("vendor_name", "Stripe")).strip() or "Stripe"
    subsidiary = str(raw.get("subsidiary", "Parent Company")).strip() or "Parent Company"
    return Settings(
        brand_name=brand_name,
        amount_unit=amount_unit,
        settlement_currency=settlement,
        vendor_name=vendor_name,
        subsidiary=subsidiary,
    )
