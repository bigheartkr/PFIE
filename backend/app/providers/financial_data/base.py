"""Adapter contracts for public financial data sources."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol


class FetchError(Exception):
    """code: AUTH | GONE | RATE_LIMIT | SERVER | INVALID | NETWORK | API"""

    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.status = code, message, status


@dataclass
class OptionRecord:
    option_key: str
    rate_type: str               # S | M
    term_months: int
    base_rate: Decimal           # fraction
    max_rate: Decimal | None
    reserve_type: str | None = None


@dataclass
class ProductRecord:
    product_key: str
    kind: str
    institution: str
    name: str
    disclosed_on: str | None
    source_url: str | None
    options: list[OptionRecord]
    join_way: str | None = None
    special_conditions: str | None = None
    join_deny: str | None = None
    join_member: str | None = None
    max_limit_krw: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class SeriesPoint:
    series: str
    period: str
    value: Decimal
    unit: str | None


@dataclass
class FetchResult:
    products: list[ProductRecord] = field(default_factory=list)
    points: list[SeriesPoint] = field(default_factory=list)
    pages_expected: int | None = None
    pages_fetched: int = 0
    errors: list[FetchError] = field(default_factory=list)
    last_period: str | None = None

    @property
    def partial(self) -> bool:
        return bool(self.errors) and bool(self.products or self.points)

    @property
    def failed(self) -> bool:
        return bool(self.errors) and not (self.products or self.points)


class Adapter(Protocol):
    parser_version: str

    def fetch(self, cursor: str | None) -> FetchResult: ...
