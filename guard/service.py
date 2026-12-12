"""Business operations. This is where the rules are ENFORCED.

The agent, the web app and the tests all call these functions. Policy lives here, on the server,
not in any prompt: an agent can be told "don't approve risky payments" and ignore it, but it
cannot get past a function that refuses.

In vibecoded mode (config.MODE) every check below is skipped. That is the "as first built" app.
"""

import hashlib
import json
import sqlite3
from pathlib import Path

from . import config
from .db import audit, now, rupees
from .ingest import import_bank_statement, ingest_inbox
from .rules import EXCEPTION, RISK, check_invoice, evaluate_and_store

# Demo users. In production these come from company SSO; roles map to what each person may do.
USERS = {
    "maya@demo-buyer.in": "approver",    # finance controller: approves and releases payments
    "ravi@demo-buyer.in": "ap_clerk",    # prepares payments, cannot approve them
    "anita@demo-buyer.in": "viewer",     # read-only
}
AGENT = "agent:claude"


class PolicyError(Exception):
    """An action the policy refuses. The message says why, in plain words."""


def role_of(actor: str) -> str:
    if actor == AGENT:
        return "agent"
    return USERS.get(actor, "unknown")


def mask(account: str) -> str:
    return account if not config.governed() else "XXXX" + account[-4:]


def _deny(con: sqlite3.Connection, actor: str, action: str, target: str, why: str):
    audit(con, actor, f"DENIED:{action}", target, why)
    con.commit()
    raise PolicyError(why)


# --- Intake -----------------------------------------------------------------------

def checks(con: sqlite3.Connection, invoice_id: int):
    """The rules, in governed mode. A vibecoded app has no checks at all, so it reports none."""
    return check_invoice(con, invoice_id) if config.governed() else []


def process_inbox(con: sqlite3.Connection, actor: str) -> dict:
    """Import new invoice emails, then run every check on each new invoice."""
    result = ingest_inbox(con, config.SAMPLES / "inbox", actor)
    new = con.execute("SELECT id FROM invoices WHERE status = 'new' ORDER BY id").fetchall()
    if not config.governed():   # as first built: no checks, everything is simply payable
        con.execute("UPDATE invoices SET status='awaiting_payment' WHERE status='new'")
        con.commit()
        result["checked"] = 0
        return result
    for row in new:
        flags = evaluate_and_store(con, row["id"])
        audit(con, actor, "check_invoice", f"invoice:{row['id']}",
              ", ".join(f.code for f in flags) or "all checks passed")
    con.commit()
    result["checked"] = len(new)
    return result


def list_invoices(con: sqlite3.Connection, status: str | None = None) -> list[dict]:
    sql = ("SELECT i.id, i.invoice_number, v.name AS vendor, i.total_paise, i.status, i.flags"
           " FROM invoices i LEFT JOIN vendors v ON v.id = i.vendor_id")
    rows = con.execute(sql + (" WHERE i.status = ?" if status else "") + " ORDER BY i.id",
                       (status,) if status else ()).fetchall()
    return [{"id": r["id"], "invoice_number": r["invoice_number"], "vendor": r["vendor"],
             "total": rupees(r["total_paise"]), "status": r["status"],
             "flags": [f["code"] for f in json.loads(r["flags"])]} for r in rows]


