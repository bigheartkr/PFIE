"""웹 검색·수집(WDCE 엔진) 연동: 정책, 실행 간 중복, 보관기간, AI 입력 경계, 실행 단계·보고서."""
from datetime import datetime, timedelta, timezone

from wdce import CollectError, Engine, Item
from wdce.config import parse_config
from wdce.core.base import Collector
from wdce.core.models import CollectResult
from wdce.dedup import DuplicateFilter

from app.jobs.runner import RunContext, execute, get_run
from app.services.collection.web import PfieSeenStore, collect_web, public_docs_for_ai, purge_expired, recent_items

NOW = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)

CFG = {
    "policies": {
        "공공누리1": {"ai_processing_allowed": True, "store_excerpt": True, "max_excerpt_chars": 10,
                   "retention_days": 365},
        "읽을거리": {"ai_processing_allowed": False, "store_excerpt": False, "retention_days": 30},
    },
    "sources": [
        {"name": "보도자료", "type": "fake", "url": "https://gov.example.kr/rss", "policy": "공공누리1"},
        {"name": "뉴스", "type": "fake", "url": "https://news.example.kr/rss", "policy": "읽을거리"},
        {"name": "약관미확인", "type": "fake", "url": "https://x.example.kr/rss"},
        {"name": "꺼짐", "type": "fake", "url": "https://y.example.kr/rss", "policy": "읽을거리", "enabled": False},
        {"name": "네이버검색", "type": "fake", "url": "https://openapi.naver.com/v1/search/news.json", "policy": "읽을거리"},
        {"name": "고장", "type": "broken", "url": "https://z.example.kr/rss", "policy": "읽을거리"},
    ],
}


class Fake(Collector):
    type = "fake"

    def collect(self, source, window=None):
        return CollectResult(items=[
            Item(url=f"{source.url}/1?utm_source=a", title=f"{source.name} 예금 금리 인하", text="본문 " * 20,
                 published_at=NOW),
            Item(url=f"{source.url}/2", title=f"{source.name} ISA 개편", text="다른 본문")])


class Broken(Collector):
    type = "broken"

    def collect(self, source, window=None):
        raise CollectError("HTTP 503: 일시적인 서버 오류", permanent=False, http_status=503)


def engine_for(conn, cfg):
    return Engine(cfg.policy_manager(), dedup=DuplicateFilter(PfieSeenStore(conn)),
                  collectors={"fake": Fake(), "broken": Broken()})


def test_collect_policy_dedup_and_ai_boundary(conn):
    cfg = parse_config(CFG)
    outs = {o.source_id: o for o in collect_web(conn, cfg, now=NOW, run_id="r1", engine=engine_for(conn, cfg))}
    assert outs["wdce:보도자료"].status == "SUCCESS" and outs["wdce:보도자료"].items == 2
    assert outs["wdce:약관미확인"].status == "POLICY_BLOCKED"
    assert outs["wdce:네이버검색"].status == "POLICY_BLOCKED"
    assert outs["wdce:꺼짐"].status == "DISABLED"
    assert outs["wdce:고장"].status == "FAILED" and outs["wdce:고장"].permanent is False
    gov = conn.execute("SELECT * FROM web_items WHERE source_name='보도자료' ORDER BY id").fetchall()
    news = conn.execute("SELECT * FROM web_items WHERE source_name='뉴스'").fetchall()
    assert all(r["ai_allowed"] == 1 for r in gov) and len(gov[0]["excerpt"]) == 10  # max_excerpt_chars
    assert "utm_source" not in gov[0]["url_normalized"]
    assert all(r["ai_allowed"] == 0 and r["excerpt"] is None for r in news)
    # second run: everything already seen in the PFIE DB
    again = collect_web(conn, cfg, now=NOW, run_id="r2", engine=engine_for(conn, cfg))
    assert sum(o.items for o in again) == 0 and sum(o.duplicates for o in again) == 4
    docs = public_docs_for_ai(conn, "2000-01-01T00:00:00Z")
    assert docs and all(d.source_id == "보도자료" for d in docs)
    assert len(recent_items(conn, "2000-01-01T00:00:00Z")) == 4


