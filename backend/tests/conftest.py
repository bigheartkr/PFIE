from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.core.config import ROOT, Settings
from app.core.db import open_db
from app.services.collection.registry import seed_sources
from app.services.tax.rules import RuleBook, seed_rules, verify_rule

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def conn(tmp_path):
    c = open_db(tmp_path / "t.db")
    seed_rules(c, ROOT / "config" / "tax_rules.seed.yaml")
    seed_sources(c, ROOT / "config" / "sources.seed.yaml")
    yield c
    c.close()


@pytest.fixture
def verified(conn):
    for rid, v in [("KR_WITHHOLDING_INTEREST", 1), ("KR_DEPOSIT_PROTECTION", 1), ("KR_DEPOSIT_PROTECTION", 2),
                   ("KR_ISA", 1), ("KR_PENSION_CREDIT", 1), ("KR_PENSION_WITHDRAWAL", 1)]:
        verify_rule(conn, rid, v)
    return conn


@pytest.fixture
def book(verified):
    return RuleBook.load(verified)


@pytest.fixture
def settings(tmp_path):
    s = Settings()
    s.db_path = tmp_path / "t.db"
    s.report_dir = tmp_path / "reports"
    s.backup_dir = tmp_path / "backups"
    s.web_sources_path = tmp_path / "no_web_sources.yaml"   # no network in tests
    return s


TODAY = date(2026, 12, 7)
