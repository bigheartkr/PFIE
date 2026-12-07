"""T06 장애 복구: 강제 종료 후 중복 없이 재개, 404/429/5xx, 30일 이상 미실행, 잠금, 알림 중복 0."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.jobs.lock import LockBusy
from app.jobs.runner import RunContext, StepCrash, execute, get_run
from app.providers.financial_data.base import FetchError
from app.providers.financial_data.mock import MockAdapter
from app.services.collection.http import HttpClient
from app.services.collection.registry import collect_source, set_source_status
from app.services.ledger.ledger import add_account, add_holding, add_member
from app.services.reporting.alerts import maturity_alerts
from app.services.retirement.scenarios import design_profile, save_scenario

T0 = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def ctx_for(conn, settings, clock, **kw):
    return RunContext(conn=conn, settings=settings, clock=clock,
                      adapter_factory=kw.pop("factory", lambda src, client: MockAdapter()), **kw)


def test_full_run_success_and_report(conn, settings):
    set_source_status(conn, "mock", "ACTIVE")
    save_scenario(conn, "base", design_profile(300_000_000))
    out = execute(ctx_for(conn, settings, Clock(T0)), "INCREMENTAL")
    assert out["status"] == "SUCCESS", out
    r = get_run(conn, out["run_id"])
    assert [s["step"] for s in r["steps"]][-1] == "report"
    md = conn.execute("SELECT content_md FROM reports").fetchone()[0]
    assert "오늘 검토할 사항" in md and "데이터 상태: 정상 1개" in md
    assert list(settings.report_dir.glob("daily-*.md")) and not list(settings.report_dir.glob(".tmp-*"))


def test_crash_then_resume_without_duplicates(conn, settings):
    set_source_status(conn, "mock", "ACTIVE")
    clock = Clock(T0)

    def crash(step):
        if step == "analyze_products":
            raise StepCrash()
    with pytest.raises(StepCrash):
        execute(ctx_for(conn, settings, clock, after_step=crash, owner="A"))
    assert conn.execute("SELECT status FROM runs").fetchone()[0] == "RUNNING"
    snaps = conn.execute("SELECT COUNT(*) FROM product_snapshots").fetchone()[0]
    # another process right away: lock is fresh -> busy
    with pytest.raises(LockBusy):
        execute(ctx_for(conn, settings, Clock(T0 + timedelta(seconds=10)), owner="B"))
    # after stale timeout, take over and resume same run
    calls = []
    fac = lambda src, client: (calls.append(1), MockAdapter())[1]
    out = execute(ctx_for(conn, settings, Clock(T0 + timedelta(minutes=10)), owner="B", factory=fac))
    assert out["status"] == "SUCCESS"
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert calls == []  # collect step reused, not re-run
    assert conn.execute("SELECT COUNT(*) FROM product_snapshots").fetchone()[0] == snaps
    assert conn.execute("SELECT COUNT(*) FROM run_steps").fetchone()[0] == 8
    assert conn.execute("SELECT COUNT(*) FROM job_lock").fetchone()[0] == 0


def test_partial_failure_is_partial(conn, settings):
    set_source_status(conn, "mock", "ACTIVE")
    fac = lambda src, client: MockAdapter(fail=FetchError("SERVER", "503 after retries", 503))
    out = execute(ctx_for(conn, settings, Clock(T0), factory=fac))
    assert out["status"] == "PARTIAL"
    r = get_run(conn, out["run_id"])
    assert r["missing"][0]["error_code"] == "SERVER"
    md = conn.execute("SELECT content_md FROM reports").fetchone()[0]
    assert "최신으로 표시하지 않음" in md


def _client(handler, sleeps):
    return HttpClient({"finlife.fss.or.kr"}, transport=httpx.MockTransport(handler), sleep=sleeps.append)


def test_http_429_retry_after_and_5xx_backoff():
    seq = [httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(503), httpx.Response(200, json={"ok": 1})]
    sleeps = []
    c = _client(lambda r: seq.pop(0), sleeps)
    assert c.get_json("https://finlife.fss.or.kr/x") == {"ok": 1}
    assert sleeps == [7.0, 2]
    sleeps = []
    c = _client(lambda r: httpx.Response(500), sleeps)
    with pytest.raises(FetchError) as e:
        c.get_json("https://finlife.fss.or.kr/x")
    assert e.value.code == "SERVER" and sleeps == [1, 2, 4]


def test_401_no_retry_404_disables_after_three(conn):
    sleeps = []
    c = _client(lambda r: httpx.Response(401), sleeps)
    with pytest.raises(FetchError) as e:
        c.get_json("https://finlife.fss.or.kr/x")
    assert e.value.code == "AUTH" and sleeps == []
    set_source_status(conn, "mock", "ACTIVE")
    fac = lambda src, client: MockAdapter(fail=FetchError("GONE", "404", 404))
    for i in range(3):
        o = collect_source(conn, "mock", now=T0 + timedelta(days=i), run_id=None, client=c, factory=fac)
        assert o.status == "FAILED"
    assert conn.execute("SELECT status FROM sources WHERE source_id='mock'").fetchone()[0] == "DISABLED"


def test_catch_up_after_30_days(conn, settings):
    set_source_status(conn, "mock", "ACTIVE")
    execute(ctx_for(conn, settings, Clock(T0)))
    out = execute(ctx_for(conn, settings, Clock(T0 + timedelta(days=45))))
    r = get_run(conn, out["run_id"])
    assert r["summary"]["catch_up"]["days_since_last"] == 45
    cov = conn.execute("SELECT status, period_start, period_end FROM coverage WHERE source_id='mock'").fetchall()
    assert [tuple(x) for x in cov] == [("UNRECOVERABLE", "2026-12-07", "2027-01-21")]
    md = conn.execute("SELECT content_md FROM reports ORDER BY created_at DESC").fetchone()[0]
    assert "45일 동안 실행되지 않음" in md and "복원 불가" in md


def test_maturity_alerts_once(conn):
    add_member(conn, "self", "본인", 1970)
    add_account(conn, "bank", "가상은행", "self", "BANK")
    add_holding(conn, account_id="bank", instrument_id="정기예금", kind="DEPOSIT", principal_krw=1, maturity_on="2027-01-01",
                holding_id="h1")
    from datetime import date
    assert maturity_alerts(conn, date(2026, 11, 20)) == 0   # 42 days
    assert maturity_alerts(conn, date(2026, 12, 2)) == 1    # 30 days
    assert maturity_alerts(conn, date(2026, 12, 3)) == 0    # duplicate suppressed
    # run delayed: skipped the 7-day point, now 1 day left -> only the 1-day alert
    assert maturity_alerts(conn, date(2026, 12, 31)) == 1
    keys = [r[0] for r in conn.execute("SELECT alert_key FROM alerts ORDER BY alert_id")]
    assert keys == ["maturity:h1:30", "maturity:h1:1"]
