"""기획서 09장: 예금자보호 집중도, 추천 점수·차단 조건."""
from datetime import date

from app.services.ledger.ledger import add_account, add_holding, add_member
from app.services.risk.protection import exposures
from app.services.risk.scoring import ScoreInput, score

TODAY = date(2026, 12, 7)


def test_protection_over_limit_includes_expected_interest(verified, book):
    c = verified
    add_member(c, "self", "본인", 1970)
    add_member(c, "spouse", "배우자", 1970)
    add_account(c, "a1", "가상은행", "self", "BANK")
    add_account(c, "a2", "가상은행", "spouse", "BANK")
    add_holding(c, account_id="a1", instrument_id="예금1", kind="DEPOSIT", principal_krw=99_000_000, rate="0.03",
                valued_on="2026-12-01", maturity_on="2027-12-01", deposit_protected=True)
    add_holding(c, account_id="a2", instrument_id="예금2", kind="DEPOSIT", principal_krw=50_000_000,
                deposit_protected=None)
    ex = {e.owner: e for e in exposures(c, book, TODAY)}
    assert ex["self"].limit_krw == 100_000_000 and ex["self"].over_limit_krw == 99_000_000 + 2_970_000 - 100_000_000
    assert ex["spouse"].over_limit_krw == 0 and ex["spouse"].unknown_status_krw == 50_000_000
    assert any("확인 필요" in w for w in ex["spouse"].warnings)


def _x(key, **kw):
    base = dict(product_key=key, group="DEPOSIT", term_months=12, need_by_months=12, early_exit_allowed=True,
                principal_protected=True, deposit_protected=True, after_tax_yield=0.025, data_as_of=TODAY,
                online_join=True, preferential_confirmed=True)
    base.update(kw)
    return ScoreInput(**base)


def test_score_weights_and_blocks():
    items = [_x("a"), _x("b", after_tax_yield=0.02),
             _x("c", term_months=36, early_exit_allowed=False),
             _x("d", eligible=False), _x("e", data_as_of=date(2026, 11, 1)),
             _x("etf", group="ETF", principal_protected=False, deposit_protected=False, equity_share=1.0,
                after_tax_yield=0.07, risk_info_complete=False)]
    res = {r.product_key: r for r in score(items, emergency_shortfall_krw=1_000_000, today=TODAY)}
    assert res["a"].score == 100.0  # 5/5 on all
    assert res["b"].grades["return_cost"] < res["a"].grades["return_cost"]
    assert res["c"].blocked and "비상금 부족" in res["c"].block_reasons[0]
    assert res["d"].blocked and res["e"].blocked
    assert res["etf"].blocked and "필수 위험정보 누락" in res["etf"].block_reasons
    # ETF yield is graded only within its own group (not against deposits)
    assert res["etf"].grades["return_cost"] == 3
