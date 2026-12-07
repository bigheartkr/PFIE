"""Household ledger: members, accounts, holdings, transactions, transfers, reconciliation."""
from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date

from ...core.db import audit, tx

INCOME_TYPES = {"INCOME", "INTEREST", "DIVIDEND"}
EXPENSE_TYPES = {"EXPENSE", "FEE", "TAX"}
TRANSFER_TYPES = {"TRANSFER_IN", "TRANSFER_OUT"}
# sign the cash effect must have
_SIGN = {"DEPOSIT": 1, "WITHDRAW": -1, "TRANSFER_IN": 1, "TRANSFER_OUT": -1, "BUY": -1, "SELL": 1,
         "INTEREST": 1, "DIVIDEND": 1, "FEE": -1, "TAX": -1, "INCOME": 1, "EXPENSE": -1}


class LedgerError(ValueError):
    pass


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def add_member(conn, member_id: str, label: str, birth_year: int, birth_month: int = 1,
               retire_on: str | None = None, pension_start_on: str | None = None) -> str:
    with tx(conn):
        conn.execute("INSERT INTO members VALUES (?,?,?,?,?,?)",
                     (member_id, label, birth_year, birth_month, retire_on, pension_start_on))
        audit(conn, "create", "member", member_id)
    return member_id


def add_account(conn, account_id: str, institution: str, owner: str, account_type: str,
                restriction: str = "NONE", currency: str = "KRW", label: str | None = None) -> str:
    if account_type in ("PENSION_SAVINGS", "IRP") and restriction == "NONE":
        restriction = "PENSION_LOCKED"
    with tx(conn):
        conn.execute("INSERT INTO accounts VALUES (?,?,?,?,?,?,?)",
                     (account_id, institution, owner, account_type, currency, restriction, label))
        audit(conn, "create", "account", account_id)
    return account_id


def add_holding(conn, *, account_id: str, instrument_id: str, kind: str, principal_krw: int,
                valuation_krw: int | None = None, valued_on: str | None = None, maturity_on: str | None = None,
                rate: str | None = None, principal_protected: bool | None = None,
                deposit_protected: bool | None = None, quantity: str | None = None,
                product_key: str | None = None, holding_id: str | None = None) -> str:
    hid = holding_id or _id("h")
    with tx(conn):
        conn.execute(
            "INSERT INTO holdings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (hid, account_id, instrument_id, kind, principal_krw, quantity,
             principal_krw if valuation_krw is None else valuation_krw, valued_on, maturity_on, rate,
             None if principal_protected is None else int(principal_protected),
             None if deposit_protected is None else int(deposit_protected), product_key))
        audit(conn, "create", "holding", hid)
    return hid


