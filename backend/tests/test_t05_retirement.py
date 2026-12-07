"""T05 은퇴 계산: 0% 수익, 물가 0%, 조기 퇴직, 잔액 부족, 주택매각·유족·주택연금."""
import copy

from app.services.retirement.model import Assumptions, Housing, Member, OneOff, Pension, ReverseMortgage
from app.services.retirement.scenarios import (design_profile, early_retirement, housing_switch, load_scenario,
                                               run_and_store, save_scenario, survivor)
from app.services.retirement.simulator import input_hash, simulate
from app.services.retirement.stress import stress_grid


def flat(**kw) -> Assumptions:
    base = dict(start_ym="2027-01", base_year=2027, initial_balance_krw=100_000_000, monthly_living_krw=2_000_000,
                members=[Member("a", birth_ym="1970-01")], annual_return="0", inflation="0", end_age=60)
    base.update(kw)
    return Assumptions(**base)


def test_zero_return_zero_inflation_is_plain_arithmetic():
    r = simulate(flat())
    # age 57 in 2027-01 ... through 60 → 2030-12 = 48 months
    assert len(r.months) == 48
    assert r.months[0].close == 98_000_000
    assert r.months[-1].close == 100_000_000 - 2_000_000 * 48 == 4_000_000
    assert r.first_shortfall_ym is None and r.total_unfunded == 0


def test_shortfall_never_earns_returns():
    r = simulate(flat(initial_balance_krw=10_000_000, annual_return="0.10"))
    first = r.first_shortfall_ym
    assert first is not None
    after = [m for m in r.months if m.ym > first]
    assert all(m.open == 0 and m.investment_return == 0 for m in after)
    assert all(m.unfunded == 2_000_000 for m in after)
    assert r.total_unfunded == sum(m.unfunded for m in r.months)
    assert all(m.close >= 0 for m in r.months)


def test_inflation_example_from_design():
    # 기획서: 생활비 2,400만 원, 연 2% 물가 → 1년 후 2,448만 원
    a = flat(base_year=2026, inflation="0.02", initial_balance_krw=10**10)
    r = simulate(a)
    assert r.years[0].year == 2027 and r.years[0].living == 24_480_000


def test_monthly_compound_conversion():
    a = flat(annual_return="0.12", monthly_living_krw=0, initial_balance_krw=100_000_000)
    r = simulate(a)
    # 12 months of monthly-compounded 12% annual = exactly +12% (rounding down per month)
    assert abs(r.months[11].close - 112_000_000) < 20


def test_early_retirement_stops_salary_and_pays_severance():
    m = Member("a", birth_ym="1970-01", retire_ym="2030-01", salary_monthly_net_krw=3_000_000)
    base = flat(members=[m])
    early = early_retirement(base, "2028-07", severance_net_krw=50_000_000)
    rb, re = simulate(base), simulate(early)
    sal = {x.ym: x.salary for x in re.months}
    assert sal["2028-06"] == 3_000_000 and sal["2028-07"] == 50_000_000 and sal["2028-08"] == 0
    assert re.end_balance < rb.end_balance


def test_house_sale_conversion_matches_design_example():
    a = flat(initial_balance_krw=0, monthly_living_krw=0, housing=Housing(value_krw=900_000_000))
    a = housing_switch(a, "2027-06", 900_000_000, 330_000_000, 70_000_000)
    r = simulate(a)
    m = {x.ym: x for x in r.months}["2027-06"]
    assert m.asset_conversion == 500_000_000 and m.close == 500_000_000
    assert m.home_value == 330_000_000
    # house value never enters the financial balance
    assert r.months[0].close == 0 and r.months[0].home_net == 900_000_000


