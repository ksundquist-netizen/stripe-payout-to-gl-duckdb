#!/usr/bin/env python3
"""Tie Stripe payouts to balanced QBO and NetSuite journals.

Run from the repository root:

    python3 run.py
"""

from __future__ import annotations

from stripe_payout_gl.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
