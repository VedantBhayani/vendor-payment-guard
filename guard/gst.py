"""GSTIN validation and GST arithmetic."""

import re

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# 2-digit state, 5 letters + 4 digits + 1 letter (PAN), entity char, 'Z', check char
GSTIN_PATTERN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


def checksum(first14: str) -> str:
    """Check character of a GSTIN (Luhn mod 36).

    Each of the first 14 characters becomes a number 0-35; every second one is doubled.
    Each product is folded back into base 36 (quotient + remainder) and summed.
    The check character is whatever brings that sum up to a multiple of 36.
    Any single mistyped character breaks it.
    """
    total = 0
    for i, ch in enumerate(first14):
        product = CHARS.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return CHARS[(36 - total % 36) % 36]


def make_gstin(state: str, pan: str, entity: str = "1") -> str:
    first14 = f"{state}{pan}{entity}Z"
    return first14 + checksum(first14)


def is_valid_gstin(gstin: str) -> bool:
    """Format and checksum only. Only the GST portal can confirm a GSTIN is actually registered."""
    return bool(GSTIN_PATTERN.match(gstin)) and checksum(gstin[:14]) == gstin[14]


def expected_tax(taxable: int, rate: int, inter_state: bool) -> tuple[int, int, int]:
    """Correct (cgst, sgst, igst) in paise.

    Supplier and buyer in the same state: CGST + SGST, each half the rate.
    Different states: IGST at the full rate.
    """
    if inter_state:
        return 0, 0, (taxable * rate + 50) // 100
    half = (taxable * rate + 100) // 200
    return half, half, 0
