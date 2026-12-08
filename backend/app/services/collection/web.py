"""웹 검색·수집은 WDCE 엔진으로 한다 (https://github.com/bigheartkr/WDCE).

WDCE는 수집만 한다. PFIE는 이 모듈에서
- 소스 설정(config/web_sources.yaml, WDCE 형식)을 읽고
- 실행 사이 중복을 PFIE DB로 거르고(SeenStore)
- Record를 web_items에 저장하고 보관기간이 지난 항목을 지운다.
AI 요약에는 ai_allowed=1 항목만 PublicDocument로 넘긴다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ...core.clock import to_iso
from ...core.db import tx
from ...core.security import redact
from ...providers.llm.base import PublicDocument

try:  # WDCE is a required dependency, but keep import errors readable
    from wdce import CollectError, Engine, PolicyError
    from wdce.config import EngineConfig, load_config
    from wdce.dedup import DuplicateFilter
except ImportError as e:  # pragma: no cover
    raise ImportError("WDCE 엔진이 설치되어 있지 않습니다: pip install -e \".[dev]\" (pyproject의 wdce 의존성)") from e


class PfieSeenStore:
    """WDCE SeenStore backed by web_items (+ in-run memory)."""

    def __init__(self, conn):
        self.conn = conn
        self._urls: set[str] = set()
        self._hashes: set[str] = set()

    def has_any(self, url_norm: str, chash: str) -> bool:
        if url_norm in self._urls or chash in self._hashes:
            return True
        return self.conn.execute("SELECT 1 FROM web_items WHERE url_normalized=? OR content_hash=? LIMIT 1",
                                 (url_norm, chash)).fetchone() is not None

    def add(self, url_norm: str, chash: str) -> None:
        self._urls.add(url_norm)
        self._hashes.add(chash)


@dataclass
class WebOutcome:
    source_id: str
    status: str
    items: int = 0
    duplicates: int = 0
    error: str | None = None
    permanent: bool | None = None


def load_web_config(path: Path) -> EngineConfig | None:
    return load_config(path) if path.exists() else None


def build_engine(conn, cfg: EngineConfig, **kw) -> Engine:
    return Engine(cfg.policy_manager(), dedup=DuplicateFilter(PfieSeenStore(conn)), **kw)


def purge_expired(conn, now: datetime) -> int:
    with tx(conn):
        return conn.execute("DELETE FROM web_items WHERE expires_at IS NOT NULL AND expires_at<?",
                            (to_iso(now),)).rowcount


def collect_web(conn, cfg: EngineConfig, *, now: datetime, run_id: str | None, engine: Engine | None = None,
                skip: set[str] | None = None) -> list[WebOutcome]:
    engine = engine or build_engine(conn, cfg)
    outs: list[WebOutcome] = []
    for src in cfg.sources:
        sid = f"wdce:{src.name}"
        if skip and src.name in skip:
            outs.append(WebOutcome(sid, "SUCCESS", error="재개: 이미 수집함"))
            continue
        if not src.enabled:
            outs.append(WebOutcome(sid, "DISABLED"))
            _log(conn, run_id, src.name, now, "DISABLED")
            continue
        try:
            res = engine.run(src)
        except PolicyError as e:
            o = WebOutcome(sid, "POLICY_BLOCKED", error=str(e), permanent=True)
        except CollectError as e:
            o = WebOutcome(sid, "FAILED", error=redact(str(e)), permanent=e.permanent)
        except Exception as e:  # collector bug or missing tool (e.g. claude CLI)
            o = WebOutcome(sid, "FAILED", error=redact(f"{type(e).__name__}: {e}"), permanent=None)
        else:
            with tx(conn):
                n = 0
                for r in res.records:
                    it = r.item
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO web_items(source_name, url, url_normalized, content_hash, title, excerpt,"
                        " published_at, category, ai_allowed, policy, collected_at, expires_at, run_id)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (r.source, it.url, r.url_normalized, r.content_hash, it.title, it.text,
                         to_iso(it.published_at) if it.published_at else None, it.category, int(r.ai_allowed),
                         r.policy, to_iso(now), to_iso(r.expires_at) if r.expires_at else None, run_id))
                    n += cur.rowcount
            o = WebOutcome(sid, "SUCCESS", items=n, duplicates=res.duplicates)
        _log(conn, run_id, src.name, now, o.status, o.items, o.duplicates, o.permanent, o.error)
        outs.append(o)
    return outs


def _log(conn, run_id, name, now, status, items=0, dups=0, permanent=None, err=None):
    with tx(conn):
        conn.execute("INSERT INTO web_collect_runs(run_id, source_name, started_at, status, items, duplicates,"
                     " permanent, error_msg) VALUES (?,?,?,?,?,?,?,?)",
                     (run_id, name, to_iso(now), status, items, dups,
                      None if permanent is None else int(permanent), err))


def recent_items(conn, since_iso: str, limit: int = 20) -> list[dict]:
    """소스마다 번갈아 뽑아 한 소스로 쏠리지 않게 한다. 소스 안에서는 최신순, 발행일 미확인은 뒤로."""
    return [dict(r) for r in conn.execute(
        "SELECT source_name, title, url, published_at, collected_at, ai_allowed, policy FROM ("
        " SELECT *, ROW_NUMBER() OVER (PARTITION BY source_name"
        "  ORDER BY published_at IS NULL, published_at DESC, id) AS rn FROM web_items WHERE collected_at>=?)"
        " ORDER BY rn, published_at IS NULL, published_at DESC, id LIMIT ?", (since_iso, limit))]


def public_docs_for_ai(conn, since_iso: str, limit: int = 20) -> list[PublicDocument]:
    """AI 요약 입력: 정책상 AI 허용(ai_allowed=1) 항목만."""
    return [PublicDocument(r["source_name"], r["url"], r["published_at"], f"{r['title']}\n{r['excerpt'] or ''}")
            for r in conn.execute("SELECT * FROM web_items WHERE ai_allowed=1 AND collected_at>=? "
                                  "ORDER BY collected_at DESC LIMIT ?", (since_iso, limit))]
