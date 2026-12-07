"""Run orchestration: modes, steps, resume, lock/heartbeat, budget, catch-up (기획서 11장)."""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Callable

from ..core.clock import from_iso, kst_today, to_iso, utcnow
from ..core.config import Settings
from ..core.db import tx
from ..services.collection.http import HttpClient
from ..services.collection.registry import AdapterFactory, allowed_hosts, collect_source, default_adapter_factory
from ..services.ledger.ledger import reconcile
from ..services.ledger.liquidity import compute_liquidity
from ..services.reporting.alerts import add_alert, change_alerts, list_alerts, maturity_alerts
from ..services.reporting.daily import build_daily, save_report
from ..services.retirement.scenarios import run_and_store
from ..services.risk.protection import exposures
from ..services.tax.rules import RuleBook
from . import lock

MODES = ("QUICK", "INCREMENTAL", "DEEP", "FULL")
STEPS = ("collect", "collect_web", "detect_changes", "analyze_products", "personal_check", "retirement", "alerts", "report")
LOCK_NAME = "pfie-run"


class StepCrash(BaseException):
    """Used by tests to simulate a hard kill between steps (not caught by the runner)."""


@dataclass
class RunContext:
    conn: object
    settings: Settings
    clock: Callable[[], datetime] = utcnow
    adapter_factory: AdapterFactory = default_adapter_factory
    http_factory: Callable[[set[str]], HttpClient] | None = None
    after_step: Callable[[str], None] | None = None
    web_engine_factory: Callable | None = None   # (conn, cfg) -> wdce.Engine; tests inject fakes
    owner: str = field(default_factory=lambda: f"pid{os.getpid()}-{uuid.uuid4().hex[:6]}")


def monthly_essential(conn) -> int:
    total = 0
    for r in conn.execute("SELECT amount_krw, frequency FROM cashflow_rules WHERE direction='OUT' AND essential=1 "
                          "AND frequency IN ('MONTHLY','YEARLY')"):
        total += r["amount_krw"] if r["frequency"] == "MONTHLY" else r["amount_krw"] // 12
    return total


def _client(ctx: RunContext) -> HttpClient:
    hosts = allowed_hosts(ctx.conn)
    return ctx.http_factory(hosts) if ctx.http_factory else HttpClient(hosts)


# --- steps -------------------------------------------------------------------
def step_collect(ctx: RunContext, run: dict, state: dict) -> tuple[str, dict]:
    if run["mode"] == "QUICK":
        return "SKIPPED", {"reason": "QUICK: 저장된 정보 사용"}
    conn, now = ctx.conn, ctx.clock()
    done = {r["source_id"] for r in conn.execute(
        "SELECT source_id FROM collection_runs WHERE run_id=? AND status='SUCCESS'", (run["run_id"],))}
    outs = []
    client = _client(ctx)
    for s in conn.execute("SELECT source_id FROM sources WHERE status='ACTIVE' ORDER BY source_id").fetchall():
        if s["source_id"] in done:      # resumed run: don't collect twice
            outs.append({"source_id": s["source_id"], "status": "SUCCESS", "items": 0, "reused": True})
            continue
        o = collect_source(conn, s["source_id"], now=now, run_id=run["run_id"], client=client,
                           factory=ctx.adapter_factory)
        outs.append(asdict(o))
    status = "SUCCESS" if all(o["status"] == "SUCCESS" for o in outs) else "PARTIAL"
    return status, {"sources": outs, "http_calls": client.calls}


def step_collect_web(ctx: RunContext, run: dict, state: dict) -> tuple[str, dict]:
    """웹 검색·뉴스·정책 소식: WDCE 엔진으로 수집."""
    if run["mode"] == "QUICK":
        return "SKIPPED", {"reason": "QUICK: 저장된 정보 사용"}
    from ..services.collection.web import build_engine, collect_web, load_web_config, purge_expired
    cfg = load_web_config(ctx.settings.web_sources_path)
    if cfg is None:
        return "SKIPPED", {"reason": f"WDCE 소스 설정 없음: {ctx.settings.web_sources_path}"}
    now = ctx.clock()
    done = {r["source_name"] for r in ctx.conn.execute(
        "SELECT source_name FROM web_collect_runs WHERE run_id=? AND status='SUCCESS'", (run["run_id"],))}
    engine = ctx.web_engine_factory(ctx.conn, cfg) if ctx.web_engine_factory else build_engine(ctx.conn, cfg)
    outs = [asdict(o) for o in collect_web(ctx.conn, cfg, now=now, run_id=run["run_id"], engine=engine, skip=done)]
    purged = purge_expired(ctx.conn, now)
    bad = [o for o in outs if o["status"] in ("FAILED", "POLICY_BLOCKED")]
    return ("PARTIAL" if bad else "SUCCESS"), {"sources": outs, "purged_expired": purged}


