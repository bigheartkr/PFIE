"""Deposit / installment-savings interest (pre-tax). Pure functions.

Conventions (기획서 06장): monthly-start contributions, k-th payment earns
(n-k+1) months of interest. Results truncated to whole won.
"""
from __future__ import annotations

from decimal import Decimal

from ...core.money import D, ONE, won_floor

TWELVE = Decimal(12)


def deposit_interest(principal: int, rate: object, months: int, rate_type: str = "S") -> int:
    """거치식 예금. rate_type S=단리, M=월복리."""
    r = D(rate)
    if principal < 0 or months < 0:
        raise ValueError("negative principal/months")
    if rate_type == "S":
        return won_floor(D(principal) * r * months / TWELVE)
    if rate_type == "M":
        return won_floor(D(principal) * ((ONE + r / TWELVE) ** months - ONE))
    raise ValueError(f"unknown rate_type {rate_type}")


def installment_interest(monthly: int, rate: object, months: int, rate_type: str = "S") -> int:
    """정액적립식 적금. 매월 초 납입."""
    r = D(rate)
    if monthly < 0 or months < 0:
        raise ValueError("negative amount/months")
    if rate_type == "S":
        return won_floor(D(monthly) * r / TWELVE * (months * (months + 1) // 2))
    if rate_type == "M":
        total = sum((ONE + r / TWELVE) ** (months - k + 1) - ONE for k in range(1, months + 1))
        return won_floor(D(monthly) * total)
    raise ValueError(f"unknown rate_type {rate_type}")


def early_termination_interest(*, kind: str, amount: int, base_rate: object, elapsed_months: int,
                               early_ratio: object | None) -> int | None:
    """중도해지 이자(단리). early_ratio = 기본금리 대비 적용률. None => 약관 확인 필요."""
    if early_ratio is None:
        return None
    rate = D(base_rate) * D(early_ratio)
    if kind == "DEPOSIT":
        return deposit_interest(amount, rate, elapsed_months, "S")
    if kind == "SAVINGS":
        return installment_interest(amount, rate, elapsed_months, "S")
    raise ValueError(kind)
