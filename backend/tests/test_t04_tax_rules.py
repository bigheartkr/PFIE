"""T04 세제 규칙: 시행일 경계, 미확인 규칙, 절세와 수익 중복 방지."""
from datetime import date

import pytest

from app.services.tax.engine import deposit_protection_limit, isa_tax, pension_credit, pension_withdrawal_rate
from app.services.tax.rules import RuleBook, RuleNotFound, retire_rule, verify_rule


def test_effective_date_boundary(book):
    assert deposit_protection_limit(book, date(2025, 8, 31)) == (50_000_000, True)
    assert deposit_protection_limit(book, date(2025, 9, 1)) == (100_000_000, True)


def test_draft_rules_flagged(conn):
    b = RuleBook.load(conn)
    assert deposit_protection_limit(b, date(2026, 1, 1)) == (100_000_000, False)
    t = isa_tax(5_000_000, "GENERAL", b, date(2026, 1, 1))
    assert not t.confirmed and t.estimate_tax == 297_000


def test_isa(book):
    t = isa_tax(5_000_000, "GENERAL", book, date(2026, 1, 1))
    assert t.confirmed and t.tax == 297_000  # (5,000,000-2,000,000)*9.9%
    assert isa_tax(3_000_000, "LOW_INCOME", book, date(2026, 1, 1)).tax == 0


def test_pension_credit_limits_and_determined_tax_cap(book):
    c = pension_credit(8_000_000, 3_000_000, 50_000_000, 10_000_000, book, date(2026, 1, 1))
    assert c.eligible_contribution == 9_000_000 and c.credit == 1_485_000 and c.credit_rate == "0.165"
    c = pension_credit(6_000_000, 0, 80_000_000, 500_000, book, date(2026, 1, 1))
    assert c.credit == 500_000 and c.capped_by_determined_tax  # 실제 결정세액 한도
    assert "별도" in c.note  # 세액공제는 투자수익과 분리


def test_pension_withdrawal_brackets(book):
    assert pension_withdrawal_rate(65, book, date(2026, 1, 1))[0] == "0.055"
    assert pension_withdrawal_rate(70, book, date(2026, 1, 1))[0] == "0.044"
    assert pension_withdrawal_rate(85, book, date(2026, 1, 1))[0] == "0.033"


def test_verify_and_retire(conn):
    with pytest.raises(RuleNotFound):
        verify_rule(conn, "NOPE", 1)
    verify_rule(conn, "KR_ISA", 1)
    with pytest.raises(RuleNotFound):
        verify_rule(conn, "KR_ISA", 1)  # already verified
    retire_rule(conn, "KR_ISA", 1)
    with pytest.raises(RuleNotFound):
        RuleBook.load(conn).find("ISA", date(2026, 1, 1))
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity='tax_rule'").fetchone()[0] == 2
