"""AI/API cost budget (daily/monthly KRW)."""
from __future__ import annotations

from datetime import datetime

from ..core.clock import KST, to_iso
from ..core.db import tx


class BudgetExceeded(RuntimeError):
    pass


def spent(conn, now: datetime) -> tuple[int, int]:
    k = now.astimezone(KST)
    day = k.strftime("%Y-%m-%d")
    month = k.strftime("%Y-%m")
    rows = conn.execute("SELECT at, cost_krw FROM llm_usage").fetchall()
    from ..core.clock import from_iso
    d = m = 0
    for r in rows:
        t = from_iso(r["at"]).astimezone(KST)
        if t.strftime("%Y-%m") == month:
            m += r["cost_krw"]
            if t.strftime("%Y-%m-%d") == day:
                d += r["cost_krw"]
    return d, m


def check(conn, now: datetime, cost_krw: int, daily: int, monthly: int) -> None:
    d, m = spent(conn, now)
    if d + cost_krw > daily:
        raise BudgetExceeded(f"일 예산 초과: {d + cost_krw:,} > {daily:,}")
    if m + cost_krw > monthly:
        raise BudgetExceeded(f"월 예산 초과: {m + cost_krw:,} > {monthly:,}")


def charge(conn, now: datetime, cost_krw: int, provider: str, purpose: str, daily: int, monthly: int) -> None:
    check(conn, now, cost_krw, daily, monthly)
    with tx(conn):
        conn.execute("INSERT INTO llm_usage(at, provider, purpose, cost_krw) VALUES (?,?,?,?)",
                     (to_iso(now), provider, purpose, cost_krw))