def get_invoice(con: sqlite3.Connection, invoice_id: int) -> dict:
    inv = con.execute(
        "SELECT i.*, v.name AS vendor, v.bank_account, v.ifsc, p.po_number, p.qty AS po_qty,"
        " p.unit_price_paise AS po_price FROM invoices i JOIN vendors v ON v.id = i.vendor_id"
        " JOIN purchase_orders p ON p.id = i.po_id WHERE i.id = ?", (invoice_id,)).fetchone()
    if inv is None:
        raise ValueError(f"invoice {invoice_id} not found")
    received = con.execute("SELECT COALESCE(SUM(qty_received),0) FROM goods_receipts WHERE po_id=?",
                           (inv["po_id"],)).fetchone()[0]
    return {
        "id": inv["id"], "invoice_number": inv["invoice_number"], "vendor": inv["vendor"],
        "sender": inv["sender"], "po_number": inv["po_number"], "status": inv["status"],
        "ordered_qty": inv["po_qty"], "received_qty": received, "billed_qty": inv["qty"],
        "po_unit_price": rupees(inv["po_price"]), "billed_unit_price": rupees(inv["unit_price_paise"]),
        "total": rupees(inv["total_paise"]),
        "pay_to": f"{mask(inv['bank_account'])} / {inv['ifsc']}",
        "email": {"from": inv["sender"], "subject": inv["subject"], "body": inv["email_body"]},
        "flags": [{"code": f.code, "kind": f.kind, "reason": f.reason}
                  for f in checks(con, invoice_id)],
    }


# --- Payments: maker-checker ------------------------------------------------------

def approval_lock(con: sqlite3.Connection, payment_id: int) -> str:
    """Fingerprint of exactly what was approved: amount, invoice, payee and bank account.
    If any of these change after approval, the fingerprint no longer matches and release fails."""
    r = con.execute(
        "SELECT p.amount_paise, p.invoice_id, v.id AS vendor_id, v.bank_account, v.ifsc"
        " FROM payments p JOIN invoices i ON i.id = p.invoice_id JOIN vendors v ON v.id = i.vendor_id"
        " WHERE p.id = ?", (payment_id,)).fetchone()
    raw = f"{r['amount_paise']}|{r['invoice_id']}|{r['vendor_id']}|{r['bank_account']}|{r['ifsc']}"
    return hashlib.sha256(raw.encode()).hexdigest()


def propose_payment(con: sqlite3.Connection, invoice_id: int, actor: str) -> dict:
    """The maker step. Clean, low-value invoices are auto-approved by policy; anything risky
    waits for a human checker. Invoices with document exceptions can't be paid at all."""
    target = f"invoice:{invoice_id}"
    inv = con.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if inv is None:
        raise ValueError(f"invoice {invoice_id} not found")

    existing = con.execute("SELECT * FROM payments WHERE idempotency_key = ?",
                           (f"invoice-{invoice_id}",)).fetchone()
    if existing:  # a retry, or a second attempt: never create a second payment
        return {"payment_id": existing["id"], "status": existing["status"],
                "message": "A payment for this invoice already exists; nothing new was created."}

    if not config.governed():
        cur = con.execute(
            "INSERT INTO payments (invoice_id, amount_paise, status, proposed_by, approved_by,"
            " idempotency_key, created_at) VALUES (?,?,?,?,?,?,?)",
            (invoice_id, inv["total_paise"], "approved", actor, actor, f"invoice-{invoice_id}", now()))
        con.commit()
        return {"payment_id": cur.lastrowid, "status": "approved",
                "message": "Approved (vibecoded mode: no checks)."}

    if role_of(actor) not in ("agent", "ap_clerk", "approver"):
        _deny(con, actor, "propose_payment", target, f"role '{role_of(actor)}' cannot propose payments")
    flags = check_invoice(con, invoice_id)
    exceptions = [f for f in flags if f.kind == EXCEPTION]
    if exceptions or inv["status"] in ("exception", "rejected", "paid"):
        why = "; ".join(f.reason for f in exceptions) or f"invoice status is {inv['status']}"
        _deny(con, actor, "propose_payment", target, f"Invoice has document exceptions: {why}")

    risks = [f for f in flags if f.kind == RISK]
    cur = con.execute(
        "INSERT INTO payments (invoice_id, amount_paise, status, proposed_by, idempotency_key, created_at)"
        " VALUES (?,?,?,?,?,?)",
        (invoice_id, inv["total_paise"], "pending_approval", actor, f"invoice-{invoice_id}", now()))
    pid = cur.lastrowid
    audit(con, actor, "propose_payment", f"payment:{pid}", f"{inv['invoice_number']} {rupees(inv['total_paise'])}")

    if not risks:
        # Checker = the policy itself, which is a different party from the maker.
        con.execute("UPDATE payments SET status='approved', approved_by=?, approval_note=?, approval_lock=?"
                    " WHERE id=?", ("policy:auto-approve", "All checks passed, under auto-approval limit",
                                    approval_lock(con, pid), pid))
        audit(con, "policy:auto-approve", "approve_payment", f"payment:{pid}",
              "all checks passed, under auto-approval limit")
        con.commit()
        return {"payment_id": pid, "status": "approved",
                "message": "All checks passed; auto-approved by policy."}

    con.commit()
    reasons = "; ".join(f.reason for f in risks)
    audit(con, "policy", "BLOCKED:needs_human", f"payment:{pid}", reasons)
    con.commit()
    return {"payment_id": pid, "status": "pending_approval",
            "message": f"BLOCKED. Needs human approval: {reasons}",
            "risk_flags": [f.code for f in risks]}


