"""Command line: python -m app <command>."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .core.clock import kst_today, utcnow
from .core.config import ROOT, load_settings
from .core.db import backup, open_db, restore


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pfie")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="DB 생성 + 세제 규칙/소스 초안 적재")
    r = sub.add_parser("run", help="수집·분석 실행")
    r.add_argument("--mode", default="INCREMENTAL", choices=["QUICK", "INCREMENTAL", "DEEP", "FULL"])
    s = sub.add_parser("source")
    s.add_argument("action", choices=["list", "test", "activate", "disable"])
    s.add_argument("source_id", nargs="?")
    t = sub.add_parser("tax")
    t.add_argument("action", choices=["list", "verify"])
    t.add_argument("rule_id", nargs="?")
    t.add_argument("version", nargs="?", type=int)
    d = sub.add_parser("demo-scenario", help="기획서 초기 프로필로 은퇴 시나리오 저장")
    d.add_argument("--balance", type=int, default=0, help="현재 금융자산(원)")
    sub.add_parser("serve", help="로컬 웹 서버(127.0.0.1)")
    b = sub.add_parser("backup")
    b.add_argument("--to", type=Path)
    rs = sub.add_parser("restore")
    rs.add_argument("file", type=Path)
    sub.add_parser("export-abof", help="ABOF 공개 데이터 JSON 내보내기")
    a = ap.parse_args(argv)

    settings = load_settings()
    if a.cmd == "restore":
        restore(a.file, settings.db_path)
        print(f"restored {a.file} -> {settings.db_path}")
        return 0
    conn = open_db(settings.db_path)

    if a.cmd == "init":
        from .services.collection.registry import seed_sources
        from .services.tax.rules import seed_rules
        n1 = seed_rules(conn, ROOT / "config" / "tax_rules.seed.yaml")
        n2 = seed_sources(conn, ROOT / "config" / "sources.seed.yaml")
        print(f"DB: {settings.db_path}\n세제 규칙 {n1}건, 소스 {n2}건 적재 (모두 DRAFT)")
    elif a.cmd == "run":
        from .jobs.runner import RunContext, execute
        print(json.dumps(execute(RunContext(conn=conn, settings=settings), a.mode), ensure_ascii=False, indent=2))
    elif a.cmd == "source":
        from .services.collection.http import HttpClient
        from .services.collection.registry import allowed_hosts, set_source_status, test_source
        if a.action == "list":
            for r in conn.execute("SELECT source_id, adapter, status, note FROM sources"):
                print(dict(r))
        elif a.action == "test":
            print(json.dumps(test_source(conn, a.source_id, HttpClient(allowed_hosts(conn))), ensure_ascii=False, indent=2))
        else:
            set_source_status(conn, a.source_id, "ACTIVE" if a.action == "activate" else "DISABLED")
            print("ok")
    elif a.cmd == "tax":
        from .services.tax.rules import RuleBook, verify_rule
        if a.action == "list":
            for r in RuleBook.load(conn).rules:
                print(f"{r.rule_id} v{r.version} {r.status} {r.effective_from}~{r.effective_to or ''} {r.source_url}")
        else:
            verify_rule(conn, a.rule_id, a.version)
            print("VERIFIED")
    elif a.cmd == "demo-scenario":
        from .services.retirement.scenarios import design_profile, housing_switch, save_scenario
        base = design_profile(a.balance)
        print(save_scenario(conn, "기본(60세 은퇴·주택 유지)", base))
        print(save_scenario(conn, "주택 전환(9억 매각·3.3억 매입)", housing_switch(base, "2030-06", 900_000_000,
                                                                          330_000_000, 70_000_000)))
    elif a.cmd == "serve":
        import uvicorn
        from .api.main import create_app
        uvicorn.run(create_app(settings, conn), host=settings.bind_host, port=settings.port)
    elif a.cmd == "backup":
        dest = a.to or settings.backup_dir / f"pfie-{utcnow():%Y%m%d-%H%M%S}.db"
        print(backup(conn, dest))
    elif a.cmd == "export-abof":
        from .services.abof_bridge.export import export_json
        print(export_json(conn, utcnow()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