def step_detect_changes(ctx, run, state):
    n = change_alerts(ctx.conn, run["started_at"])
    rows = ctx.conn.execute("SELECT COUNT(*) FROM product_changes WHERE detected_at>=?", (run["started_at"],)).fetchone()[0]
    return "SUCCESS", {"changes": rows, "alerts": n}


def step_analyze_products(ctx, run, state):
    today = kst_today(ctx.clock())
    cutoff = (today - timedelta(days=ctx.settings.stale_after_days)).isoformat()
    fresh = ctx.conn.execute("SELECT COUNT(*) FROM products WHERE sale_status='ON_SALE' AND substr(last_seen_at,1,10)>=?",
                             (cutoff,)).fetchone()[0]
    stale = ctx.conn.execute("SELECT COUNT(*) FROM products WHERE sale_status='ON_SALE' AND substr(last_seen_at,1,10)<?",
                             (cutoff,)).fetchone()[0]
    return "SUCCESS", {"fresh_products": fresh, "stale_products": stale}


def step_personal_check(ctx, run, state):
    conn, now = ctx.conn, ctx.clock()
    today = kst_today(now)
    ess = monthly_essential(conn)
    liq = compute_liquidity(conn, as_of=today, monthly_essential_krw=ess, emergency_months=ctx.settings.emergency_months)
    book = RuleBook.load(conn)
    exp = [asdict(e) for e in exposures(conn, book, today)]
    issues = []
    for a in conn.execute("SELECT account_id FROM accounts"):
        issues += [asdict(i) for i in reconcile(conn, a["account_id"])]
    needs = []
    if ess == 0:
        needs.append("필수 생활비(반복 지출) 미등록")
    if conn.execute("SELECT COUNT(*) FROM tax_rules WHERE status='VERIFIED'").fetchone()[0] == 0:
        needs.append("세제 규칙이 모두 미확인(DRAFT): 세후 금액 미확정")
    for e in exp:
        needs += e["warnings"]
    if issues:
        needs.append(f"원장 대사 불일치 {len(issues)}건")
    return "SUCCESS", {"liquidity": asdict(liq), "protection": exp, "reconcile_issues": issues, "needs_check": needs}


def step_retirement(ctx, run, state):
    conn = ctx.conn
    out = []
    for s in conn.execute("SELECT scenario_id, name FROM scenarios ORDER BY scenario_id").fetchall():
        rid, res = run_and_store(conn, s["scenario_id"])
        out.append({"scenario_id": s["scenario_id"], "name": s["name"], "sim_run_id": rid, **res.summary()})
    return "SUCCESS", {"scenarios": out}


def step_alerts(ctx, run, state):
    today = kst_today(ctx.clock())
    n = maturity_alerts(ctx.conn, today)
    pc = state.get("personal_check", {})
    liq = pc.get("liquidity")
    if liq and liq["emergency_shortfall_krw"] > 0:
        n += add_alert(ctx.conn, f"emergency:{today:%Y-%m}", "CASH_SHORTFALL",
                       f"비상금 목표 미달 {liq['emergency_shortfall_krw']:,}원")
    for s in state.get("retirement", {}).get("scenarios", []):
        if s.get("first_shortfall_ym"):
            n += add_alert(ctx.conn, f"retire_short:{s['input_hash'][:16]}", "CASH_SHORTFALL",
                           f"시나리오 {s['name']}: {s['first_shortfall_ym']} 자금 부족 예상")
    return "SUCCESS", {"new_alerts": n}


def step_report(ctx, run, state):
    now = ctx.clock()
    pc = state.get("personal_check", {})
    srcs = state.get("collect", {}).get("sources", []) + state.get("collect_web", {}).get("sources", [])
    from ..services.collection.web import recent_items
    web = recent_items(ctx.conn, run["started_at"])
    changes = [dict(r) for r in ctx.conn.execute(
        "SELECT c.*, p.name, p.institution, p.source_url FROM product_changes c LEFT JOIN products p USING(product_key)"
        " WHERE c.detected_at>=? ORDER BY c.id", (run["started_at"],))]
    needs = list(pc.get("needs_check", []))
    if state.get("catch_up", {}).get("note"):
        needs.append(state["catch_up"]["note"])
    md = build_daily(now=now, liquidity=pc.get("liquidity"), alerts=list_alerts(ctx.conn, undelivered_only=True),
                     source_status=srcs, changes=changes, needs_check=needs,
                     retirement=state.get("retirement", {}).get("scenarios", []),
                     stale_products=state.get("analyze_products", {}).get("stale_products", 0), web_items=web)
    rid = save_report(ctx.conn, run_id=run["run_id"], kind="DAILY", content=md,
                      report_dir=ctx.settings.report_dir, now=now)
    return "SUCCESS", {"report_id": rid}


STEP_FUNCS = {"collect": step_collect, "collect_web": step_collect_web, "detect_changes": step_detect_changes,
              "analyze_products": step_analyze_products, "personal_check": step_personal_check,
              "retirement": step_retirement, "alerts": step_alerts, "report": step_report}


