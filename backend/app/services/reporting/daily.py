"""Daily brief (Markdown). Every claim carries 기준일/출처/가정/확인 필요."""
from __future__ import annotations

import os
import tempfile
import uuid
from datetime import date, datetime
from pathlib import Path

from ...core.clock import KST, to_iso
from ...core.db import tx
from ...core.money import fmt_krw


def _kst_day(iso: str) -> str:
    return f"{datetime.fromisoformat(iso).astimezone(KST):%Y-%m-%d}"


def build_daily(*, now: datetime, liquidity: dict | None, alerts: list[dict], source_status: list[dict],
                changes: list[dict], needs_check: list[str], retirement: list[dict], stale_products: int, web_items: list[dict] | None = None) -> str:
    k = now.astimezone(KST)
    L = [f"# PFIE 일일 보고서 ({k:%Y-%m-%d %H:%M} KST)", "", "## 오늘 검토할 사항"]
    items = []
    if changes:
        items.append(f"상품 조건 변경 {len(changes)}건: 가입조건과 실제 세후수익 비교 필요.")
    for a in alerts:
        if a["kind"] == "MATURITY":
            items.append(a["message"])
    if liquidity and liquidity["emergency_shortfall_krw"] > 0:
        items.append(f"비상금 목표 미달 {fmt_krw(liquidity['emergency_shortfall_krw'])}: 단기자금 확보를 먼저 검토.")
    for r in retirement:
        if r.get("first_shortfall_ym"):
            items.append(f"은퇴 시나리오 '{r['name']}': {r['first_shortfall_ym']} 최초 자금 부족 예상.")
    for n in needs_check:
        items.append(f"확인 필요: {n}")
    ok = sum(1 for s in source_status if s["status"] == "SUCCESS")
    bad = [s for s in source_status if s["status"] not in ("SUCCESS", "DISABLED")]
    items.append(f"데이터 상태: 정상 {ok}개 소스, 실패/부분 {len(bad)}개"
                 + ("; 해당 정보는 최신으로 표시하지 않음." if bad else "."))
    if stale_products:
        items.append(f"공시일이 오래된 상품 {stale_products}건은 추천 대상에서 제외.")
    L += [f"- {i}" for i in items] or ["- 없음"]

    if liquidity:
        L += ["", "## 자산 현황 (확인된 사실)",
              f"- 기준일: {liquidity['as_of']} · 출처: 개인 원장(수동 입력/CSV)",
              f"- 즉시 사용 가능: {fmt_krw(liquidity['immediate_krw'])}",
              f"- 비상금 충족률: {liquidity['emergency_ratio'] * 100:.0f}% (목표 {fmt_krw(liquidity['emergency_target_krw'])})",
              f"- 신규 투자 가능: {fmt_krw(liquidity['investable_krw'])}",
              f"- 제외: 만기 전 예·적금 {fmt_krw(liquidity['locked_maturity_krw'])}, 연금계좌 "
              f"{fmt_krw(liquidity['pension_locked_krw'])}, 미실현이익 {fmt_krw(liquidity['unrealized_gain_excluded'])}"]
    if changes:
        L += ["", "## 상품 변경 (출처·수집일)"]
        for c in changes[:20]:
            L.append(f"- {c.get('institution')} {c.get('name')}: {c['field']} {c['old_value']} → {c['new_value']}"
                     f" (수집 {c['detected_at']}, 출처 {c.get('source_url') or '-'})")
    if retirement:
        L += ["", "## 은퇴 시나리오 (가정 기반 계산)"]
        for r in retirement:
            L.append(f"- {r['name']}: 최초 부족월 {r.get('first_shortfall_ym') or '없음'}, 미충당 합계 "
                     f"{fmt_krw(r['total_unfunded'])}, 최종 잔액 {fmt_krw(r['end_balance'])} (입력 해시 {r['input_hash'][:8]})")
    if web_items:
        L += ["", "## 금융·제도 소식 (WDCE 웹 수집, 제목·링크)"]
        by_source: dict[str, list[dict]] = {}
        for w in web_items[:20]:
            by_source.setdefault(w["source_name"], []).append(w)
        for name, ws in by_source.items():
            L += ["", f"### {name}"]
            for w in ws:
                tag = "" if w["ai_allowed"] else " [읽을거리]"
                when = (f"발행 {_kst_day(w['published_at'])}" if w["published_at"]
                        else f"발행일 미확인, 지난 기사일 수 있음 (수집 {_kst_day(w['collected_at'])})")
                L.append(f"- [{w['title']}]({w['url']}) — {when}{tag}")
    L += ["", "## 데이터 소스"]
    for s in source_status:
        if s["status"] == "DISABLED":
            continue
        L.append(f"- {s['source_id']}: {s['status']}" + (f" — {s['error']}" if s.get("error") else "")
                 + (f" — {s['gap_note']}" if s.get("gap_note") else ""))
    L += ["", "> 이 보고서는 결정론적 계산 결과이며 AI 의견을 포함하지 않는다. 투자 권유가 아니며 실제 가입 조건은 공식 설명서로 확인한다."]
    return "\n".join(L) + "\n"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def save_report(conn, *, run_id: str | None, kind: str, content: str, report_dir: Path, now: datetime) -> str:
    rid = f"rep_{uuid.uuid4().hex[:10]}"
    k = now.astimezone(KST)
    path = report_dir / f"{kind.lower()}-{k:%Y%m%d}.md"
    atomic_write(path, content)
    with tx(conn):
        conn.execute("INSERT INTO reports VALUES (?,?,?,?,?,?)", (rid, run_id, kind, to_iso(now), str(path), content))
    return rid
