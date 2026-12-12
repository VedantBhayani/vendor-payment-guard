-- Vendor Payment Guard: database schema
-- All money is INTEGER paise (1 rupee = 100 paise). Floats can't represent 0.1 exactly; integers never drift.

-- Vendor master, loaded from the ERP's spreadsheet export.
CREATE TABLE vendors (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    gstin            TEXT NOT NULL,          -- 15 chars; first 2 digits = state code
    state_code       TEXT NOT NULL,          -- '24' Gujarat, '27' Maharashtra
    email_domain     TEXT NOT NULL,          -- invoices should come from this domain
    phone_on_file    TEXT NOT NULL,          -- the ONLY number to use for callback verification
    bank_account     TEXT NOT NULL,
    ifsc             TEXT NOT NULL,
    bank_changed_at  TEXT,                   -- last change to bank details (NULL = never)
    bank_verified_at TEXT,                   -- when a human confirmed that change by callback
    bank_verified_by TEXT
);

-- Document 1 of the three-way match: what we agreed to buy, at what price.
CREATE TABLE purchase_orders (
    id               INTEGER PRIMARY KEY,
    po_number        TEXT NOT NULL UNIQUE,
    vendor_id        INTEGER NOT NULL REFERENCES vendors(id),
    item             TEXT NOT NULL,
    qty              INTEGER NOT NULL,
    unit_price_paise INTEGER NOT NULL,
    gst_rate         INTEGER NOT NULL        -- percent
);

-- Document 2: what actually arrived.
CREATE TABLE goods_receipts (
    id           INTEGER PRIMARY KEY,
    grn_number   TEXT NOT NULL UNIQUE,
    po_id        INTEGER NOT NULL REFERENCES purchase_orders(id),
    qty_received INTEGER NOT NULL
);

-- Document 3: what the vendor asks us to pay. Arrives by email.
CREATE TABLE invoices (
    id               INTEGER PRIMARY KEY,
    message_id       TEXT NOT NULL UNIQUE,   -- email Message-ID: re-reading the inbox never double-imports
    sender           TEXT NOT NULL,
    subject          TEXT NOT NULL DEFAULT '',
    email_body       TEXT NOT NULL DEFAULT '',  -- untrusted text from outside the company
    invoice_number   TEXT NOT NULL,          -- NOT unique on purpose: duplicates must be catchable
    vendor_id        INTEGER REFERENCES vendors(id),
    po_id            INTEGER REFERENCES purchase_orders(id),
    gstin_on_invoice TEXT NOT NULL,
    qty              INTEGER NOT NULL,
    unit_price_paise INTEGER NOT NULL,
    taxable_paise    INTEGER NOT NULL,
    cgst_paise       INTEGER NOT NULL,
    sgst_paise       INTEGER NOT NULL,
    igst_paise       INTEGER NOT NULL,
    total_paise      INTEGER NOT NULL,
    invoice_date     TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'new',  -- new | exception | awaiting_payment | paid | rejected
    flags            TEXT NOT NULL DEFAULT '[]'    -- JSON list of rule results
);

-- Maker-checker: proposed_by (maker) and approved_by (checker) must differ.
CREATE TABLE payments (
    id              INTEGER PRIMARY KEY,
    invoice_id      INTEGER NOT NULL REFERENCES invoices(id),
    amount_paise    INTEGER NOT NULL,
    status          TEXT NOT NULL,          -- pending_approval | approved | rejected | sent
    proposed_by     TEXT NOT NULL,
    approved_by     TEXT,
    approval_note   TEXT,
    approval_lock   TEXT,                   -- hash of amount + payee + bank account at approval time
    idempotency_key TEXT NOT NULL UNIQUE,   -- one payment per invoice, ever, even on retries
    created_at      TEXT NOT NULL,
    sent_at         TEXT
);

-- Bank statement lines, imported for reconciliation.
CREATE TABLE bank_lines (
    id           INTEGER PRIMARY KEY,
    txn_date     TEXT NOT NULL,
    narration    TEXT NOT NULL,
    debit_paise  INTEGER NOT NULL DEFAULT 0,
    credit_paise INTEGER NOT NULL DEFAULT 0,
    UNIQUE (txn_date, narration, debit_paise, credit_paise)
);

-- Every action by anyone. Append-only, enforced by the database itself.
CREATE TABLE audit_log (
    id     INTEGER PRIMARY KEY,
    ts     TEXT NOT NULL,
    actor  TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    detail TEXT
);

CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
