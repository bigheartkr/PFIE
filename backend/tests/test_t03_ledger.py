"""T03 원장: 이체·중복 가져오기·수수료·평가손익 처리 후 대사 일치."""
import pytest

from app.services.ledger.csv_import import export_transactions_csv, import_transactions_csv
from app.services.ledger.ledger import (LedgerError, add_account, add_balance_snapshot, add_holding, add_member,
                                        cash_balance, gains, income_expense, reconcile, record_transaction,
                                        record_transfer, unmatched_transfers)
from app.services.ledger.liquidity import compute_liquidity

from .conftest import TODAY


@pytest.fixture
def led(conn):
    add_member(conn, "self", "본인", 1970)
    add_account(conn, "bank", "가상은행", "self", "BANK")
    add_account(conn, "sec", "가상증권", "self", "SECURITIES")
    add_account(conn, "irp", "가상증권", "self", "IRP")
    return conn


def test_transfer_not_income_or_expense(led):
    record_transaction(led, account_id="bank", txn_on="2026-11-25", type="INCOME", amount_krw=4_000_000, category="SALARY")
    record_transfer(led, from_account="bank", to_account="sec", amount_krw=1_000_000, txn_on="2026-11-26", fee_krw=500)
    record_transaction(led, account_id="bank", txn_on="2026-11-27", type="EXPENSE", amount_krw=-150_000)
    f = income_expense(led, "2026-11-01", "2026-11-30")
    assert f.income == 4_000_000 and f.expense == 150_500 and f.transfers_excluded == 2_000_000
    assert cash_balance(led, "bank") == 4_000_000 - 1_000_000 - 500 - 150_000
    assert cash_balance(led, "sec") == 1_000_000
    assert unmatched_transfers(led) == []


def test_transfer_requires_pair(led):
    with pytest.raises(LedgerError):
        record_transaction(led, account_id="bank", txn_on="2026-11-01", type="TRANSFER_IN", amount_krw=1)


def test_csv_duplicate_import_and_atomicity(led):
    csv = ("date,type,amount,fee,tax,memo\n2026-11-01,INCOME,3000000,0,0,급여\n"
           "2026-11-02,EXPENSE,10000,0,0,커피\n2026-11-02,EXPENSE,10000,0,0,커피\n")
    r1 = import_transactions_csv(led, "bank", csv)
    assert (r1.inserted, r1.duplicates) == (3, 0)  # identical rows in one file are both real
    r2 = import_transactions_csv(led, "bank", csv)
    assert (r2.inserted, r2.duplicates) == (0, 3)
    bad = "date,type,amount\n2026-11-03,EXPENSE,1000\n2026-11-04,EXPENSE,=1+1\n"
    with pytest.raises(LedgerError):
        import_transactions_csv(led, "bank", bad)
    assert cash_balance(led, "bank") == 2_980_000  # nothing from the bad file


def test_csv_export_formula_injection(led):
    record_transaction(led, account_id="bank", txn_on="2026-11-01", type="EXPENSE", amount_krw=1, memo="=HYPERLINK(\"x\")")
    out = export_transactions_csv(led)
    assert "'=HYPERLINK" in out


def test_fees_sell_gains_and_unrealized(led):
    h = add_holding(led, account_id="sec", instrument_id="ETF-A", kind="ETF", principal_krw=1_000_000,
                    valuation_krw=1_200_000)
    record_transaction(led, account_id="sec", txn_on="2026-11-10", type="SELL", amount_krw=600_000, fee_krw=1_000,
                       tax_krw=0, holding_id=h, cost_basis_krw=500_000)
    record_transaction(led, account_id="sec", txn_on="2026-11-11", type="DIVIDEND", amount_krw=10_000, tax_krw=1_540)
    g = gains(led)
    assert g.realized == 99_000 and g.unrealized == 200_000 and g.dividends == 10_000


def test_reconcile_detects_mismatch(led):
    add_balance_snapshot(led, "bank", "2026-10-31", 1_000_000)
    record_transaction(led, account_id="bank", txn_on="2026-11-05", type="EXPENSE", amount_krw=100_000)
    add_balance_snapshot(led, "bank", "2026-11-30", 900_000)
    assert reconcile(led, "bank") == []
    add_balance_snapshot(led, "bank", "2026-12-05", 850_000)
    issues = reconcile(led, "bank")
    assert len(issues) == 1 and issues[0].diff == -50_000


def test_liquidity_excludes_pension_house_unrealized_locked(led):
    add_balance_snapshot(led, "bank", "2026-12-01", 30_000_000)
    add_balance_snapshot(led, "irp", "2026-12-01", 50_000_000)
    add_holding(led, account_id="bank", instrument_id="정기예금", kind="DEPOSIT", principal_krw=20_000_000,
                maturity_on="2027-06-01")
    add_holding(led, account_id="bank", instrument_id="만기예금", kind="DEPOSIT", principal_krw=5_000_000,
                maturity_on="2026-12-01")
    add_holding(led, account_id="sec", instrument_id="ETF", kind="ETF", principal_krw=10_000_000, valuation_krw=13_000_000)
    L = compute_liquidity(led, as_of=TODAY, monthly_essential_krw=2_000_000, emergency_months=12, committed_krw=1_000_000)
    assert L.immediate_krw == 35_000_000
    assert L.locked_maturity_krw == 20_000_000 and L.pension_locked_krw == 50_000_000
    assert L.market_krw_at_cost_floor == 10_000_000 and L.unrealized_gain_excluded == 3_000_000
    assert L.emergency_target_krw == 24_000_000 and L.emergency_shortfall_krw == 0
    assert L.investable_krw == 35_000_000 - 1_000_000 - 24_000_000
    with pytest.raises(ValueError):
        compute_liquidity(led, as_of=TODAY, monthly_essential_krw=1, emergency_months=25)
