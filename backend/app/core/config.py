"""Settings loaded from config/pfie.yaml (+ PFIE_* env overrides)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


@dataclass
class ExecutionConfig:
    mode: str = "local"
    trigger: str = "manual"
    catch_up: bool = True
    max_days_per_batch: int = 30
    timezone: str = "Asia/Seoul"
    daily_budget_krw: int = 3000
    monthly_budget_krw: int = 50000
    stale_lock_seconds: int = 300
    heartbeat_seconds: int = 30


@dataclass
class Settings:
    db_path: Path = ROOT / "data" / "pfie.db"
    report_dir: Path = ROOT / "data" / "reports"
    backup_dir: Path = ROOT / "data" / "backups"
    bind_host: str = "127.0.0.1"
    port: int = 8765
    emergency_months: int = 12
    stale_after_days: int = 7
    llm_enabled: bool = False
    web_sources_path: Path = ROOT / "config" / "web_sources.yaml"   # WDCE 소스 설정
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)


def load_settings(path: Path | None = None) -> Settings:
    path = path or Path(os.environ.get("PFIE_CONFIG", ROOT / "config" / "pfie.yaml"))
    s = Settings()
    if path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        ex = raw.pop("execution", {}) or {}
        for k, v in ex.items():
            if hasattr(s.execution, k):
                setattr(s.execution, k, v)
        for k, v in raw.items():
            if hasattr(s, k):
                cur = getattr(s, k)
                setattr(s, k, Path(v) if isinstance(cur, Path) else v)
    if os.environ.get("PFIE_DB"):
        s.db_path = Path(os.environ["PFIE_DB"])
    if s.emergency_months < 1 or s.emergency_months > 24:
        raise ValueError("emergency_months must be 1..24")
    if s.bind_host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("PFIE binds to loopback only")
    return s