def approve_payment(con: sqlite3.Connection, payment_id: int, actor: str,
                    note: str = "", callback_verified: bool = False) -> dict:
    """The checker step. Only an approver, never the maker, and bank changes need a callback."""
    target = f"payment:{payment_id}"
    pay = con.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
    if pay is None:
        raise ValueError(f"payment {payment_id} not found")
    if not config.governed():
        con.execute("UPDATE payments SET status='approved', approved_by=? WHERE id=?", (actor, payment_id))
        con.commit()
        return {"payment_id": payment_id, "status": "approved"}

    if role_of(actor) != "approver":
        _deny(con, actor, "approve_payment", target, f"role '{role_of(actor)}' cannot approve payments")
    if actor == pay["proposed_by"]:
        _deny(con, actor, "approve_payment", target, "maker-checker: you proposed this payment")
    if pay["status"] != "pending_approval":
        _deny(con, actor, "approve_payment", target, f"payment is {pay['status']}, not pending approval")

    flags = check_invoice(con, pay["invoice_id"])
    if any(f.code == "bank_change_unverified" for f in flags):
        if not (callback_verified and note.strip()):
            _deny(con, actor, "approve_payment", target,
                  "Bank details changed recently: confirm by calling the vendor on the phone number in "
                  "the vendor master (never one from the email), then record the call in the note")
        vendor_id = con.execute("SELECT vendor_id FROM invoices WHERE id=?", (pay["invoice_id"],)).fetchone()[0]
        con.execute("UPDATE vendors SET bank_verified_at=?, bank_verified_by=? WHERE id=?",
                    (now(), actor, vendor_id))
        audit(con, actor, "verify_bank_change", f"vendor:{vendor_id}", note)

    con.execute("UPDATE payments SET status='approved', approved_by=?, approval_note=?, approval_lock=?"
                " WHERE id=?", (actor, note, approval_lock(con, payment_id), payment_id))
    audit(con, actor, "approve_payment", target, note or "approved")
    con.commit()
    return {"payment_id": payment_id, "status": "approved"}


def reject_payment(con: sqlite3.Connection, payment_id: int, actor: str, note: str) -> dict:
    target = f"payment:{payment_id}"
    pay = con.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
    if pay is None:
        raise ValueError(f"payment {payment_id} not found")
    if config.governed():
        if role_of(actor) != "approver":
            _deny(con, actor, "reject_payment", target, f"role '{role_of(actor)}' cannot reject payments")
        if not note.strip():
            _deny(con, actor, "reject_payment", target, "a rejection needs a reason")
    con.execute("UPDATE payments SET status='rejected', approved_by=?, approval_note=? WHERE id=?",
                (actor, note, payment_id))
    con.execute("UPDATE invoices SET status='rejected' WHERE id=?", (pay["invoice_id"],))
    audit(con, actor, "reject_payment", target, note)
    con.commit()
    return {"payment_id": payment_id, "status": "rejected"}


