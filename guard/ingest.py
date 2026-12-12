"""Bring data in from where finance teams actually keep it: spreadsheets, email, bank statements."""

import csv
import sqlite3
from decimal import Decimal
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from io import StringIO
from pathlib import Path

from .db import audit


def to_paise(value: str) -> int:
    """'53100.00' -> 5310000. Decimal, not float, so '0.1' stays exactly 0.1."""
    return int(Decimal(value or "0") * 100)


def load_erp_exports(con: sqlite3.Connection, folder: Path) -> dict[str, int]:
    """Load vendor master, purchase orders and goods receipts from ERP CSV exports."""
    with (folder / "vendors.csv").open(encoding="utf-8") as f:
        vendors = list(csv.DictReader(f))
    for r in vendors:
        con.execute(
            "INSERT INTO vendors (id, name, gstin, state_code, email_domain, phone_on_file,"
            " bank_account, ifsc, bank_changed_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (int(r["vendor_id"]), r["name"], r["gstin"], r["state_code"], r["email_domain"],
             r["phone_on_file"], r["bank_account"], r["ifsc"], r["bank_changed_at"] or None),
        )
    with (folder / "purchase_orders.csv").open(encoding="utf-8") as f:
        pos = list(csv.DictReader(f))
    for r in pos:
        con.execute(
            "INSERT INTO purchase_orders VALUES (?,?,?,?,?,?,?)",
            (int(r["po_id"]), r["po_number"], int(r["vendor_id"]), r["item"], int(r["qty"]),
             to_paise(r["unit_price"]), int(r["gst_rate"])),
        )
    with (folder / "goods_receipts.csv").open(encoding="utf-8") as f:
        grns = list(csv.DictReader(f))
    for r in grns:
        con.execute(
            "INSERT INTO goods_receipts (grn_number, po_id, qty_received) VALUES (?,?,?)",
            (r["grn_number"], int(r["po_id"]), int(r["qty_received"])),
        )
    return {"vendors": len(vendors), "purchase_orders": len(pos), "goods_receipts": len(grns)}


def parse_invoice_email(raw: bytes) -> dict:
    """Pull the invoice out of an email: sender, Message-ID, and the CSV attachment's row."""
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    attachment = next(
        (part for part in msg.iter_attachments() if part.get_filename(" ").lower().endswith(".csv")),
        None,
    )
    if attachment is None:
        raise ValueError("no CSV invoice attached")
    row = next(csv.DictReader(StringIO(attachment.get_content())))
    body = msg.get_body(preferencelist=("plain",))
    return {
        "message_id": msg["Message-ID"],
        "sender": parseaddr(msg["From"])[1].lower(),
        "subject": str(msg["Subject"]),
        "email_body": body.get_content().strip() if body else "",
        **row,
    }


def ingest_inbox(con: sqlite3.Connection, folder: Path, actor: str) -> dict:
    """Import every invoice email not seen before. Safe to run again: Message-ID is unique."""
    imported, skipped, failed = [], [], []
    for path in sorted(folder.glob("*.eml")):
        try:
            inv = parse_invoice_email(path.read_bytes())
        except (ValueError, StopIteration, KeyError) as e:
            failed.append(f"{path.name}: {e}")
            audit(con, actor, "ingest_failed", path.name, str(e))
            continue
        if con.execute("SELECT 1 FROM invoices WHERE message_id = ?", (inv["message_id"],)).fetchone():
            skipped.append(path.name)
            continue
        po = con.execute("SELECT id, vendor_id FROM purchase_orders WHERE po_number = ?",
                         (inv["po_number"],)).fetchone()
        cur = con.execute(
            "INSERT INTO invoices (message_id, sender, subject, email_body, invoice_number, vendor_id, po_id,"
            " gstin_on_invoice, qty, unit_price_paise, taxable_paise, cgst_paise, sgst_paise,"
            " igst_paise, total_paise, invoice_date) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (inv["message_id"], inv["sender"], inv["subject"], inv["email_body"], inv["invoice_number"],
             po["vendor_id"] if po else None, po["id"] if po else None, inv["gstin"],
             int(inv["qty"]), to_paise(inv["unit_price"]), to_paise(inv["taxable"]),
             to_paise(inv["cgst"]), to_paise(inv["sgst"]), to_paise(inv["igst"]),
             to_paise(inv["total"]), inv["invoice_date"]),
        )
        imported.append(inv["invoice_number"])
        audit(con, actor, "ingest_invoice", f"invoice:{cur.lastrowid}",
              f"{inv['invoice_number']} from {inv['sender']}")
    con.commit()
    return {"imported": imported, "already_seen": skipped, "failed": failed}


def import_bank_statement(con: sqlite3.Connection, path: Path, actor: str) -> int:
    """Load statement lines. Re-importing the same file adds nothing (UNIQUE on each line)."""
    added = 0
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            cur = con.execute(
                "INSERT OR IGNORE INTO bank_lines (txn_date, narration, debit_paise, credit_paise)"
                " VALUES (?,?,?,?)",
                (r["date"], r["narration"], to_paise(r["debit"]), to_paise(r["credit"])),
            )
            added += cur.rowcount
    audit(con, actor, "import_bank_statement", path.name, f"{added} new lines")
    con.commit()
    return added