def record_transaction(conn, *, account_id: str, txn_on: str, type: str, amount_krw: int,
                       fee_krw: int = 0, tax_krw: int = 0, category: str | None = None,
                       memo: str | None = None, transfer_id: str | None = None, holding_id: str | None = None,
                       cost_basis_krw: int | None = None, import_hash: str | None = None,
                       txn_id: str | None = None) -> str | None:
    """amount_krw: positive magnitude or signed; normalised to the type's sign.

    Returns txn_id, or None if ``import_hash`` already exists (duplicate import).
    """
    if type not in _SIGN:
        raise LedgerError(f"unknown type {type}")
    if type in TRANSFER_TYPES and not transfer_id:
        raise LedgerError("transfers must be recorded with record_transfer (transfer_id)")
    if fee_krw < 0 or tax_krw < 0:
        raise LedgerError("fee/tax must be >= 0")
    date.fromisoformat(txn_on)
    amt = abs(int(amount_krw)) * _SIGN[type]
    tid = txn_id or _id("t")
    with tx(conn):
        cur = conn.execute(
            """INSERT OR IGNORE INTO transactions(txn_id, account_id, txn_on, type, amount_krw, fee_krw, tax_krw,
               category, transfer_id, holding_id, cost_basis_krw, import_hash, memo)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (tid, account_id, txn_on, type, amt, fee_krw, tax_krw, category, transfer_id, holding_id,
             cost_basis_krw, import_hash, memo))
        if cur.rowcount == 0:
            return None
    return tid


def record_transfer(conn, *, from_account: str, to_account: str, amount_krw: int, txn_on: str,
                    fee_krw: int = 0, memo: str | None = None) -> str:
    """Internal transfer = two legs sharing transfer_id (never income/expense)."""
    if from_account == to_account:
        raise LedgerError("same account")
    if amount_krw <= 0:
        raise LedgerError("amount must be positive")
    trid = _id("tr")
    with tx(conn):
        record_transaction(conn, account_id=from_account, txn_on=txn_on, type="TRANSFER_OUT",
                           amount_krw=amount_krw, fee_krw=fee_krw, transfer_id=trid, memo=memo)
        record_transaction(conn, account_id=to_account, txn_on=txn_on, type="TRANSFER_IN",
                           amount_krw=amount_krw, transfer_id=trid, memo=memo)
    return trid


def cash_balance(conn, account_id: str, as_of: str | None = None) -> int:
    """Latest balance snapshot (<= as_of) + transactions after it."""
    as_of = as_of or "9999-12-31"
    snap = conn.execute(
        "SELECT as_of, balance_krw FROM balance_snapshots WHERE account_id=? AND as_of<=? ORDER BY as_of DESC LIMIT 1",
        (account_id, as_of)).fetchone()
    base, after = (snap["balance_krw"], snap["as_of"]) if snap else (0, "0000-00-00")
    s = conn.execute(
        "SELECT COALESCE(SUM(amount_krw - fee_krw - tax_krw),0) FROM transactions "
        "WHERE account_id=? AND txn_on>? AND txn_on<=?", (account_id, after, as_of)).fetchone()[0]
    return base + s


@dataclass
class FlowSummary:
    income: int
    expense: int
    transfers_excluded: int
    fees: int
    taxes: int


def income_expense(conn, start: str, end: str) -> FlowSummary:
    rows = conn.execute("SELECT type, amount_krw, fee_krw, tax_krw FROM transactions WHERE txn_on BETWEEN ? AND ?",
                        (start, end)).fetchall()
    inc = exp = trn = fees = taxes = 0
    for r in rows:
        fees += r["fee_krw"] + (abs(r["amount_krw"]) if r["type"] == "FEE" else 0)
        taxes += r["tax_krw"] + (abs(r["amount_krw"]) if r["type"] == "TAX" else 0)
        if r["type"] in TRANSFER_TYPES:
            trn += abs(r["amount_krw"])
            exp += r["fee_krw"]  # transfer fee is a real expense
        elif r["type"] in INCOME_TYPES:
            inc += r["amount_krw"]
            exp += r["fee_krw"] + r["tax_krw"]
        elif r["type"] in EXPENSE_TYPES:
            exp += abs(r["amount_krw"]) + r["fee_krw"] + r["tax_krw"]
        else:  # BUY/SELL/DEPOSIT/WITHDRAW are conversions/external moves; count costs only
            exp += r["fee_krw"] + r["tax_krw"]
    return FlowSummary(inc, exp, trn, fees, taxes)


@dataclass
class GainSummary:
    realized: int
    unrealized: int
    interest: int
    dividends: int


def gains(conn, start: str = "0000-01-01", end: str = "9999-12-31") -> GainSummary:
    realized = conn.execute(
        "SELECT COALESCE(SUM(amount_krw - COALESCE(cost_basis_krw,0) - fee_krw - tax_krw),0) FROM transactions "
        "WHERE type='SELL' AND txn_on BETWEEN ? AND ?", (start, end)).fetchone()[0]
    unreal = conn.execute("SELECT COALESCE(SUM(valuation_krw - principal_krw),0) FROM holdings").fetchone()[0]
    interest = conn.execute("SELECT COALESCE(SUM(amount_krw),0) FROM transactions WHERE type='INTEREST' "
                            "AND txn_on BETWEEN ? AND ?", (start, end)).fetchone()[0]
    div = conn.execute("SELECT COALESCE(SUM(amount_krw),0) FROM transactions WHERE type='DIVIDEND' "
                       "AND txn_on BETWEEN ? AND ?", (start, end)).fetchone()[0]
    return GainSummary(realized, unreal, interest, div)


@dataclass
class ReconcileIssue:
    account_id: str
    as_of: str
    expected: int
    reported: int

    @property
    def diff(self) -> int:
        return self.reported - self.expected


def add_balance_snapshot(conn, account_id: str, as_of: str, balance_krw: int) -> None:
    with tx(conn):
        conn.execute("INSERT OR REPLACE INTO balance_snapshots VALUES (?,?,?)", (account_id, as_of, balance_krw))


def reconcile(conn, account_id: str) -> list[ReconcileIssue]:
    """Each snapshot must equal previous snapshot + transactions in between."""
    snaps = conn.execute("SELECT as_of, balance_krw FROM balance_snapshots WHERE account_id=? ORDER BY as_of",
                         (account_id,)).fetchall()
    issues = []
    prev_bal, prev_date = 0, "0000-00-00"
    for i, s in enumerate(snaps):
        if i == 0 and not conn.execute("SELECT 1 FROM transactions WHERE account_id=? AND txn_on<=? LIMIT 1",
                                       (account_id, s["as_of"])).fetchone():
            prev_bal, prev_date = s["balance_krw"], s["as_of"]   # opening balance
            continue
        moved = conn.execute(
            "SELECT COALESCE(SUM(amount_krw - fee_krw - tax_krw),0) FROM transactions "
            "WHERE account_id=? AND txn_on>? AND txn_on<=?", (account_id, prev_date, s["as_of"])).fetchone()[0]
        expected = prev_bal + moved
        if expected != s["balance_krw"]:
            issues.append(ReconcileIssue(account_id, s["as_of"], expected, s["balance_krw"]))
        prev_bal, prev_date = s["balance_krw"], s["as_of"]
    return issues


def unmatched_transfers(conn) -> list[str]:
    rows = conn.execute("SELECT transfer_id, SUM(amount_krw) s, COUNT(*) c FROM transactions "
                        "WHERE transfer_id IS NOT NULL GROUP BY transfer_id HAVING c<>2 OR s<>0").fetchall()
    return [r["transfer_id"] for r in rows]
