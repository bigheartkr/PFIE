"""Local alerts with de-duplication (alert_key UNIQUE)."""
from __future__ import annotations

from datetime import date

from ...core.clock import to_iso, utcnow
from ...core.db import tx

MATURITY_POINTS = (30, 7, 1)


def add_alert(conn, key: str, kind: str, message: str, due_on: str | None = None) -> bool:
    with tx(conn):
        cur = conn.execute("INSERT OR IGNORE INTO alerts(alert_key, kind, due_on, message, created_at) "
                           "VALUES (?,?,?,?,?)", (key, kind, due_on, message, to_iso(utcnow())))
    return cur.rowcount == 1


def maturity_alerts(conn, today: date) -> int:
    """One alert per holding per point; if several points were missed, only the closest one."""
    n = 0
    for h in conn.execute("SELECT holding_id, instrument_id, maturity_on FROM holdings WHERE maturity_on IS NOT NULL"):
        days = (date.fromisoformat(h["maturity_on"]) - today).days
        if days < 0:
            continue
        pts = [p for p in MATURITY_POINTS if days <= p]
        if not pts:
            continue
        p = min(pts)
        # if a smaller point already exists, nothing to do; if a larger one is missing we skip it
        n += add_alert(conn, f"maturity:{h['holding_id']}:{p}", "MATURITY",
                       f"{h['instrument_id']} 만기 {days}일 전 ({h['maturity_on']}): 재예치·신규 후보 검토",
                       h["maturity_on"])
    return n


def change_alerts(conn, since_iso: str) -> int:
    n = 0
    for c in conn.execute("SELECT c.id, c.product_key, c.field, c.old_value, c.new_value, p.name, p.institution "
                          "FROM product_changes c LEFT JOIN products p USING(product_key) WHERE c.detected_at>=?",
                          (since_iso,)):
        if "rate" in c["field"] or c["field"] == "sale_status":
            n += add_alert(conn, f"change:{c['id']}", "RATE_CHANGE",
                           f"{c['institution']} {c['name']}: {c['field']} {c['old_value']} → {c['new_value']}")
    return n


def list_alerts(conn, undelivered_only: bool = False) -> list[dict]:
    q = "SELECT * FROM alerts" + (" WHERE delivered_at IS NULL" if undelivered_only else "") + " ORDER BY alert_id DESC"
    return [dict(r) for r in conn.execute(q)]