def test_pension_indexed_and_survivor():
    p = Pension(start_ym="2027-01", monthly_krw=900_000, base_year=2027, confirmed=True)
    a = flat(members=[Member("a", birth_ym="1970-01", pension=p, death_ym="2028-01"),
                      Member("b", birth_ym="1970-01")],
             initial_balance_krw=10**10, inflation="0.02")
    r = simulate(a)
    m = {x.ym: x for x in r.months}
    assert m["2027-01"].pension == 900_000
    assert m["2028-01"].pension == int(900_000 * 1.02 * 0.6)  # 유족연금 60%
    assert m["2027-12"].living == 2_000_000
    assert m["2028-01"].living == int(2_000_000 * 1.02 * 0.7)
    assert r.needs_check == []  # pension confirmed


def test_survivor_helper_and_stop_when_all_dead():
    a = flat(members=[Member("a", birth_ym="1970-01")], end_age=100)
    r = simulate(survivor(a, "a", "2029-01"))
    assert r.months[-1].ym == "2028-12"


def test_reverse_mortgage_loan_tracked_separately():
    rm = ReverseMortgage(start_ym="2027-01", monthly_krw=1_000_000, loan_rate="0.04", upfront_fee_rate="0.015",
                         annual_fee_rate="0.0075")
    a = flat(initial_balance_krw=0, monthly_living_krw=1_000_000,
             housing=Housing(value_krw=400_000_000, reverse_mortgage=rm))
    r = simulate(a)
    assert r.first_shortfall_ym is None  # RM payment covers living exactly
    first, last = r.months[0], r.months[-1]
    assert first.reverse_mortgage == 1_000_000 and first.rm_loan > 6_000_000  # upfront fee + payment
    assert last.rm_loan > 48_000_000  # interest + fees accrue
    assert last.home_net == last.home_value - last.rm_loan
    assert all(m.close == 0 for m in r.months)  # never adds house value to financial balance


def test_step_up_reverse_mortgage():
    rm = ReverseMortgage(start_ym="2027-01", monthly_krw=1_000_000, payment_type="STEP_UP", step_rate="0.045",
                         step_years=3)
    r = simulate(flat(initial_balance_krw=10**9, housing=Housing(value_krw=400_000_000, reverse_mortgage=rm)))
    m = {x.ym: x.reverse_mortgage for x in r.months}
    assert m["2029-12"] == 1_000_000 and m["2030-01"] == 1_045_000


def test_one_off_and_initial_loss_and_emergency_floor():
    a = flat(one_offs=[OneOff("2027-03", 30_000_000, "의료")], initial_loss="0.2", emergency_floor_krw=24_000_000)
    r = simulate(a)
    assert r.months[0].investment_return == -20_000_000
    assert {x.ym: x.one_off for x in r.months}["2027-03"] == 30_000_000
    assert not r.emergency_maintained and r.first_emergency_breach_ym == "2028-02"  # 100-20-2x3-30=44M, -2M/월 → 2028-02에 24M 미만


def test_reproducible_hash_and_persistence(conn):
    a = design_profile(300_000_000)
    assert input_hash(a) == input_hash(copy.deepcopy(a))
    sid, ver = save_scenario(conn, "base", a)
    b, _ = load_scenario(conn, sid)
    assert input_hash(b) == input_hash(a)
    rid, res = run_and_store(conn, sid)
    assert conn.execute("SELECT COUNT(*) FROM monthly_results WHERE sim_run_id=?", (rid,)).fetchone()[0] == len(res.months)
    assert save_scenario(conn, "base v2", a, sid)[1] == 2


def test_design_profile_runs_to_100():
    r = simulate(design_profile(300_000_000))
    assert r.months[-1].ym == "2070-12" and r.months[-1].age == 100
    assert any("국민연금" in c for c in r.needs_check)


def test_stress_grid():
    cells = stress_grid(flat(initial_balance_krw=60_000_000, end_age=62))
    assert len(cells) == 9
    worst = [c for c in cells if c.inflation == "0.03" and c.annual_return == "0"][0]
    best = [c for c in cells if c.inflation == "0.01" and c.annual_return == "0.04"][0]
    assert worst.total_unfunded > best.total_unfunded
