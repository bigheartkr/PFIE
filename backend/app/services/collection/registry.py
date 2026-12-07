"""Source registry, adapter factory and one-source collection with coverage bookkeeping."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import yaml

from ...core.clock import from_iso, kst_today, to_iso
from ...core.db import audit, tx
from ...core.security import read_secret, redact
from ...providers.financial_data.base import Adapter, FetchError
from .http import HttpClient
from .snapshot import upsert_points, upsert_products

DISABLE_AFTER_GONE = 3


def seed_sources(conn, path: Path) -> int:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    n = 0
    with tx(conn):
        for s in data["sources"]:
            cur = conn.execute(
                "INSERT OR IGNORE INTO sources(source_id, adapter, base_url, auth_env, allowed_use, refresh_hours,"
                " timeout_s, kind, params_json, status, note) VALUES (?,?,?,?,?,?,?,?,?, 'DRAFT', ?)",
                (s["source_id"], s["adapter"], s["base_url"], s.get("auth_env"), s.get("allowed_use", "personal"),
                 s.get("refresh_hours", 24), s.get("timeout_s", 20), s.get("kind", "SNAPSHOT"),
                 json.dumps(s.get("params", {}), ensure_ascii=False), s.get("note")))
            n += cur.rowcount
    return n


def allowed_hosts(conn) -> set[str]:
    return {urlparse(r["base_url"]).hostname for r in conn.execute("SELECT base_url FROM sources")} - {None}


AdapterFactory = Callable[[dict, HttpClient], Adapter]


def default_adapter_factory(src: dict, client: HttpClient) -> Adapter:
    from ...providers.financial_data.ecos import EcosAdapter
    from ...providers.financial_data.finlife import FinlifeAdapter
    from ...providers.financial_data.mock import MockAdapter

    params = json.loads(src["params_json"])
    if src["adapter"] == "mock":
        return MockAdapter()
    key = read_secret(src["auth_env"]) if src["auth_env"] else None
    if key is None:
        raise FetchError("AUTH", f"환경변수 {src['auth_env']} 미설정")
    if src["adapter"] == "finlife":
        return FinlifeAdapter(client, key, kind=params.get("kind", "DEPOSIT"),
                              groups=tuple(params.get("groups", ["020000", "030300"])), source_id=src["source_id"])
    if src["adapter"] == "ecos":
        return EcosAdapter(client, key, params["series"], until=kst_today().strftime("%Y%m"),
                           default_from=params.get("default_from", "202001"))
    raise FetchError("INVALID", f"unknown adapter {src['adapter']}")


@dataclass
class CollectOutcome:
    source_id: str
    status: str            # SUCCESS / PARTIAL / FAILED
    items: int
    error: str | None = None
    changes: int = 0
    gap_note: str | None = None


def collect_source(conn, source_id: str, *, now: datetime, run_id: str | None, client: HttpClient,
                   factory: AdapterFactory = default_adapter_factory) -> CollectOutcome:
    src = dict(conn.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone())
    cur = conn.execute("SELECT * FROM source_cursors WHERE source_id=?", (source_id,)).fetchone()
    started = to_iso(now)
    gap_note = None
    if src["kind"] == "SNAPSHOT" and cur and cur["last_success_at"]:
        last = from_iso(cur["last_success_at"])
        if now - last > timedelta(hours=src["refresh_hours"] * 2):
            gap_note = f"스냅샷형: {last.date()}~{now.date()} 사이 변경 이력은 복원 불가"
            with tx(conn):
                conn.execute("INSERT OR IGNORE INTO coverage(source_id, period_start, period_end, status, note) "
                             "VALUES (?,?,?, 'UNRECOVERABLE', ?)",
                             (source_id, last.date().isoformat(), now.date().isoformat(), gap_note))
    try:
        adapter = factory(src, client)
        t0 = time.monotonic()
        res = adapter.fetch(cur["last_period"] if cur else None)
        _ = time.monotonic() - t0
    except FetchError as e:
        res = None
        err = e
    items = changes = 0
    if res is not None:
        if res.products:
            st = upsert_products(conn, source_id, res.products, collected_at=started,
                                 parser_version=adapter.parser_version, full_snapshot=not res.errors)
            items += st.new + st.changed + st.unchanged
            changes = len(st.changes) + st.off_sale
        if res.points:
            items += upsert_points(conn, source_id, res.points, started)
        status = "FAILED" if res.failed else ("PARTIAL" if res.errors else "SUCCESS")
        err = res.errors[0] if res.errors else None
    else:
        status = "FAILED"
    msg = redact(str(err)) if err else None
    with tx(conn):
        conn.execute("INSERT INTO collection_runs(run_id, source_id, started_at, finished_at, status, items, "
                     "error_code, error_msg) VALUES (?,?,?,?,?,?,?,?)",
                     (run_id, source_id, started, to_iso(now), status, items, err.code if err else None, msg))
        if status == "SUCCESS":
            conn.execute("INSERT INTO source_cursors(source_id, last_success_at, last_period) VALUES (?,?,?) "
                         "ON CONFLICT(source_id) DO UPDATE SET last_success_at=excluded.last_success_at, "
                         "last_period=COALESCE(excluded.last_period, source_cursors.last_period)",
                         (source_id, started, res.last_period if res else None))
            conn.execute("UPDATE sources SET consecutive_failures=0 WHERE source_id=?", (source_id,))
        else:
            if res is not None and res.last_period:
                conn.execute("INSERT INTO source_cursors(source_id, last_period) VALUES (?,?) ON CONFLICT(source_id)"
                             " DO UPDATE SET last_period=excluded.last_period", (source_id, res.last_period))
            conn.execute("INSERT OR IGNORE INTO coverage(source_id, period_start, period_end, status, note) "
                         "VALUES (?,?,?, 'MISSING', ?)", (source_id, now.date().isoformat(), now.date().isoformat(), msg))
            if err and err.code == "GONE":
                conn.execute("UPDATE sources SET consecutive_failures=consecutive_failures+1 WHERE source_id=?",
                             (source_id,))
                n = conn.execute("SELECT consecutive_failures FROM sources WHERE source_id=?",
                                 (source_id,)).fetchone()[0]
                if n >= DISABLE_AFTER_GONE:
                    conn.execute("UPDATE sources SET status='DISABLED', note=? WHERE source_id=?",
                                 (f"404/410 {n}회 연속: 자동 비활성화", source_id))
                    audit(conn, "disable", "source", source_id, actor="system")
    return CollectOutcome(source_id, status, items, msg, changes, gap_note)


def test_source(conn, source_id: str, client: HttpClient, factory: AdapterFactory = default_adapter_factory) -> dict:
    """연결 시험 → 표본 파싱 → 건수/시간 출력. Stores nothing."""
    src = dict(conn.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone())
    t0 = time.monotonic()
    try:
        res = factory(src, client).fetch(None)
    except FetchError as e:
        return {"ok": False, "error": redact(str(e))}
    return {"ok": not res.errors, "products": len(res.products), "points": len(res.points),
            "pages": res.pages_fetched, "seconds": round(time.monotonic() - t0, 2),
            "errors": [redact(str(e)) for e in res.errors],
            "sample": [p.name for p in res.products[:3]] or [f"{p.series}:{p.period}={p.value}" for p in res.points[:3]]}


def set_source_status(conn, source_id: str, status: str) -> None:
    with tx(conn):
        conn.execute("UPDATE sources SET status=?, consecutive_failures=0 WHERE source_id=?", (status, source_id))
        audit(conn, f"status:{status}", "source", source_id)
