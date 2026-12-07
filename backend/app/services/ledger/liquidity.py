"""Available funds and emergency fund (기획서 07장 가용자금 계산)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .ledger import cash_balance

CASH_LIKE = {"CASH", "PARKING", "CMA", "MMF", "RP"}
MARKET = {"ETF", "FUND", "STOCK", "REIT", "GOLD", "BOND", "TRUST"}


@dataclass
class Liquidity:
    as_of: str
    immediate_krw: int                # 즉시 사용 가능
    locked_maturity_krw: int          # 만기 전 예·적금 (원금)
    pension_locked_krw: int           # 연금계좌 (인출 제한)
    market_krw_at_cost_floor: int     # 시장가격형: min(원가, 평가) - 미실현이익 제외
    unrealized_gain_excluded: int
    emergency_target_krw: int
    emergency_shortfall_krw: int
    emergency_ratio: float
    committed_krw: int
    investable_krw: int


def compute_liquidity(conn, *, as_of: date, monthly_essential_krw: int, emergency_months: int = 12,
                      committed_krw: int = 0) -> Liquidity:
    if not 1 <= emergency_months <= 24:
        raise ValueError("emergency_months 1..24")
    d = as_of.isoformat()
    immediate = locked = pension = market = unreal = 0
    for a in conn.execute("SELECT * FROM accounts").fetchall():
        bal = cash_balance(conn, a["account_id"], d)
        if a["restriction"] == "PENSION_LOCKED":
            pension += bal
        elif a["account_type"] != "BUSINESS_EXPERIMENT":
            immediate += bal
    for h in conn.execute("SELECT h.*, a.restriction, a.account_type FROM holdings h "
                          "JOIN accounts a USING(account_id)").fetchall():
        val, cost = h["valuation_krw"], h["principal_krw"]
        if h["account_type"] == "BUSINESS_EXPERIMENT":
            continue
        if h["restriction"] == "PENSION_LOCKED":
            pension += val
            continue
        if h["kind"] in CASH_LIKE:
            immediate += val
        elif h["kind"] in ("DEPOSIT", "SAVINGS"):
            if h["maturity_on"] and h["maturity_on"] > d:
                locked += cost
            else:
                immediate += val
        else:  # market priced
            market += min(val, cost)
            unreal += max(0, val - cost)
    target = monthly_essential_krw * emergency_months
    shortfall = max(0, target - immediate)
    investable = max(0, immediate - committed_krw - target)
    ratio = 1.0 if target == 0 else min(1.0, immediate / target)
    return Liquidity(d, immediate, locked, pension, market, unreal, target, shortfall, round(ratio, 4),
                     committed_krw, investable)
