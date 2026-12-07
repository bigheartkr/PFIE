"""Deterministic tax calculations driven by RuleBook parameters.

Unverified rules never produce a 'confirmed' after-tax figure: the caller gets
pre-tax amount, an estimate range and the reason.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ...core.money import D, floor_to, won_floor
from .rules import RuleBook, RuleNotFound


@dataclass(frozen=True)
class TaxResult:
    gross: int
    tax: int | None                 # None if unconfirmed
    after_tax: int | None           # None if unconfirmed
    estimate_tax: int | None        # computed with DRAFT params (reference)
    after_tax_range: tuple[int, int]
    confirmed: bool
    rule_ref: str | None
    reason: str | None = None


def withholding_on_interest(gross_interest: int, book: RuleBook, on: date) -> TaxResult:
    """General interest withholding: income tax + local tax, each truncated."""
    if gross_interest <= 0:
        return TaxResult(gross_interest, 0, gross_interest, 0, (gross_interest, gross_interest), True, None)
    try:
        rule = book.find("WITHHOLDING_INTEREST", on)
    except RuleNotFound:
        return TaxResult(gross_interest, None, None, None, (0, gross_interest), False, None,
                         "원천징수 규칙 없음: 세전 금액만 표시")
    p = rule.parameters
    unit = int(p.get("truncate_unit", 10))
    income_tax = floor_to(D(gross_interest) * D(p["income_rate"]), unit)
    local_tax = floor_to(D(income_tax) * D(p["local_ratio"]), unit)
    est = income_tax + local_tax
    ref = f"{rule.rule_id}:v{rule.version}"
    if rule.verified:
        return TaxResult(gross_interest, est, gross_interest - est, est,
                         (gross_interest - est, gross_interest - est), True, ref)
    return TaxResult(gross_interest, None, None, est, (gross_interest - est, gross_interest), False, ref,
                     "규칙 미확인(DRAFT): 공식 출처 확인 후 활성화 필요")


def isa_tax(net_profit: int, isa_type: str, book: RuleBook, on: date) -> TaxResult:
    """ISA at maturity: 손익통산 순이익 중 비과세 한도 초과분 분리과세."""
    try:
        rule = book.find("ISA", on)
    except RuleNotFound:
        return TaxResult(net_profit, None, None, None, (0, max(net_profit, 0)), False, None, "ISA 규칙 없음")
    p = rule.parameters
    free = int(p["tax_free_krw"][isa_type])
    taxable = max(0, net_profit - free)
    est = won_floor(D(taxable) * D(p["separate_rate"]))
    ref = f"{rule.rule_id}:v{rule.version}"
    if rule.verified:
        return TaxResult(net_profit, est, net_profit - est, est, (net_profit - est, net_profit - est), True, ref)
    return TaxResult(net_profit, None, None, est, (net_profit - est, net_profit), False, ref, "ISA 규칙 미확인")


@dataclass(frozen=True)
class PensionCredit:
    eligible_contribution: int
    credit_rate: str
    credit: int                      # capped by determined tax
    capped_by_determined_tax: bool
    confirmed: bool
    rule_ref: str
    note: str = "세액공제는 투자수익과 별도 항목(중복 합산 금지). 인출 제한(55세·5년) 고려."


def pension_credit(pension_savings: int, irp: int, total_pay: int, determined_tax: int,
                   book: RuleBook, on: date) -> PensionCredit:
    rule = book.find("PENSION_CREDIT", on)
    p = rule.parameters
    ps = min(pension_savings, int(p["pension_savings_limit_krw"]))
    eligible = min(ps + irp, int(p["combined_limit_krw"]))
    rate = p["rate_low_income"] if total_pay <= int(p["total_pay_threshold_krw"]) else p["rate_high_income"]
    raw = won_floor(D(eligible) * D(rate))
    credit = min(raw, max(determined_tax, 0))
    return PensionCredit(eligible, rate, credit, credit < raw, rule.verified, f"{rule.rule_id}:v{rule.version}")


def pension_withdrawal_rate(age: int, book: RuleBook, on: date) -> tuple[str, bool]:
    rule = book.find("PENSION_WITHDRAWAL", on)
    for b in rule.parameters["age_brackets"]:
        if age <= int(b["max_age"]):
            return b["rate"], rule.verified
    raise ValueError("age bracket not found")


def deposit_protection_limit(book: RuleBook, on: date) -> tuple[int | None, bool]:
    try:
        rule = book.find("DEPOSIT_PROTECTION", on)
    except RuleNotFound:
        return None, False
    return int(rule.parameters["limit_krw"]), rule.verified
