"""Manual product registration (특판·신탁·CMA·국채·ETF 등 통합 공시에 없는 상품)."""
from __future__ import annotations

from decimal import Decimal

from ...core.clock import to_iso, utcnow
from ...core.db import audit, tx
from ...providers.financial_data.base import OptionRecord, ProductRecord
from ..collection.snapshot import upsert_products


def register_manual_product(conn, *, code: str, kind: str, institution: str, name: str, term_months: int,
                            base_rate: Decimal, max_rate: Decimal | None = None, rate_type: str = "S",
                            source_url: str, disclosed_on: str, monthly_limit_krw: int | None = None,
                            principal_protected: bool | None = None, deposit_protected: bool | None = None,
                            early_rate_ratio: Decimal | None = None, special_conditions: str | None = None) -> str:
    """source_url(공식 설명서/약관)과 기준일은 필수: 근거 없는 상품/금리 표시 0건."""
    if not source_url.startswith("https://"):
        raise ValueError("공식 출처 URL(https) 필요")
    rec = ProductRecord(
        product_key=f"manual:{code}", kind=kind, institution=institution, name=name, disclosed_on=disclosed_on,
        source_url=source_url, max_limit_krw=monthly_limit_krw, special_conditions=special_conditions,
        options=[OptionRecord(f"{rate_type}:{term_months}:-", rate_type, term_months, Decimal(base_rate),
                              Decimal(max_rate) if max_rate is not None else None)])
    upsert_products(conn, "manual", [rec], collected_at=to_iso(utcnow()), parser_version="manual-1")
    with tx(conn):
        conn.execute("UPDATE products SET principal_protected=?, deposit_protected=?, early_rate_ratio=? "
                     "WHERE product_key=?",
                     (None if principal_protected is None else int(principal_protected),
                      None if deposit_protected is None else int(deposit_protected),
                      str(early_rate_ratio) if early_rate_ratio is not None else None, rec.product_key))
        audit(conn, "register", "product", rec.product_key)
    return rec.product_key
