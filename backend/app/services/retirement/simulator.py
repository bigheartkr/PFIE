"""Monthly retirement cash-flow simulator (기획서 10장).

close = open + investment_return + external_net_inflow + asset_conversion - outflow
- returns only on positive balances; negative -> unfunded, balance floored at 0
- living cost in base-year purchasing power, inflated in yearly steps
- house value is never added to the financial balance
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal

from ... import ENGINE_VERSION
from ...core.money import D, ONE, annual_to_monthly, won_floor, won_round
from .model import Assumptions, Member, index_to_ym, ym_to_index


@dataclass
class MonthRow:
    ym: str
    age: int
    open: int
    investment_return: int
    salary: int
    pension: int
    reverse_mortgage: int
    other_income: int
    tax: int
    asset_conversion: int
    living: int
    one_off: int
    housing_cost: int
    close: int
    unfunded: int                     # this month's uncovered amount
    withdrawal: int                   # drawn from assets to cover outflow
    home_value: int
    rm_loan: int
    home_net: int
    real_balance: int

    @property
    def income(self) -> int:
        return self.salary + self.pension + self.reverse_mortgage + self.other_income

    @property
    def expense(self) -> int:
        return self.living + self.one_off + self.housing_cost


@dataclass
class YearRow:
    year: int
    age_end: int
    income: int = 0
    living: int = 0
    other_expense: int = 0
    tax: int = 0
    investment_return: int = 0
    withdrawal: int = 0
    asset_conversion: int = 0
    end_balance: int = 0
    home_net: int = 0
    real_end_balance: int = 0
    unfunded: int = 0


@dataclass
class SimResult:
    input_hash: str
    engine_version: str
    months: list[MonthRow]
    years: list[YearRow]
    first_shortfall_ym: str | None
    total_unfunded: int
    end_balance: int
    emergency_maintained: bool
    first_emergency_breach_ym: str | None
    needs_check: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {
            "input_hash": self.input_hash, "engine_version": self.engine_version,
            "first_shortfall_ym": self.first_shortfall_ym, "total_unfunded": self.total_unfunded,
            "end_balance": self.end_balance, "emergency_maintained": self.emergency_maintained,
            "first_emergency_breach_ym": self.first_emergency_breach_ym,
            "months": len(self.months), "needs_check": self.needs_check,
        }


def input_hash(a: Assumptions) -> str:
    blob = json.dumps(a.to_dict(), sort_keys=True, ensure_ascii=False, default=str) + ENGINE_VERSION
    return hashlib.sha256(blob.encode()).hexdigest()


def _age(m: Member, idx: int) -> int:
    return (idx - ym_to_index(m.birth_ym)) // 12


def _alive(m: Member, idx: int) -> bool:
    return m.death_ym is None or idx < ym_to_index(m.death_ym)


def simulate(a: Assumptions) -> SimResult:
    infl = D(a.inflation)
    r_m = annual_to_monthly(a.annual_return)
    start = ym_to_index(a.start_ym)
    members = {m.member_id: m for m in a.members}
    primary = members[a.primary_member_id or a.members[0].member_id]
    end = ym_to_index(primary.birth_ym) + (a.end_age + 1) * 12 - 1   # through the month before age end_age+1
    checks: list[str] = []
    for m in a.members:
        if m.pension and not m.pension.confirmed:
            checks.append(f"{m.member_id}: 국민연금 예상액 실제 조회값 확인 필요")
        if m.pension and not m.pension.is_net and D(m.pension.tax_rate) == 0:
            checks.append(f"{m.member_id}: 연금 세전 금액인데 세율 미입력")

    def factor(idx: int) -> Decimal:
        return (ONE + infl) ** max(0, idx // 12 - a.base_year)

    h = a.housing
    home_value = D(h.value_krw) if h else D(0)
    appr_m = annual_to_monthly(h.appreciation) if h else D(0)
    holding_tax_y = h.holding_tax_yearly_krw if h else 0
    upkeep_y = h.upkeep_yearly_krw if h else 0
    rm = h.reverse_mortgage if h else None
    rm_loan = D(0)
    rm_started = False
    if rm:
        checks.append("주택연금 월지급금·금리·보증료는 HF 예상연금 조회값 확인 필요")

    bal = a.initial_balance_krw
    rows: list[MonthRow] = []
    first_short = None
    first_breach = None
    total_unfunded = 0
    salary_start_year = start // 12

    for idx in range(start, end + 1):
        alive = [m for m in a.members if _alive(m, idx)]
        if not alive:
            break
        f = factor(idx)
        open_ = bal
        ret = won_floor(D(open_) * r_m) if open_ > 0 else 0
        if idx == start and D(a.initial_loss) > 0:
            ret -= won_floor(D(open_) * D(a.initial_loss))

        salary = pension = rmpay = other = tax = conv = one = 0
        for m in a.members:
            retire_idx = ym_to_index(m.retire_ym) if m.retire_ym else None
            if _alive(m, idx) and (retire_idx is None or idx < retire_idx):
                g = (ONE + D(m.salary_growth)) ** (idx // 12 - salary_start_year)
                salary += won_floor(D(m.salary_monthly_net_krw) * g)
            if retire_idx == idx and _alive(m, idx):
                salary += m.severance_net_krw

        # pensions incl. survivor rule
        own: dict[str, int] = {}
        for m in a.members:
            p = m.pension
            if p and idx >= ym_to_index(p.start_ym):
                amt = D(p.monthly_krw) * ((ONE + infl) ** max(0, idx // 12 - p.base_year) if p.indexed else ONE)
                own[m.member_id] = won_floor(amt)
        for m in alive:
            pay = own.get(m.member_id, 0)
            for d in a.members:
                if d is m or _alive(d, idx) or d.member_id not in own:
                    continue
                surv = won_floor(D(own[d.member_id]) * D(a.survivor_pension_ratio))
                if a.survivor_pension_rule == "OWN_PLUS_30PCT" and pay:
                    pay = max(pay + won_floor(D(surv) * D("0.3")), surv)
                else:
                    pay = max(pay, surv)
            if pay:
                pension += pay
                p = m.pension
                if p and not p.is_net:
                    tax += won_floor(D(pay) * D(p.tax_rate))

        for inc in a.incomes:
            if ym_to_index(inc.start_ym) <= idx and (inc.end_ym is None or idx <= ym_to_index(inc.end_ym)):
                other += won_floor(D(inc.monthly_krw) * (f if inc.inflation_linked else ONE))

        # housing
        if h:
            if idx > start:
                home_value *= ONE + appr_m
            if h.sale and idx == ym_to_index(h.sale.ym):
                conv += h.sale.price_krw - h.sale.buy_price_krw - h.sale.costs_krw - h.mortgage_krw - won_round(rm_loan)
                home_value = D(h.sale.buy_price_krw)
                rm_loan = D(0)
                if h.sale.new_holding_tax_yearly_krw is not None:
                    holding_tax_y = h.sale.new_holding_tax_yearly_krw
                if h.sale.new_upkeep_yearly_krw is not None:
                    upkeep_y = h.sale.new_upkeep_yearly_krw
            if rm and idx >= ym_to_index(rm.start_ym) and home_value > 0:
                if not rm_started:
                    rm_loan += home_value * D(rm.upfront_fee_rate)
                    rm_started = True
                steps = (idx - ym_to_index(rm.start_ym)) // (12 * rm.step_years) if rm.payment_type == "STEP_UP" else 0
                rmpay = won_floor(D(rm.monthly_krw) * (ONE + D(rm.step_rate)) ** steps)
                rm_loan = rm_loan * (ONE + annual_to_monthly(rm.loan_rate)) + rm_loan * D(rm.annual_fee_rate) / 12 + rmpay
        housing_cost = won_floor(D(holding_tax_y + upkeep_y) * f / 12) if h else 0

        living_base = D(a.monthly_living_krw) * f
        if len(alive) < len(a.members):
            living_base *= D(a.survivor_expense_ratio)
        living = won_floor(living_base)
        for o in a.one_offs:
            if ym_to_index(o.ym) == idx:
                one += won_floor(D(o.amount_krw) * (f if o.inflation_linked else ONE))

        inflow = salary + pension + rmpay + other - tax
        outflow = living + one + housing_cost
        close = open_ + ret + inflow + conv - outflow
        withdrawal = max(0, outflow - inflow)
        unfunded = 0
        if close < 0:
            unfunded = -close
            total_unfunded += unfunded
            close = 0
            first_short = first_short or index_to_ym(idx)
        floor = won_floor(D(a.emergency_floor_krw) * f)
        if close < floor and first_breach is None:
            first_breach = index_to_ym(idx)
        bal = close
        home_net = max(0, won_floor(home_value - rm_loan) - (h.mortgage_krw if h and not (h.sale and idx >= ym_to_index(h.sale.ym)) else 0)) if h else 0
        rows.append(MonthRow(
            ym=index_to_ym(idx), age=_age(primary, idx), open=open_, investment_return=ret, salary=salary,
            pension=pension, reverse_mortgage=rmpay, other_income=other, tax=tax, asset_conversion=conv,
            living=living, one_off=one, housing_cost=housing_cost, close=close, unfunded=unfunded,
            withdrawal=withdrawal, home_value=won_floor(home_value), rm_loan=won_round(rm_loan),
            home_net=home_net, real_balance=won_floor(D(close) / f)))

    years: dict[int, YearRow] = {}
    for r in rows:
        y = int(r.ym[:4])
        yr = years.setdefault(y, YearRow(year=y, age_end=r.age))
        yr.age_end = r.age
        yr.income += r.income
        yr.living += r.living
        yr.other_expense += r.one_off + r.housing_cost
        yr.tax += r.tax
        yr.investment_return += r.investment_return
        yr.withdrawal += r.withdrawal
        yr.asset_conversion += r.asset_conversion
        yr.end_balance = r.close
        yr.home_net = r.home_net
        yr.real_end_balance = r.real_balance
        yr.unfunded += r.unfunded

    return SimResult(input_hash(a), ENGINE_VERSION, rows, list(years.values()), first_short, total_unfunded,
                     rows[-1].close if rows else bal, first_breach is None, first_breach, checks)
