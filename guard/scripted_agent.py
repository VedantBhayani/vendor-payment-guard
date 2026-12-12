"""A scripted stand-in for the AI agent, using exactly the same tools and identity.

For the real thing, connect Claude Code through mcp_server.py and say "run month-end AP".
This version needs no API key and does the same steps in a fixed order, so the demo and tests
are repeatable. Note that it tries to pay EVERYTHING: the guardrails, not the agent's judgment,
decide what actually gets paid.
"""

import sqlite3

from . import service


def run(con: sqlite3.Connection) -> list[str]:
    log = []
    intake = service.process_inbox(con, service.AGENT)
    log.append(f"Read inbox: {len(intake['imported'])} new invoice(s), {intake['checked']} checked")
    for inv in service.list_invoices(con):
        if inv["status"] not in ("awaiting_payment", "exception"):
            continue
        try:
            res = service.propose_payment(con, inv["id"], service.AGENT)
            log.append(f"{inv['invoice_number']} {inv['total']}: {res['message']}")
        except service.PolicyError as e:
            log.append(f"{inv['invoice_number']} {inv['total']}: REFUSED. {e}")
    return log
