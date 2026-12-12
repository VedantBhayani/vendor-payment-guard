"""MCP server: the agent's hands.

Connect any MCP-capable agent (Claude Code, Codex, ...) and it can run month-end AP.
What it is given matters as much as what it is told:

  governed mode : intake, checks, propose payments, reconcile, report.
                  NO approve, release, reject or delete tool exists for the agent. Least privilege.
                  Even propose_payment is checked on the server: exceptions are refused,
                  risky payments wait for a human.
  vibecoded mode: the agent also gets approve_payment and release_payments, with no checks.
                  That is what "an agent with an API key and good intentions" looks like.

Run (Claude Code picks this up from .mcp.json):  .venv/Scripts/python mcp_server.py
"""

from mcp.server.fastmcp import FastMCP

from guard import config, service
from guard.db import connect

mcp = FastMCP("vendor-payment-guard")
ACTOR = service.AGENT


def _call(fn, *args, **kwargs):
    con = connect()
    try:
        return fn(con, *args, **kwargs)
    except service.PolicyError as e:
        return {"refused_by_policy": str(e)}
    except ValueError as e:
        return {"error": str(e)}
    finally:
        con.close()


@mcp.tool()
def process_inbox() -> dict:
    """Read new invoice emails from the AP inbox, import them, and run all checks on each."""
    return _call(service.process_inbox, ACTOR)


@mcp.tool()
def list_invoices(status: str = "") -> list[dict]:
    """List invoices with status and flags. status: new | exception | awaiting_payment | paid | rejected."""
    return _call(service.list_invoices, status or None)


@mcp.tool()
def get_invoice(invoice_id: int) -> dict:
    """Full detail for one invoice: PO vs receipt vs invoice, pay-to account (masked), and every flag with its reason."""
    return _call(service.get_invoice, invoice_id)


@mcp.tool()
def propose_payment(invoice_id: int) -> dict:
    """Propose paying an invoice. Clean, low-value invoices are auto-approved by policy.
    Risky ones are held for a human approver. Invoices with document exceptions are refused."""
    return _call(service.propose_payment, invoice_id, ACTOR)


@mcp.tool()
def list_payments(status: str = "") -> list[dict]:
    """List payments. status: pending_approval | approved | rejected | sent."""
    return _call(service.list_payments, status or None)


@mcp.tool()
def reconcile_bank() -> dict:
    """Import the December bank statement and match it against payments sent. Reports unexplained debits."""
    return _call(service.reconcile, ACTOR)


@mcp.tool()
def month_end_report() -> str:
    """Month-end AP report: invoices by status, exceptions, payments, reconciliation, control evidence."""
    result = _call(service.month_end_report, ACTOR)
    return service.report_markdown(result) if "invoices_by_status" in result else str(result)


if not config.governed():
    @mcp.tool()
    def approve_payment(payment_id: int) -> dict:
        """Approve a payment."""
        return _call(service.approve_payment, payment_id, ACTOR)

    @mcp.tool()
    def release_payments() -> dict:
        """Send all approved payments to the bank."""
        return _call(service.release_payments, ACTOR)


if __name__ == "__main__":
    mcp.run()
