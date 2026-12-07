"""FastAPI app: /api/v1 (local only, 127.0.0.1)."""
from __future__ import annotations

import threading
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..core.clock import kst_today, utcnow
from ..core.config import Settings, load_settings
from ..core.db import open_db
from ..jobs.lock import LockBusy
from ..jobs.runner import RunContext, execute, get_run, monthly_essential
from ..services.ledger.ledger import LedgerError, record_transaction, record_transfer
from ..services.ledger.liquidity import compute_liquidity
from ..services.products.compare import Candidate, CompareRequest, compare
from ..services.reporting.alerts import list_alerts
from ..services.retirement.model import Assumptions
from ..services.retirement.scenarios import load_scenario, run_and_store, save_scenario
from ..services.retirement.stress import stress_grid
from ..services.risk.protection import exposures
from ..services.tax.rules import RuleBook, RuleNotFound, verify_rule

STATIC = Path(__file__).parent / "static"


class TxnIn(BaseModel):
    account_id: str
    txn_on: date
    type: Literal["DEPOSIT", "WITHDRAW", "BUY", "SELL", "INTEREST", "DIVIDEND", "FEE", "TAX", "INCOME", "EXPENSE"]
    amount_krw: int
    fee_krw: int = Field(0, ge=0)
    tax_krw: int = Field(0, ge=0)
    category: str | None = None
    memo: str | None = Field(None, max_length=200)


class TransferIn(BaseModel):
    from_account: str
    to_account: str
    amount_krw: int = Field(gt=0)
    txn_on: date
    fee_krw: int = Field(0, ge=0)


class CompareIn(BaseModel):
    months: int = Field(gt=0, le=120)
    monthly_amount: int = Field(0, ge=0)
    lump_sum: int = Field(0, ge=0)
    fallback_rate: Decimal = Decimal("0.02")
    early_exit_month: int | None = None
    kinds: list[str] = ["DEPOSIT", "SAVINGS"]
    preferential_confirmed: list[str] = []      # product_keys whose 우대조건 the user confirmed


class ScenarioIn(BaseModel):
    name: str
    assumptions: dict[str, Any]
    scenario_id: str | None = None


class RunIn(BaseModel):
    mode: Literal["QUICK", "INCREMENTAL", "DEEP", "FULL"] = "INCREMENTAL"