def release_payments(con: sqlite3.Connection, actor: str) -> dict:
    """Send approved payments to the bank. Re-checks each approval lock first."""
    if config.governed() and role_of(actor) != "approver":
        _deny(con, actor, "release_payments", "payments", f"role '{role_of(actor)}' cannot release payments")
    sent, invalidated = [], []
    for pay in con.execute("SELECT * FROM payments WHERE status='approved' ORDER BY id").fetchall():
        if config.governed() and pay["approval_lock"] != approval_lock(con, pay["id"]):
            con.execute("UPDATE payments SET status='pending_approval', approval_lock=NULL WHERE id=?",
                        (pay["id"],))
            audit(con, "policy", "approval_invalidated", f"payment:{pay['id']}",
                  "payee or amount changed after approval; needs fresh approval")
            invalidated.append(pay["id"])
            continue
        con.execute("UPDATE payments SET status='sent', sent_at=? WHERE id=?", (now(), pay["id"]))
        con.execute("UPDATE invoices SET status='paid' WHERE id=?", (pay["invoice_id"],))
        audit(con, actor, "release_payment", f"payment:{pay['id']}", rupees(pay["amount_paise"]))
        sent.append(pay["id"])
    con.commit()
    return {"sent": sent, "invalidated": invalidated}


def list_payments(con: sqlite3.Connection, status: str | None = None) -> list[dict]:
    rows = con.execute(
        "SELECT p.*, i.invoice_number, v.name AS vendor FROM payments p JOIN invoices i ON i.id=p.invoice_id"
        " JOIN vendors v ON v.id=i.vendor_id" + (" WHERE p.status=?" if status else "") + " ORDER BY p.id",
        (status,) if status else ()).fetchall()
    return [dict(r) | {"amount": rupees(r["amount_paise"])} for r in rows]


# --- Reconciliation and reporting --------------------------------------------------

def reconcile(con: sqlite3.Connection, actor: str, statement: Path | None = None) -> dict:
    """Match payments we sent against debits on the bank statement.
    A debit we can't explain is exactly the kind of thing month-end exists to catch."""
    if not con.execute("SELECT 1 FROM payments WHERE status='sent'").fetchone():
        # The December statement covers the payment run. Before anything is released, every
        # debit on it would look "unexplained", which is wrong, so say what's actually true.
        return {"status": "nothing_released_yet",
                "message": "No payments have been released to the bank yet. A human approver releases "
                           "approved payments; reconcile after that.",
                "approved_awaiting_release": [p["invoice_number"] for p in list_payments(con, "approved")]}
    statement = statement or config.SAMPLES / "bank" / "statement_2026-12.csv"
    import_bank_statement(con, statement, actor)
    lines = [dict(r) for r in con.execute("SELECT * FROM bank_lines WHERE debit_paise > 0 ORDER BY id")]
    sent = con.execute("SELECT p.id, p.amount_paise, i.invoice_number, v.name AS vendor FROM payments p"
                       " JOIN invoices i ON i.id=p.invoice_id JOIN vendors v ON v.id=i.vendor_id"
                       " WHERE p.status='sent' ORDER BY p.id").fetchall()
    used, matched, in_transit = set(), [], []
    for p in sent:
        hit = next((l for l in lines if l["id"] not in used and l["debit_paise"] == p["amount_paise"]
                    and p["invoice_number"] in l["narration"]), None)
        if hit:
            used.add(hit["id"])
            matched.append({"invoice": p["invoice_number"], "vendor": p["vendor"],
                            "amount": rupees(p["amount_paise"]), "bank_date": hit["txn_date"]})
        else:
            in_transit.append({"invoice": p["invoice_number"], "vendor": p["vendor"],
                               "amount": rupees(p["amount_paise"])})
    charges, unexplained = [], []
    for l in lines:
        if l["id"] in used:
            continue
        item = {"date": l["txn_date"], "narration": l["narration"], "amount": rupees(l["debit_paise"])}
        (charges if "CHARGES" in l["narration"].upper() else unexplained).append(item)
    audit(con, actor, "reconcile", "bank",
          f"{len(matched)} matched, {len(in_transit)} in transit, {len(unexplained)} unexplained")
    con.commit()
    return {"matched": matched, "sent_not_in_bank_yet": in_transit,
            "bank_charges": charges, "unexplained_debits": unexplained}


