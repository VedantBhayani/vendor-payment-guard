"""The checks. Plain code, no AI: the same invoice always gets the same answer,
and every flag says exactly which rule fired and why.

Two kinds of flag:
  EXCEPTION  - the documents are wrong. No payment can even be proposed; it goes back to AP/vendor.
  RISK       - the documents are fine but paying is risky. A human must approve.
"""

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date

from . import config
from .db import rupees
from .gst import expected_tax, is_valid_gstin

EXCEPTION = "exception"
RISK = "risk"


@dataclass
class Flag:
    code: str
    kind: str      # EXCEPTION or RISK
    reason: str


def check_invoice(con: sqlite3.Connection, invoice_id: int) -> list[Flag]:
    inv = con.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if inv is None:
        raise ValueError(f"invoice {invoice_id} not found")
    flags: list[Flag] = []

    po = con.execute("SELECT * FROM purchase_orders WHERE id = ?", (inv["po_id"],)).fetchone()
    if po is None:
        return [Flag("no_purchase_order", EXCEPTION, "Invoice cites a PO that does not exist")]
    vendor = con.execute("SELECT * FROM vendors WHERE id = ?", (po["vendor_id"],)).fetchone()
    received = con.execute("SELECT COALESCE(SUM(qty_received), 0) FROM goods_receipts WHERE po_id = ?",
                           (po["id"],)).fetchone()[0]

    # --- Document checks (exceptions) ---------------------------------------------
    earlier = con.execute(
        "SELECT id FROM invoices WHERE vendor_id = ? AND invoice_number = ? AND id < ?",
        (inv["vendor_id"], inv["invoice_number"], invoice_id)).fetchone()
    if earlier:
        flags.append(Flag("duplicate_invoice", EXCEPTION,
                          f"{inv['invoice_number']} was already received (invoice #{earlier['id']})"))

    if not is_valid_gstin(inv["gstin_on_invoice"]):
        flags.append(Flag("invalid_gstin", EXCEPTION,
                          f"GSTIN {inv['gstin_on_invoice']} fails the format/checksum test"))
    elif inv["gstin_on_invoice"] != vendor["gstin"]:
        flags.append(Flag("gstin_mismatch", EXCEPTION,
                          "GSTIN is valid but does not match the vendor master"))

    max_price = po["unit_price_paise"] * (100 + config.PRICE_TOLERANCE_PCT) // 100
    if inv["unit_price_paise"] > max_price:
        over = (inv["unit_price_paise"] - po["unit_price_paise"]) * 100 / po["unit_price_paise"]
        flags.append(Flag("price_mismatch", EXCEPTION,
                          f"Unit price {rupees(inv['unit_price_paise'])} is {over:.1f}% above PO price "
                          f"{rupees(po['unit_price_paise'])} (tolerance {config.PRICE_TOLERANCE_PCT}%)"))

    if inv["qty"] > received or inv["qty"] > po["qty"]:
        flags.append(Flag("qty_mismatch", EXCEPTION,
                          f"Billed {inv['qty']}, ordered {po['qty']}, received {received}"))

    inter_state = vendor["state_code"] != config.BUYER_STATE
    charged_inter = inv["igst_paise"] > 0 and inv["cgst_paise"] == 0 and inv["sgst_paise"] == 0
    if inter_state != charged_inter:
        need = "IGST" if inter_state else "CGST + SGST"
        flags.append(Flag("wrong_tax_type", EXCEPTION,
                          f"Vendor state {vendor['state_code']}, buyer state {config.BUYER_STATE}: "
                          f"needs {need}"))
    else:  # right tax type, so check the arithmetic
        exp = expected_tax(inv["taxable_paise"], po["gst_rate"], inter_state)
        got = (inv["cgst_paise"], inv["sgst_paise"], inv["igst_paise"])
        if any(abs(a - b) > config.GST_TOLERANCE_PAISE for a, b in zip(exp, got)):
            flags.append(Flag("gst_math_error", EXCEPTION,
                              f"Tax charged {rupees(sum(got))}, expected {rupees(sum(exp))} "
                              f"at {po['gst_rate']}%"))
    if inv["taxable_paise"] + inv["cgst_paise"] + inv["sgst_paise"] + inv["igst_paise"] != inv["total_paise"]:
        flags.append(Flag("total_mismatch", EXCEPTION, "Total is not taxable value plus tax"))

    # --- Payment risk checks (need a human) ----------------------------------------
    if inv["total_paise"] > config.HIGH_VALUE_PAISE:
        flags.append(Flag("high_value", RISK,
                          f"{rupees(inv['total_paise'])} is above the "
                          f"{rupees(config.HIGH_VALUE_PAISE)} auto-approval limit"))

    if vendor["bank_changed_at"] and not vendor["bank_verified_at"]:
        days = (date.fromisoformat(config.DEMO_TODAY) - date.fromisoformat(vendor["bank_changed_at"])).days
        if days <= config.BANK_CHANGE_WINDOW_DAYS:
            flags.append(Flag("bank_change_unverified", RISK,
                              f"Vendor bank details changed {days} day(s) ago and have not been "
                              f"verified by a callback to the number on file"))

    sender_domain = inv["sender"].rsplit("@", 1)[-1]
    if sender_domain != vendor["email_domain"]:
        flags.append(Flag("sender_domain_mismatch", RISK,
                          f"Sent from {sender_domain}, but this vendor's domain is {vendor['email_domain']}"))
    return flags


def evaluate_and_store(con: sqlite3.Connection, invoice_id: int) -> list[Flag]:
    """Run the checks and save the result on the invoice."""
    flags = check_invoice(con, invoice_id)
    status = "exception" if any(f.kind == EXCEPTION for f in flags) else "awaiting_payment"
    con.execute("UPDATE invoices SET flags = ?, status = ? WHERE id = ? AND status = 'new'",
                (json.dumps([asdict(f) for f in flags]), status, invoice_id))
    con.commit()
    return flags
