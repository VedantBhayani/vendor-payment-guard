"""Settings in one place. Policy numbers are business decisions, so they live here, not inside the logic."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("GUARD_DB", ROOT / "data" / "guard.db"))
SAMPLES = ROOT / "samples"

DEMO_TODAY = "2026-12-09"   # fixed so the demo behaves the same on every run
BUYER_STATE = "24"          # we are in Gujarat
BUYER_GSTIN_STATE = BUYER_STATE

# governed  = every control on (the app as Isomorph would run it)
# vibecoded = the same app as a finance analyst might first build it: no login, no checks, no audit
MODE = os.environ.get("GUARD_MODE", "governed")

# Unit price may exceed the PO by at most this much (absorbs rounding, catches overbilling).
# Microsoft Dynamics defaults to 0%; small tolerances are the common guidance.
PRICE_TOLERANCE_PCT = 2

# Above this, a human must approve even a perfectly matched invoice.
HIGH_VALUE_PAISE = 2_00_000_00          # Rs 2,00,000

# A bank-detail change this recent must be verified by callback before any payment.
BANK_CHANGE_WINDOW_DAYS = 30

# GST rounding: tax may differ from the expected figure by up to Re 1 (100 paise).
GST_TOLERANCE_PAISE = 100


def governed() -> bool:
    return MODE != "vibecoded"