def test_retention_purge(conn, monkeypatch):
    monkeypatch.setattr("wdce.engine.utcnow", lambda: NOW)  # expires_at이 실제 날짜에 따라 달라지지 않게
    cfg = parse_config(CFG)
    collect_web(conn, cfg, now=NOW, run_id="r1", engine=engine_for(conn, cfg))
    assert purge_expired(conn, NOW + timedelta(days=31)) == 2   # 읽을거리 30일
    assert conn.execute("SELECT COUNT(*) FROM web_items").fetchone()[0] == 2


def test_runner_step_and_report(conn, settings, tmp_path):
    import yaml
    p = tmp_path / "web.yaml"
    p.write_text(yaml.safe_dump(CFG, allow_unicode=True), encoding="utf-8")
    settings.web_sources_path = p
    ctx = RunContext(conn=conn, settings=settings, clock=lambda: NOW, web_engine_factory=engine_for)
    out = execute(ctx, "INCREMENTAL")
    assert out["steps"]["collect_web"] == "PARTIAL" and out["status"] == "PARTIAL"
    md = conn.execute("SELECT content_md FROM reports").fetchone()[0]
    assert "WDCE 웹 수집" in md and "[읽을거리]" in md and "wdce:고장: FAILED" in md
    assert get_run(conn, out["run_id"])["steps"][1]["step"] == "collect_web"


def _add(conn, source, n, published):
    conn.execute("INSERT INTO web_items(source_name, url, url_normalized, content_hash, title, published_at, ai_allowed,"
                 " policy, collected_at) VALUES (?,?,?,?,?,?,0,'읽을거리','2026-12-07T16:00:00Z')",
                 (source, f"https://{source}/{n}", f"https://{source}/{n}", f"{source}{n}", f"{source} {n}", published))


def test_recent_items_balances_sources_and_puts_undated_last(conn):
    for i in range(40):
        _add(conn, "뉴스", i, f"2026-12-07T10:{i:02d}:00Z")
    for i in range(30):
        _add(conn, "AI검색", i, None)
    _add(conn, "보도자료", 0, None)
    _add(conn, "보도자료", 1, "2026-09-01T00:00:00Z")
    got = recent_items(conn, "2026-12-07T00:00:00Z")
    count = {s: sum(g["source_name"] == s for g in got) for s in ("뉴스", "AI검색", "보도자료")}
    assert count == {"뉴스": 9, "AI검색": 9, "보도자료": 2}
    assert [g["title"] for g in got if g["source_name"] == "보도자료"] == ["보도자료 1", "보도자료 0"]
    assert next(g for g in got if g["source_name"] == "뉴스")["title"] == "뉴스 39"


def test_report_marks_unknown_publish_date_and_uses_kst():
    from app.services.reporting.daily import build_daily
    base = {"url": "https://a.example.kr", "ai_allowed": 0, "collected_at": "2026-12-07T16:00:00Z"}
    md = build_daily(now=NOW, liquidity=None, alerts=[], source_status=[], changes=[], needs_check=[], retirement=[],
                     stale_products=0, web_items=[
                         {**base, "source_name": "은행", "title": "국제수지", "published_at": "2026-12-07T23:00:00Z"},
                         {**base, "source_name": "AI검색", "title": "옛 기사", "published_at": None}])
    assert "### 은행\n- [국제수지](https://a.example.kr) — 발행 2026-12-08 [읽을거리]" in md
    assert "### AI검색\n- [옛 기사](https://a.example.kr) — 발행일 미확인, 지난 기사일 수 있음 (수집 2026-12-08)" in md


def test_quick_mode_skips_web(conn, settings):
    out = execute(RunContext(conn=conn, settings=settings, clock=lambda: NOW), "QUICK")
    assert out["steps"]["collect_web"] == "SKIPPED"


def test_shipped_web_config_is_valid():
    from app.core.config import ROOT
    from app.services.collection.web import load_web_config
    cfg = load_web_config(ROOT / "config" / "web_sources.yaml")
    pm = cfg.policy_manager()
    for s in cfg.sources:
        pm.check_source(s)          # no unconfirmed or forbidden source shipped
        assert s.type in ("rss", "public_api", "ai_search")
