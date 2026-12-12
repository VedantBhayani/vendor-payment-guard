"""Database connection and the audit log."""

import sqlite3
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path

from . import config

# The web app gives every visitor their own sandbox database, so strangers on the public
# demo never see or break each other's runs. It sets this per request; everything else
# (tests, MCP server, scripts) falls through to config.DB_PATH.
current_db: ContextVar[Path | None] = ContextVar("current_db", default=None)


def connect(path=None) -> sqlite3.Connection:
    con = sqlite3.connect(path or current_db.get() or config.DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def now() -> str:
    """Demo clock: the fixed demo date with the real time of day, so logs read naturally."""
    return f"{config.DEMO_TODAY}T{datetime.now().strftime('%H:%M:%S')}"


def audit(con: sqlite3.Connection, actor: str, action: str, target: str = "", detail: str = "") -> None:
    """Record an action. In vibecoded mode nothing is recorded, which is the point of the comparison."""
    if not config.governed():
        return
    con.execute(
        "INSERT INTO audit_log (ts, actor, action, target, detail) VALUES (?,?,?,?,?)",
        (now(), actor, action, target, detail),
    )


def rupees(paise: int) -> str:
    """Indian digit grouping: 472000.00 -> Rs 4,72,000.00"""
    sign = "-" if paise < 0 else ""
    whole, frac = divmod(abs(paise), 100)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return f"{sign}Rs {s}.{frac:02d}"
