"""Scenario assumptions (JSON-serialisable). All KRW are int won; rates are fractions as str/Decimal."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any


def ym_to_index(ym: str) -> int:
    y, m = ym.split("-")
    return int(y) * 12 + int(m) - 1


def index_to_ym(i: int) -> str:
    return f"{i // 12:04d}-{i % 12 + 1:02d}"


@dataclass
class Pension:
    start_ym: str
    monthly_krw: int                  # 기준연도 화폐가치 기준 월액
    base_year: int
    indexed: bool = True              # 개시 후 물가 연동
    is_net: bool = True               # False면 tax_rate 적용
    tax_rate: str = "0"
    confirmed: bool = False           # 실제 예상액 조회값인지


@dataclass
class Member:
    member_id: str
    birth_ym: str
    retire_ym: str | None = None
    salary_monthly_net_krw: int = 0
    salary_growth: str = "0"
    severance_net_krw: int = 0
    death_ym: str | None = None
    pension: Pension | None = None


@dataclass
class ReverseMortgage:                # 주택연금 (조회값 입력)
    start_ym: str
    monthly_krw: int
    payment_type: str = "FIXED"       # FIXED | STEP_UP
    step_rate: str = "0"              # STEP_UP: step_years마다 증가율
    step_years: int = 3
    loan_rate: str = "0.045"          # 대출금리(연) - 확인 필요
    upfront_fee_rate: str = "0.015"   # 초기보증료(주택가격 대비)
    annual_fee_rate: str = "0.0075"   # 연보증료(보증잔액 대비)


@dataclass
class HouseSale:
    ym: str
    price_krw: int
    buy_price_krw: int = 0
    costs_krw: int = 0                # 세금·수리·거래비용
    new_holding_tax_yearly_krw: int | None = None
    new_upkeep_yearly_krw: int | None = None


@dataclass
class Housing:
    value_krw: int
    appreciation: str = "0"
    holding_tax_yearly_krw: int = 0
    upkeep_yearly_krw: int = 0
    mortgage_krw: int = 0
    sale: HouseSale | None = None
    reverse_mortgage: ReverseMortgage | None = None


@dataclass
class OneOff:
    ym: str
    amount_krw: int                   # +지출 (기준연도 가치 if inflation_linked)
    label: str = ""
    inflation_linked: bool = True


@dataclass
class Income:
    label: str
    monthly_krw: int
    start_ym: str
    end_ym: str | None = None
    inflation_linked: bool = False


@dataclass
class Assumptions:
    start_ym: str
    base_year: int
    initial_balance_krw: int
    monthly_living_krw: int           # 기준연도 구매력
    members: list[Member]
    annual_return: str = "0.02"       # 세후 기준
    inflation: str = "0.02"
    end_age: int = 100
    primary_member_id: str | None = None
    emergency_floor_krw: int = 0      # 기준연도 가치
    housing: Housing | None = None
    one_offs: list[OneOff] = field(default_factory=list)
    incomes: list[Income] = field(default_factory=list)   # 사업 등 (불확실 소득은 기본안 0)
    survivor_expense_ratio: str = "0.7"
    survivor_pension_ratio: str = "0.6"   # 사망자 연금 대비 유족연금 비율 (확인 필요)
    survivor_pension_rule: str = "CHOOSE_LARGER"  # 또는 OWN_PLUS_30PCT
    initial_loss: str = "0"           # 첫 달 투자손실 비율

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Assumptions":
        d = dict(d)
        d["members"] = [Member(**{**m, "pension": Pension(**m["pension"]) if m.get("pension") else None})
                        for m in d["members"]]
        if d.get("housing"):
            h = dict(d["housing"])
            if h.get("sale"):
                h["sale"] = HouseSale(**h["sale"])
            if h.get("reverse_mortgage"):
                h["reverse_mortgage"] = ReverseMortgage(**h["reverse_mortgage"])
            d["housing"] = Housing(**h)
        d["one_offs"] = [OneOff(**o) for o in d.get("one_offs", [])]
        d["incomes"] = [Income(**o) for o in d.get("incomes", [])]
        for k in ("annual_return", "inflation", "survivor_expense_ratio", "survivor_pension_ratio", "initial_loss"):
            if k in d:
                d[k] = str(Decimal(str(d[k])))
        return cls(**d)