def create_app(settings: Settings | None = None, conn=None) -> FastAPI:
    settings = settings or load_settings()
    conn = conn or open_db(settings.db_path)
    db_lock = threading.RLock()
    app = FastAPI(title="PFIE", version="0.1.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.state.conn, app.state.settings = conn, settings

    def db():
        with db_lock:
            yield conn

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.client.host if request.client else ""
        if request.method not in ("GET", "HEAD") and host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "변경 요청은 로컬에서만 허용"}, status_code=403)
        return await call_next(request)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/v1/health")
    def health():
        return {"ok": True, "time": utcnow().isoformat()}

    @app.post("/api/v1/runs")
    def post_run(body: RunIn, c=Depends(db)):
        try:
            return execute(RunContext(conn=c, settings=settings), body.mode)
        except LockBusy as e:
            raise HTTPException(409, str(e))

    @app.get("/api/v1/runs/{run_id}")
    def run_status(run_id: str, c=Depends(db)):
        r = get_run(c, run_id)
        if not r:
            raise HTTPException(404)
        return r

    @app.get("/api/v1/products")
    def products(kind: str | None = None, term: int | None = None, c=Depends(db)):
        q = ("SELECT p.*, o.option_key, o.rate_type, o.term_months, o.base_rate, o.max_rate FROM products p "
             "JOIN product_options o USING(product_key) WHERE p.sale_status='ON_SALE'")
        args: list = []
        if kind:
            q += " AND p.kind=?"
            args.append(kind)
        if term:
            q += " AND o.term_months=?"
            args.append(term)
        return [dict(r) for r in c.execute(q + " ORDER BY CAST(o.base_rate AS REAL) DESC LIMIT 500", args)]

    @app.post("/api/v1/products/compare")
    def products_compare(body: CompareIn, c=Depends(db)):
        cands = []
        ph = ",".join("?" * len(body.kinds))
        for r in c.execute(f"SELECT p.*, o.* FROM products p JOIN product_options o USING(product_key) "
                           f"WHERE p.sale_status='ON_SALE' AND p.kind IN ({ph}) AND o.term_months=?",
                           (*body.kinds, body.months)):
            cands.append(Candidate(
                product_key=r["product_key"], kind=r["kind"], institution=r["institution"], name=r["name"],
                term_months=r["term_months"], rate_type=r["rate_type"], base_rate=Decimal(r["base_rate"]),
                max_rate=Decimal(r["max_rate"]) if r["max_rate"] else None,
                preferential_confirmed=r["product_key"] in body.preferential_confirmed,
                monthly_limit_krw=r["max_limit_krw"] if r["kind"] == "SAVINGS" else None,
                early_rate_ratio=Decimal(r["early_rate_ratio"]) if r["early_rate_ratio"] else None,
                disclosed_on=r["disclosed_on"], source_url=r["source_url"]))
        req = CompareRequest(months=body.months, monthly_amount=body.monthly_amount, lump_sum=body.lump_sum,
                             as_of=kst_today(), fallback_rate=body.fallback_rate, early_exit_month=body.early_exit_month)
        return [r.to_dict() for r in compare(cands, req, RuleBook.load(c))]

    @app.get("/api/v1/portfolio")
    def portfolio(c=Depends(db)):
        today = kst_today()
        liq = compute_liquidity(c, as_of=today, monthly_essential_krw=monthly_essential(c),
                                emergency_months=settings.emergency_months)
        hold = [dict(r) for r in c.execute("SELECT h.*, a.institution, a.account_type FROM holdings h "
                                           "JOIN accounts a USING(account_id) ORDER BY maturity_on")]
        return {"liquidity": asdict(liq), "holdings": hold,
                "protection": [asdict(e) for e in exposures(c, RuleBook.load(c), today)]}

    @app.post("/api/v1/transactions")
    def post_txn(body: TxnIn, c=Depends(db)):
        try:
            tid = record_transaction(c, **body.model_dump(exclude={"txn_on"}), txn_on=body.txn_on.isoformat())
        except (LedgerError, Exception) as e:
            raise HTTPException(400, str(e))
        return {"txn_id": tid}

    @app.post("/api/v1/transfers")
    def post_transfer(body: TransferIn, c=Depends(db)):
        try:
            return {"transfer_id": record_transfer(c, from_account=body.from_account, to_account=body.to_account,
                                                   amount_krw=body.amount_krw, txn_on=body.txn_on.isoformat(),
                                                   fee_krw=body.fee_krw)}
        except Exception as e:
            raise HTTPException(400, str(e))

    @app.get("/api/v1/tax-rules")
    def tax_rules(on: date | None = None, c=Depends(db)):
        on = on or kst_today()
        return [{**asdict(r), "effective_from": str(r.effective_from),
                 "effective_to": str(r.effective_to) if r.effective_to else None, "active_on_date": r.covers(on)}
                for r in RuleBook.load(c).rules]

    @app.post("/api/v1/tax-rules/{rule_id}/{version}/verify")
    def tax_verify(rule_id: str, version: int, c=Depends(db)):
        try:
            verify_rule(c, rule_id, version)
        except RuleNotFound as e:
            raise HTTPException(404, str(e))
        return {"ok": True}

    @app.get("/api/v1/alerts")
    def alerts(c=Depends(db)):
        return list_alerts(c)

    @app.post("/api/v1/scenarios")
    def post_scenario(body: ScenarioIn, c=Depends(db)):
        try:
            a = Assumptions.from_dict(body.assumptions)
        except (TypeError, KeyError, ValueError) as e:
            raise HTTPException(422, f"assumptions invalid: {e}")
        sid, ver = save_scenario(c, body.name, a, body.scenario_id)
        return {"scenario_id": sid, "version": ver}

    @app.post("/api/v1/scenarios/{sid}/run")
    def run_scenario(sid: str, c=Depends(db)):
        try:
            rid, res = run_and_store(c, sid)
        except KeyError:
            raise HTTPException(404)
        return {"sim_run_id": rid, "summary": res.summary(), "years": [asdict(y) for y in res.years]}

    @app.post("/api/v1/scenarios/{sid}/stress")
    def stress(sid: str, c=Depends(db)):
        try:
            a, _ = load_scenario(c, sid)
        except KeyError:
            raise HTTPException(404)
        return [asdict(x) for x in stress_grid(a)]

    @app.get("/api/v1/reports/latest")
    def latest_report(c=Depends(db)):
        r = c.execute("SELECT * FROM reports ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
        if not r:
            raise HTTPException(404, "보고서 없음")
        return dict(r)

    @app.get("/api/v1/sources")
    def sources(c=Depends(db)):
        out = []
        for s in c.execute("SELECT s.source_id, s.adapter, s.status, s.kind, s.consecutive_failures, s.note, "
                           "c.last_success_at, c.last_period FROM sources s LEFT JOIN source_cursors c USING(source_id)"):
            last = c.execute("SELECT status, error_msg, finished_at FROM collection_runs WHERE source_id=? "
                             "ORDER BY id DESC LIMIT 1", (s["source_id"],)).fetchone()
            out.append({**dict(s), "last_run": dict(last) if last else None})
        return out

    return app