# --- orchestration -----------------------------------------------------------
def _catch_up(conn, now: datetime) -> dict:
    row = conn.execute("SELECT MAX(finished_at) FROM runs WHERE status IN ('SUCCESS','PARTIAL')").fetchone()[0]
    if not row:
        return {"days_since_last": None}
    days = (now - from_iso(row)).days
    out = {"days_since_last": days}
    if days >= 30:
        out["note"] = (f"{days}일 동안 실행되지 않음: 시계열은 소급 수집, 스냅샷형 상품의 해당 기간 변경 이력은 확인 불가")
    return out


def start_or_resume(ctx: RunContext, mode: str = "INCREMENTAL") -> str:
    if mode not in MODES:
        raise ValueError(mode)
    conn, now = ctx.conn, ctx.clock()
    took_over = lock.acquire(conn, LOCK_NAME, ctx.owner, now, ctx.settings.execution.stale_lock_seconds)
    crashed = conn.execute("SELECT run_id FROM runs WHERE status='RUNNING' ORDER BY started_at DESC LIMIT 1").fetchone()
    with tx(conn):
        if crashed:
            run_id = crashed["run_id"]
            conn.execute("UPDATE runs SET heartbeat_at=? WHERE run_id=?", (to_iso(now), run_id))
        else:
            run_id = f"run_{now.strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"
            conn.execute("INSERT INTO runs(run_id, mode, status, started_at, heartbeat_at, summary_json) "
                         "VALUES (?,?, 'RUNNING', ?, ?, ?)",
                         (run_id, mode, to_iso(now), to_iso(now),
                          json.dumps({"catch_up": _catch_up(conn, now), "took_over_lock": took_over})))
    return run_id


def execute(ctx: RunContext, mode: str = "INCREMENTAL") -> dict:
    conn = ctx.conn
    run_id = start_or_resume(ctx, mode)
    try:
        run = dict(conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone())
        summary = json.loads(run["summary_json"])
        state: dict = {"catch_up": summary.get("catch_up", {})}
        for r in conn.execute("SELECT step, output_json FROM run_steps WHERE run_id=?", (run_id,)):
            state[r["step"]] = json.loads(r["output_json"])
        statuses = {r["step"]: r["status"] for r in conn.execute(
            "SELECT step, status FROM run_steps WHERE run_id=?", (run_id,))}
        for step in STEPS:
            if step in statuses:                     # resume: reuse completed step
                continue
            now = ctx.clock()
            lock.heartbeat(conn, LOCK_NAME, ctx.owner, now)
            try:
                st, out = STEP_FUNCS[step](ctx, run, state)
            except Exception as e:  # deterministic steps should not fail; record and continue
                st, out = "FAILED", {"error": str(e)}
            state[step] = out
            statuses[step] = st
            with tx(conn):
                conn.execute("INSERT INTO run_steps VALUES (?,?,?,?,?)",
                             (run_id, step, st, to_iso(now), json.dumps(out, ensure_ascii=False, default=str)))
                conn.execute("UPDATE runs SET heartbeat_at=? WHERE run_id=?", (to_iso(now), run_id))
            if ctx.after_step:
                ctx.after_step(step)
        vals = set(statuses.values())
        final = "FAILED" if vals == {"FAILED"} else ("PARTIAL" if vals & {"FAILED", "PARTIAL"} else "SUCCESS")
        with tx(conn):
            conn.execute("UPDATE runs SET status=?, finished_at=? WHERE run_id=?", (final, to_iso(ctx.clock()), run_id))
        lock.release(conn, LOCK_NAME, ctx.owner)
        return {"run_id": run_id, "status": final, "steps": statuses}
    except StepCrash:
        raise  # simulate hard kill: lock and RUNNING state stay behind


def cancel(conn, run_id: str) -> None:
    with tx(conn):
        conn.execute("UPDATE runs SET status='CANCELLED', finished_at=? WHERE run_id=? AND status IN ('READY','RUNNING')",
                     (to_iso(utcnow()), run_id))
        conn.execute("DELETE FROM job_lock WHERE name=?", (LOCK_NAME,))


def get_run(conn, run_id: str) -> dict | None:
    r = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if not r:
        return None
    out = dict(r)
    out["summary"] = json.loads(out.pop("summary_json"))
    out["steps"] = [dict(s) | {"output": json.loads(s["output_json"])} for s in
                    conn.execute("SELECT step, status, finished_at, output_json FROM run_steps WHERE run_id=? ORDER BY rowid", (run_id,))]
    for s in out["steps"]:
        s.pop("output_json")
    out["missing"] = [dict(c) for c in conn.execute(
        "SELECT source_id, status, error_code, error_msg FROM collection_runs WHERE run_id=? AND status<>'SUCCESS'", (run_id,))]
    return out
