"""Money and rate helpers.

KRW amounts are plain ``int`` won. Rates and foreign amounts are ``Decimal``.
Rates are fractions internally (0.04 == 4%).
"""
from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, getcontext

getcontext().prec = 34

ZERO = Decimal(0)
ONE = Decimal(1)


def D(value: object) -> Decimal:
    """Convert to Decimal without going through binary float."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(str(value))


def pct(value: object) -> Decimal:
    """Percent number (e.g. 4.0) -> fraction (0.04)."""
    return D(value) / Decimal(100)


def won_floor(value: object) -> int:
    """Truncate to whole won (원 미만 절사). Works for negatives toward zero."""
    return int(D(value).quantize(ONE, rounding=ROUND_DOWN))


def won_round(value: object) -> int:
    return int(D(value).quantize(ONE, rounding=ROUND_HALF_UP))


def floor_to(value: object, unit: int) -> int:
    """Truncate to a multiple of ``unit`` won (e.g. 10원 미만 절사)."""
    v = won_floor(value)
    sign = -1 if v < 0 else 1
    return sign * (abs(v) // unit) * unit


def annual_to_monthly(rate_annual: object) -> Decimal:
    """Effective annual rate -> equivalent monthly compound rate."""
    r = D(rate_annual)
    if r <= Decimal(-1):
        raise ValueError("annual rate must be > -100%")
    # Decimal has no fractional power for arbitrary exponent with exact result,
    # but ** with Decimal exponent is supported for positive base.
    return (ONE + r) ** (ONE / Decimal(12)) - ONE


def fmt_krw(value: int) -> str:
    return f"{value:,}원"
