"""Same-money, same-period product comparison with after-tax IRR."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal

from ...core.money import D, ONE, won_floor
from ..tax.engine import TaxResult, withholding_on_interest
from ..tax.rules import RuleBook
from .interest import deposit_interest, early_termination_interest, installment_interest

RANKABLE_KINDS = {"DEPOSIT", "SAVINGS", "PARKING"}  # 확정이자형만 순위 비교


@dataclass
class Candidate:
    product_key: str
    kind: str
    institution: str
    name: str
    term_months: int
    rate_type: str
    base_rate: Decimal
    max_rate: Decimal | None = None
    preferential_confirmed: bool = False
    monthly_limit_krw: int | None = None     # SAVINGS 월 납입 한도
    early_rate_ratio: Decimal | None = None
    disclosed_on: str | None = None
    source_url: str | None = None


@dataclass
class CompareRequest:
    months: int
    monthly_amount: int = 0
    lump_sum: int = 0
    as_of: date = field(default_factory=date.today)
    fallback_rate: Decimal = Decimal("0.02")   # 한도 초과/잔여 자금 대체상품(파킹) 금리
    early_exit_month: int | None = None


@dataclass
class CompareRow:
    product_key: str
    group: str
    name: str
    institution: str
    applied_rate: str
    rate_basis: str                    # BASE / PREFERENTIAL_CONFIRMED
    principal: int
    gross_interest: int
    tax: TaxResult
    fallback_principal: int
    fallback_gross_interest: int
    total_after_tax: int | None
    irr_annual: str | None
    reference_max_rate_interest: int | None
    early_exit_after_tax: int | None
    notes: list[str]

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


def irr_monthly(cashflows: list[int]) -> Decimal | None:
    """IRR per period by bisection; cashflows[t] at end of period t (t=0 first)."""
    if not cashflows or all(c >= 0 for c in cashflows) or all(c <= 0 for c in cashflows):
        return None

    def npv(rate: Decimal) -> Decimal:
        acc = Decimal(0)
        f = ONE
        for c in cashflows:
            acc += D(c) / f
            f *= ONE + rate
        return acc

    lo, hi = Decimal("-0.99"), Decimal("1")
    if npv(lo) * npv(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def _fallback(monthly: int, lump: int, months: int, rate: Decimal) -> tuple[int, int]:
    """Parking account with monthly compounding: lump at t0 + monthly at month start."""
    principal = lump + monthly * months
    if principal == 0:
        return 0, 0
    gross = deposit_interest(lump, rate, months, "M") + installment_interest(monthly, rate, months, "M")
    return principal, gross


def compare(cands: list[Candidate], req: CompareRequest, book: RuleBook) -> list[CompareRow]:
    rows: list[CompareRow] = []
    for c in cands:
        notes: list[str] = []
        if c.kind not in RANKABLE_KINDS:
            notes.append("시장가격형 상품: 확정 이자 비교 대상 아님(별도 위험 평가)")
            continue
        if c.term_months != req.months:
            continue
        use_pref = c.preferential_confirmed and c.max_rate is not None
        rate = c.max_rate if use_pref else c.base_rate
        if not use_pref and c.max_rate is not None and c.max_rate > c.base_rate:
            notes.append("우대조건 미확인: 기본금리 기준, 최대금리는 참고값")

        if c.kind == "SAVINGS":
            cap = c.monthly_limit_krw if c.monthly_limit_krw else req.monthly_amount
            in_monthly = min(req.monthly_amount, cap)
            excess_monthly = req.monthly_amount - in_monthly
            if excess_monthly:
                notes.append(f"월 한도 초과 {excess_monthly:,}원은 대체상품으로 비교")
            principal = in_monthly * req.months
            gross = installment_interest(in_monthly, rate, req.months, c.rate_type)
            fb_p, fb_g = _fallback(excess_monthly, req.lump_sum, req.months, req.fallback_rate)
            contrib = [(-(in_monthly + excess_monthly)) for _ in range(req.months)]
            contrib[0] -= req.lump_sum
            ref_max = installment_interest(in_monthly, c.max_rate, req.months, c.rate_type) \
                if (c.max_rate and not use_pref) else None
            early_amt = in_monthly
        else:  # DEPOSIT / PARKING: lump sum in product, monthly to fallback
            principal = req.lump_sum
            gross = deposit_interest(req.lump_sum, rate, req.months, c.rate_type)
            fb_p, fb_g = _fallback(req.monthly_amount, 0, req.months, req.fallback_rate)
            contrib = [-req.monthly_amount for _ in range(req.months)]
            contrib[0] -= req.lump_sum
            ref_max = deposit_interest(req.lump_sum, c.max_rate, req.months, c.rate_type) \
                if (c.max_rate and not use_pref) else None
            early_amt = req.lump_sum

        tax = withholding_on_interest(gross, book, req.as_of)
        fb_tax = withholding_on_interest(fb_g, book, req.as_of)
        total = None
        irr = None
        if tax.confirmed and fb_tax.confirmed:
            total = principal + tax.after_tax + fb_p + fb_tax.after_tax
            # cash flows: contributions at start of each month t (index t), payout at end
            flows = contrib + [0]
            flows[-1] += total
            m = irr_monthly(flows)
            if m is not None:
                irr = str(((ONE + m) ** 12 - ONE).quantize(Decimal("0.0001")))
        else:
            notes.append(tax.reason or fb_tax.reason or "세율 미확인")

        early = None
        if req.early_exit_month is not None and c.kind in ("DEPOSIT", "SAVINGS"):
            ei = early_termination_interest(kind=c.kind, amount=early_amt, base_rate=c.base_rate,
                                            elapsed_months=req.early_exit_month, early_ratio=c.early_rate_ratio)
            if ei is None:
                notes.append("중도해지율 미등록: 약관 확인 필요")
            else:
                et = withholding_on_interest(ei, book, req.as_of)
                paid = early_amt * (req.early_exit_month if c.kind == "SAVINGS" else 1)
                early = paid + et.after_tax if et.confirmed else None

        rows.append(CompareRow(
            product_key=c.product_key, group=c.kind, name=c.name, institution=c.institution,
            applied_rate=str(rate), rate_basis="PREFERENTIAL_CONFIRMED" if use_pref else "BASE",
            principal=principal, gross_interest=gross, tax=tax, fallback_principal=fb_p,
            fallback_gross_interest=fb_g, total_after_tax=total, irr_annual=irr,
            reference_max_rate_interest=ref_max, early_exit_after_tax=early, notes=notes,
        ))
    rows.sort(key=lambda r: (r.total_after_tax is None, -(r.total_after_tax or r.gross_interest)))
    return rows
