"""Offline mock adapter for tests and demo (P0)."""
from __future__ import annotations

from decimal import Decimal

from .base import FetchError, FetchResult, OptionRecord, ProductRecord


class MockAdapter:
    parser_version = "mock-1"

    def __init__(self, products: list[ProductRecord] | None = None, fail: FetchError | None = None):
        self.products = products if products is not None else demo_products()
        self.fail = fail
        self.calls = 0

    def fetch(self, cursor: str | None) -> FetchResult:
        self.calls += 1
        if self.fail:
            return FetchResult(errors=[self.fail])
        return FetchResult(products=list(self.products), pages_expected=1, pages_fetched=1)


def demo_products(disclosed_on: str = "2026-12-01") -> list[ProductRecord]:
    def p(code, kind, inst, name, base, mx, term=12, rt="S", limit=None):
        return ProductRecord(
            product_key=f"mock:{code}", kind=kind, institution=inst, name=name, disclosed_on=disclosed_on,
            source_url="https://example.invalid/mock", max_limit_krw=limit,
            options=[OptionRecord(f"{rt}:{term}:-", rt, term, Decimal(base), Decimal(mx) if mx else None)])
    return [
        p("D1", "DEPOSIT", "가상은행A", "가상 정기예금", "0.030", "0.033"),
        p("D2", "DEPOSIT", "가상은행B", "가상 특판예금", "0.032", "0.032"),
        p("S1", "SAVINGS", "가상은행A", "가상 자유적금", "0.040", "0.045", limit=500_000),
    ]