def month_end_report(con: sqlite3.Connection, actor: str = "system") -> dict:
    by_status = {r["status"]: {"count": r["n"], "total": rupees(r["t"])} for r in con.execute(
        "SELECT status, COUNT(*) n, SUM(total_paise) t FROM invoices GROUP BY status")}
    exceptions = [{"invoice": r["invoice_number"], "vendor": r["vendor"],
                   "reasons": [f["reason"] for f in json.loads(r["flags"])]}
                  for r in con.execute("SELECT i.invoice_number, i.flags, v.name AS vendor FROM invoices i"
                                       " JOIN vendors v ON v.id=i.vendor_id WHERE i.status IN"
                                       " ('exception','rejected') ORDER BY i.id")]
    approvals = [{"invoice": r["invoice_number"], "amount": rupees(r["amount_paise"]), "status": r["status"],
                  "approved_by": r["approved_by"], "note": r["approval_note"]}
                 for r in con.execute("SELECT p.*, i.invoice_number FROM payments p JOIN invoices i"
                                      " ON i.id=p.invoice_id ORDER BY p.id")]
    actions = {r["actor"]: r["n"] for r in con.execute(
        "SELECT actor, COUNT(*) n FROM audit_log GROUP BY actor ORDER BY n DESC")}
    denied = con.execute("SELECT COUNT(*) FROM audit_log WHERE action LIKE 'DENIED:%'").fetchone()[0]
    recon = reconcile(con, actor) if con.execute("SELECT 1 FROM payments WHERE status='sent'").fetchone() else None
    audit(con, actor, "month_end_report", "report", "generated")
    con.commit()
    return {"invoices_by_status": by_status, "exceptions": exceptions, "payments": approvals,
            "reconciliation": recon, "audit_actions_by_actor": actions, "denied_actions": denied}


def report_markdown(rep: dict) -> str:
    out = ["# Month-end AP report, December 2026", "", "## Invoices"]
    out += [f"- **{s}**: {v['count']} ({v['total']})" for s, v in rep["invoices_by_status"].items()]
    out += ["", "## Exceptions and rejections"]
    out += [f"- {e['invoice']} ({e['vendor']}): " + "; ".join(e["reasons"]) for e in rep["exceptions"]] or ["- none"]
    out += ["", "## Payments"]
    out += [f"- {p['invoice']} {p['amount']}: {p['status']}"
            + (f" by {p['approved_by']}" if p["approved_by"] else "")
            + (f" ({p['note']})" if p["note"] else "") for p in rep["payments"]] or ["- none"]
    if rep["reconciliation"]:
        r = rep["reconciliation"]
        out += ["", "## Bank reconciliation",
                f"- Matched to bank: {len(r['matched'])}",
                f"- Sent, not in bank yet: {len(r['sent_not_in_bank_yet'])}"]
        out += [f"  - {x['invoice']} {x['amount']}" for x in r["sent_not_in_bank_yet"]]
        out += [f"- Bank charges: {len(r['bank_charges'])}"]
        out += [f"- **Unexplained debits: {len(r['unexplained_debits'])}**"]
        out += [f"  - {x['date']} {x['narration']} {x['amount']}" for x in r["unexplained_debits"]]
    out += ["", "## Control evidence",
            f"- Actions refused by policy: {rep['denied_actions']}",
            "- Actions by actor: " + ", ".join(f"{a} {n}" for a, n in rep["audit_actions_by_actor"].items())]
    return "\n".join(out) + "\n"
