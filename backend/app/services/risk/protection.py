"""Deposit-protection concentration per (institution, owner)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ...core.money import D, won_floor
from ..tax.engine import deposit_protection_limit
from ..tax.rules import RuleBook


@dataclass
class ProtectionExposure:
    institution: str
    owner: str
    protected_principal_plus_interest: int
    limit_krw: int | None
    limit_confirmed: bool
    over_limit_krw: int
    unknown_status_krw: int
    warnings: list[str]


def exposures(conn, book: RuleBook, on: date) -> list[ProtectionExposure]:
    limit, ok = deposit_protection_limit(book, on)
    groups: dict[tuple[str, str], dict] = {}
    rows = conn.execute("SELECT h.*, a.institution, a.owner_member_id FROM holdings h JOIN accounts a "
                        "USING(account_id)").fetchall()
    for h in rows:
        g = groups.setdefault((h["institution"], h["owner_member_id"]), {"p": 0, "u": 0})
        amount = h["principal_krw"]
        if h["rate"] and h["maturity_on"] and h["valued_on"]:
            # expected simple interest to maturity counts toward the limit
            months = max(0, (date.fromisoformat(h["maturity_on"]) - date.fromisoformat(h["valued_on"])).days) / 365
            amount += won_floor(D(h["principal_krw"]) * D(h["rate"]) * D(months))
        if h["deposit_protected"] == 1:
            g["p"] += amount
        elif h["deposit_protected"] is None and h["kind"] in ("DEPOSIT", "SAVINGS", "PARKING", "CMA"):
            g["u"] += amount
    out = []
    for (inst, owner), g in sorted(groups.items()):
        warns = []
        over = max(0, g["p"] - limit) if limit is not None else 0
        if over:
            warns.append(f"{inst}: 보호한도 초과 예상 {over:,}원 (원금+예상이자)")
        if g["u"]:
            warns.append(f"{inst}: 보호 대상 여부 확인 필요 {g['u']:,}원")
        if limit is None:
            warns.append("예금자보호 규칙 없음")
        elif not ok:
            warns.append("예금자보호 한도 규칙 미확인(DRAFT)")
        out.append(ProtectionExposure(inst, owner, g["p"], limit, ok, over, g["u"], warns))
    return out
