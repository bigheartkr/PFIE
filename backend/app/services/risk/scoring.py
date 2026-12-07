"""Recommendation scoring (기획서 09장): 0~5 grades x weights, blocking separate."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

WEIGHTS = {"liquidity": 30, "safety": 30, "return_cost": 25, "fit": 15}


@dataclass
class ScoreInput:
    product_key: str
    group: str                         # DEPOSIT/SAVINGS/BOND/ETF...
    term_months: int
    need_by_months: int                # 필요한 시점까지 개월 수
    early_exit_allowed: bool | None
    principal_protected: bool | None
    deposit_protected: bool | None
    investment_grade: bool | None = None
    equity_share: float | None = None  # 주식 비중(0~1) for funds/ETF
    after_tax_yield: float | None = None
    eligible: bool | None = True
    preferential_confirmed: bool = False
    online_join: bool = False
    within_limit: bool = True
    risk_info_complete: bool = True
    data_as_of: date | None = None   # 마지막 수집·확인일


@dataclass
class ScoreResult:
    product_key: str
    group: str
    grades: dict[str, int]
    score: float
    blocked: bool
    block_reasons: list[str] = field(default_factory=list)
    needs_check: list[str] = field(default_factory=list)


def grade_liquidity(x: ScoreInput) -> int:
    if x.term_months <= x.need_by_months:
        return 5
    if x.early_exit_allowed is False:
        return 0
    over = x.term_months - x.need_by_months
    return max(1, 4 - over // 6)


def grade_safety(x: ScoreInput) -> int:
    if x.principal_protected and x.deposit_protected:
        return 5
    if x.principal_protected:
        return 4
    if x.group == "BOND" and x.investment_grade:
        return 3
    if x.equity_share is not None:
        return 2 if x.equity_share < 0.5 else 1
    return 0


def grade_fit(x: ScoreInput) -> int:
    g = 2
    g += 1 if x.preferential_confirmed else 0
    g += 1 if x.online_join else 0
    g += 1 if x.within_limit else -1
    return max(0, min(5, g))


def score(items: list[ScoreInput], *, emergency_shortfall_krw: int, today: date,
          stale_after_days: int = 7) -> list[ScoreResult]:
    # return/cost graded by rank within the same group only
    by_group: dict[str, list[ScoreInput]] = {}
    for x in items:
        by_group.setdefault(x.group, []).append(x)
    ret_grade: dict[str, int] = {}
    for grp in by_group.values():
        ys = sorted({x.after_tax_yield for x in grp if x.after_tax_yield is not None})
        for x in grp:
            if x.after_tax_yield is None:
                ret_grade[x.product_key] = 0
            elif len(ys) == 1:
                ret_grade[x.product_key] = 3
            else:
                ret_grade[x.product_key] = round(1 + 4 * ys.index(x.after_tax_yield) / (len(ys) - 1))
    out = []
    for x in items:
        grades = {"liquidity": grade_liquidity(x), "safety": grade_safety(x),
                  "return_cost": ret_grade[x.product_key], "fit": grade_fit(x)}
        s = sum(grades[k] / 5 * w for k, w in WEIGHTS.items())
        blocks, checks = [], []
        if x.eligible is False:
            blocks.append("가입 자격 미충족")
        elif x.eligible is None:
            checks.append("가입 자격 확인 필요")
        if not x.risk_info_complete:
            blocks.append("필수 위험정보 누락")
        if emergency_shortfall_krw > 0 and grades["liquidity"] < 3:
            blocks.append("비상금 부족 상태에서 유동성 낮은 상품")
        if x.data_as_of is None:
            checks.append("자료 기준일 미상")
        elif (today - x.data_as_of).days > stale_after_days:
            blocks.append(f"데이터 기한 경과({(today - x.data_as_of).days}일)")
        if x.deposit_protected is None:
            checks.append("예금자보호 여부 확인 필요")
        out.append(ScoreResult(x.product_key, x.group, grades, round(s, 1), bool(blocks), blocks, checks))
    out.sort(key=lambda r: (r.group, r.blocked, -r.score))
    return out
