"""CSV import with duplicate protection and CSV export with formula-injection defence."""
from __future__ import annotations

import csv
import hashlib
import io
from collections import Counter
from dataclasses import dataclass, field

from ...core.db import tx
from ...core.security import csv_safe
from .ledger import LedgerError, record_transaction

REQUIRED = ("date", "type", "amount")


@dataclass
class ImportResult:
    inserted: int = 0
    duplicates: int = 0
    errors: list[str] = field(default_factory=list)


def _int(s: str | None) -> int:
    s = (s or "0").replace(",", "").strip()
    if not s.lstrip("-").isdigit():
        raise LedgerError(f"not an integer amount: {s!r}")
    return int(s)


def import_transactions_csv(conn, account_id: str, text: str) -> ImportResult:
    """Columns: date,type,amount[,fee,tax,category,memo]. Transfers are not importable here."""
    res = ImportResult()
    reader = csv.DictReader(io.StringIO(text))
    missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
    if missing:
        res.errors.append(f"missing columns: {missing}")
        return res
    seen: Counter[str] = Counter()
    with tx(conn):
        for i, row in enumerate(reader, start=2):
            try:
                base = "|".join([account_id, row["date"].strip(), row["type"].strip().upper(),
                                 str(_int(row["amount"])), (row.get("memo") or "").strip()])
                seen[base] += 1
                h = hashlib.sha256(f"{base}|{seen[base]}".encode()).hexdigest()
                tid = record_transaction(
                    conn, account_id=account_id, txn_on=row["date"].strip(), type=row["type"].strip().upper(),
                    amount_krw=_int(row["amount"]), fee_krw=_int(row.get("fee")), tax_krw=_int(row.get("tax")),
                    category=(row.get("category") or None), memo=(row.get("memo") or None), import_hash=h)
                if tid is None:
                    res.duplicates += 1
                else:
                    res.inserted += 1
            except (LedgerError, ValueError) as e:
                res.errors.append(f"line {i}: {e}")
        if res.errors:
            raise LedgerError("; ".join(res.errors))  # all-or-nothing
    return res


def export_transactions_csv(conn) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    cols = ["txn_on", "account_id", "type", "amount_krw", "fee_krw", "tax_krw", "category", "transfer_id", "memo"]
    w.writerow(cols)
    for r in conn.execute(f"SELECT {','.join(cols)} FROM transactions ORDER BY txn_on, txn_id"):
        w.writerow([csv_safe(r[c]) for c in cols])
    return out.getvalue()
