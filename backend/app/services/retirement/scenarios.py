"""Preset scenarios from the master design profile + persistence."""
from __future__ import annotations

import copy
import json
import uuid

from ... import ENGINE_VERSION
from ...core.clock import to_iso, utcnow
from ...core.db import tx
from .model import Assumptions, HouseSale, Housing, Member, Pension
from .simulator import SimResult, simulate


def design_profile(initial_balance_krw: int = 0) -> Assumptions:
    """기획서 02장 초기 프로필 (부부 1970년생, 2030 은퇴, 생활비 200만, 연금 90만, 자가 9억).

    Unknown values (급여, 잔액, 퇴직금) are 0 until the user enters them.
    """
    return Assumptions(
        start_ym="2027-01", base_year=2026, initial_balance_krw=initial_balance_krw,
        monthly_living_krw=2_000_000,
        members=[
            Member("self", birth_ym="1970-01", retire_ym="2030-01",
                   pension=Pension(start_ym="2035-01", monthly_krw=900_000, base_year=2026)),
            Member("spouse", birth_ym="1970-01"),
        ],
        emergency_floor_krw=24_000_000,
        housing=Housing(value_krw=900_000_000),
        primary_member_id="self",
    )


def early_retirement(base: Assumptions, retire_ym: str, severance_net_krw: int = 0) -> Assumptions:
    a = copy.deepcopy(base)
    for m in a.members:
        if m.member_id == (a.primary_member_id or a.members[0].member_id):
            m.retire_ym = retire_ym
            m.severance_net_krw = severance_net_krw
    return a


def housing_switch(base: Assumptions, ym: str, price: int, buy: int, costs: int) -> Assumptions:
    a = copy.deepcopy(base)
    assert a.housing is not None
    a.housing.sale = HouseSale(ym=ym, price_krw=price, buy_price_krw=buy, costs_krw=costs)
    return a


def survivor(base: Assumptions, member_id: str, death_ym: str) -> Assumptions:
    a = copy.deepcopy(base)
    for m in a.members:
        if m.member_id == member_id:
            m.death_ym = death_ym
    return a


def save_scenario(conn, name: str, a: Assumptions, scenario_id: str | None = None) -> tuple[str, int]:
    sid = scenario_id or f"sc_{uuid.uuid4().hex[:10]}"
    with tx(conn):
        row = conn.execute("SELECT version FROM scenarios WHERE scenario_id=?", (sid,)).fetchone()
        ver = (row["version"] + 1) if row else 1
        conn.execute("INSERT OR REPLACE INTO scenarios VALUES (?,?,?,?,?)",
                     (sid, name, ver, json.dumps(a.to_dict(), ensure_ascii=False), to_iso(utcnow())))
    return sid, ver


def load_scenario(conn, sid: str) -> tuple[Assumptions, int]:
    row = conn.execute("SELECT * FROM scenarios WHERE scenario_id=?", (sid,)).fetchone()
    if not row:
        raise KeyError(sid)
    return Assumptions.from_dict(json.loads(row["assumptions_json"])), row["version"]


def run_and_store(conn, sid: str) -> tuple[str, SimResult]:
    a, ver = load_scenario(conn, sid)
    res = simulate(a)
    rid = f"sim_{uuid.uuid4().hex[:10]}"
    with tx(conn):
        conn.execute("INSERT INTO scenario_runs VALUES (?,?,?,?,?,?,?)",
                     (rid, sid, ver, res.input_hash, ENGINE_VERSION, to_iso(utcnow()),
                      json.dumps(res.summary(), ensure_ascii=False)))
        conn.executemany(
            "INSERT INTO monthly_results VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(rid, r.ym, r.income, r.expense, r.tax, r.investment_return, r.asset_conversion, r.close,
              r.unfunded, r.home_net, r.real_balance) for r in res.months])
    return rid, res
