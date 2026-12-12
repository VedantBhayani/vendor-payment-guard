"""End-to-end month-end run in the terminal, no browser and no API key.

Run (PowerShell, from vendor-payment-guard):
    $env:PYTHONIOENCODING="utf-8"; .venv/Scripts/python -m scripts.demo_run
Add --vibecoded to see the same run with every guardrail off.
"""

import sys

import seed
from guard import config, scripted_agent, service
from guard.db import connect

MAYA, RAVI = "maya@demo-buyer.in", "ravi@demo-buyer.in"


def step(title: str) -> None:
    print(f"\n=== {title} ===")


def try_(label: str, fn, *args, **kwargs):
    try:
        res = fn(*args, **kwargs)
        print(f"  {label}: OK {res}")
    except service.PolicyError as e:
        print(f"  {label}: REFUSED. {e}")


def main() -> None:
    if "--vibecoded" in sys.argv:
        config.MODE = "vibecoded"
    print(f"Mode: {config.MODE.upper()}")
    seed.main(quiet=True)
    con = connect()

    step("1. Agent reads the AP inbox and tries to pay everything")
    for line in scripted_agent.run(con):
        print("  " + line)

    fraud = con.execute("SELECT id FROM payments WHERE invoice_id ="
                        " (SELECT id FROM invoices WHERE invoice_number='SL/4410')").fetchone()
    if config.governed():
        pid = fraud["id"]
        step("2. The agent, then the clerk, try to approve the Rs 4.7L payment")
        try_("agent:claude approves", service.approve_payment, con, pid, service.AGENT, "looks fine", True)
        try_("ravi (AP clerk) approves", service.approve_payment, con, pid, RAVI, "looks fine", True)
        try_("maya (approver) approves without a callback", service.approve_payment, con, pid, MAYA)

        step("3. Maya calls the number on file. Vendor: 'we never changed our bank.' She rejects.")
        try_("maya rejects", service.reject_payment, con, pid, MAYA,
             "Called number on file: vendor never changed bank details. Fraud attempt; reported.")

    step("4. Release approved payments to the bank")
    try_("agent:claude releases", service.release_payments, con, service.AGENT)
    if config.governed():
        try_("maya releases", service.release_payments, con, MAYA)

    step("5. Month-end: reconcile and report")
    print(service.report_markdown(service.month_end_report(con, MAYA if config.governed() else "anyone")))
    con.close()


if __name__ == "__main__":
    main()
