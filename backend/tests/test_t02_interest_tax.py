"""T02 이자·세금: 예·적금, 한도, 중도해지, 세금 경계값 — 독립 계산표와 일치."""
from decimal import Decimal

from app.services.products.compare import Candidate, CompareRequest, compare, irr_monthly
from app.services.products.interest import deposit_interest, early_termination_interest, installment_interest
from app.services.tax.engine import withholding_on_interest
from app.services.tax.rules import RuleBook

from .conftest import TODAY


def test_design_example_installment_after_tax(book):
    # 기획서 06장: 월 50만, 연 4% 단리, 12개월 -> 원금 600만, 세전 13만, 세후 109,980
    gross = installment_interest(500_000, Decimal("0.04"), 12, "S")
    assert gross == 130_000
    t = withholding_on_interest(gross, book, TODAY)
    assert t.confirmed and t.tax == 20_020 and t.after_tax == 109_980


def test_deposit_simple_and_monthly_compound():
    assert deposit_interest(10_000_000, Decimal("0.03"), 12, "S") == 300_000
    assert deposit_interest(10_000_000, Decimal("0.03"), 6, "S") == 150_000
    # 월복리: 1e7 * ((1+0.0025)^12 - 1) = 304,159.57.. -> 304,159
    assert deposit_interest(10_000_000, Decimal("0.03"), 12, "M") == 304_159


def test_installment_monthly_compound_independent_table():
    r = Decimal("0.04") / 12
    expected = sum(100_000 * ((1 + r) ** k - 1) for k in range(1, 13))
    assert installment_interest(100_000, Decimal("0.04"), 12, "M") == int(expected)


def test_tax_truncation_boundaries(book):
    # 소득세/지방세 각각 10원 미만 절사
    for gross, it, lt in [(1, 0, 0), (71, 0, 0), (72, 10, 0), (714, 90, 0), (715, 100, 10), (999_999, 139_990, 13_990)]:
        t = withholding_on_interest(gross, book, TODAY)
        assert t.tax == it + lt, gross
    assert withholding_on_interest(0, book, TODAY).after_tax == 0


def test_unverified_rule_does_not_confirm(conn):
    book = RuleBook.load(conn)  # all DRAFT
    t = withholding_on_interest(130_000, book, TODAY)
    assert not t.confirmed and t.after_tax is None and t.tax is None
    assert t.estimate_tax == 20_020 and t.after_tax_range == (109_980, 130_000)
    assert "DRAFT" in t.reason


def test_early_termination():
    # 예금 1천만, 기본 3%, 6개월 경과, 중도해지율 50% -> 1.5% * 6/12 = 75,000
    assert early_termination_interest(kind="DEPOSIT", amount=10_000_000, base_rate="0.03",
                                      elapsed_months=6, early_ratio="0.5") == 75_000
    assert early_termination_interest(kind="DEPOSIT", amount=1, base_rate="0.03", elapsed_months=6,
                                      early_ratio=None) is None


def _cands():
    return [
        Candidate("sav", "SAVINGS", "A", "적금", 12, "S", Decimal("0.04"), Decimal("0.05"), monthly_limit_krw=300_000,
                  early_rate_ratio=Decimal("0.5")),
        Candidate("dep", "DEPOSIT", "B", "예금", 12, "S", Decimal("0.03")),
        Candidate("etf", "ETF", "C", "ETF", 12, "S", Decimal("0.08")),
        Candidate("dep24", "DEPOSIT", "B", "예금24", 24, "S", Decimal("0.03")),
    ]


def test_compare_same_money_same_period(book):
    req = CompareRequest(months=12, monthly_amount=500_000, lump_sum=0, as_of=TODAY, fallback_rate=Decimal("0"))
    rows = {r.product_key: r for r in compare(_cands(), req, book)}
    assert set(rows) == {"sav", "dep"}  # ETF not ranked, 24m excluded
    sav = rows["sav"]
    # 300k within limit, 200k excess -> fallback (0%)
    assert sav.principal == 3_600_000 and sav.fallback_principal == 2_400_000
    assert sav.gross_interest == installment_interest(300_000, Decimal("0.04"), 12)
    assert sav.rate_basis == "BASE" and any("우대조건 미확인" in n for n in sav.notes)
    assert sav.reference_max_rate_interest == installment_interest(300_000, Decimal("0.05"), 12)
    # same total money for both
    assert sav.principal + sav.fallback_principal == rows["dep"].principal + rows["dep"].fallback_principal == 6_000_000
    assert sav.total_after_tax == 6_000_000 + withholding_on_interest(sav.gross_interest, book, TODAY).after_tax


def test_compare_preferential_confirmed_uses_max(book):
    c = _cands()[0]
    c.preferential_confirmed = True
    rows = compare([c], CompareRequest(months=12, monthly_amount=300_000, as_of=TODAY), book)
    assert rows[0].rate_basis == "PREFERENTIAL_CONFIRMED" and rows[0].applied_rate == "0.05"


def test_compare_early_exit(book):
    rows = compare([_cands()[0]], CompareRequest(months=12, monthly_amount=300_000, as_of=TODAY,
                                                 early_exit_month=6), book)
    ei = installment_interest(300_000, Decimal("0.02"), 6)
    assert rows[0].early_exit_after_tax == 1_800_000 + withholding_on_interest(ei, book, TODAY).after_tax


def test_irr_matches_known_rate():
    # 100 now, 110 after 1 period -> 10%
    assert abs(irr_monthly([-100, 110]) - Decimal("0.1")) < Decimal("1e-9")
    assert irr_monthly([100, 100]) is None


def test_compare_irr_reasonable(book):
    rows = compare([_cands()[1]], CompareRequest(months=12, lump_sum=10_000_000, as_of=TODAY), book)
    # 3% simple, taxed 15.4% -> about 2.538%
    assert abs(Decimal(rows[0].irr_annual) - Decimal("0.0254")) <= Decimal("0.0001")


def test_manual_product_requires_source_and_feeds_compare(verified):
    import pytest as _pt
    from app.services.products.manual import register_manual_product
    with _pt.raises(ValueError):
        register_manual_product(verified, code="x", kind="DEPOSIT", institution="A", name="특판", term_months=12,
                                base_rate=Decimal("0.04"), source_url="", disclosed_on="2026-12-01")
    k = register_manual_product(verified, code="sp1", kind="DEPOSIT", institution="가상은행", name="특판예금",
                                term_months=12, base_rate=Decimal("0.04"), source_url="https://example.com/terms.pdf",
                                disclosed_on="2026-12-01", early_rate_ratio=Decimal("0.5"), deposit_protected=True)
    row = verified.execute("SELECT * FROM products WHERE product_key=?", (k,)).fetchone()
    assert row["early_rate_ratio"] == "0.5" and row["deposit_protected"] == 1
