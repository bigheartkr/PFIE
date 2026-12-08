# PFIE 개발 문서 (Development Specification) v0.1

> 근거 문서: *PFIE 평생 자산관리 시스템 종합 개발 기획서 v0.1* (2026.12.03)
> 작성일: 2026-12-07 · 대상: 1인 개발자 + AI 보조 · 범위: 개인용 로컬 프로그램

이 문서는 기획서를 **구현 가능한 수준의 명세**로 옮긴 것이다. 기획서의 각 장(02~15)이 어떤 모듈·테이블·함수·테스트로 구현되는지를 추적할 수 있게 정리했다. 코드는 이 문서를 기준으로 작성되었으며, 차이가 생기면 이 문서를 먼저 고친다.

---

## 1. 설계 원칙

| # | 원칙 | 구현상의 의미 |
|---|------|--------------|
| 1 | 생활 안정 우선 | 추천 점수보다 **차단 조건**(생활비 부족, 자격 미충족, 위험정보 누락)을 먼저 평가한다. |
| 2 | 재현 가능한 계산 | 금액·세금·위험 계산은 순수 함수(입력 → 출력)로 작성하고 AI를 쓰지 않는다. 시뮬레이션 실행마다 입력 가정을 JSON으로 저장한다. |
| 3 | 숫자를 코드에 고정하지 않음 | 세율·한도·보호한도는 `tax_rules` 테이블(시행일·출처·확인일·상태)에서 읽는다. |
| 4 | 미확인은 미확인으로 표시 | 미확인 세율이면 세후 금액을 확정하지 않고 세전 금액 + 범위 + 사유를 반환한다. 우대조건 미확인이면 기본금리로 계산한다. |
| 5 | 공개/개인 데이터 경계 | 수집(공개)과 원장(개인)은 서로 다른 테이블·서비스이며, 외부 AI·ABOF로는 공개 데이터만 나간다. |
| 6 | 로컬 우선 | 127.0.0.1 바인딩, SQLite 단일 파일, 사용자가 실행할 때만 동작(옵션: Windows 로그온 트리거). |
| 7 | 부분 성공은 부분 성공 | 실행 상태 `PARTIAL`을 정상 결과로 취급하되 누락 소스·기간을 반드시 기록하고 보고서에 노출한다. |

## 2. 범위

**포함(P0~P5 코어)**: DB/설정/마이그레이션, 소스 레지스트리·어댑터(금감원 금융상품한눈에, 한국은행 ECOS, Mock), 스냅샷·변경 감지, 예·적금 이자/세후/중도해지/IRR 비교, 세제 규칙 엔진, 자산 원장(계좌·보유·거래·이체연결·CSV·대사), 가용자금/비상금, 위험·집중도·추천 점수, 월 단위 은퇴 시뮬레이터(주택 전환·국민/주택연금·조기퇴직·유족·스트레스), 실행 작업(모드·잠금·heartbeat·재개·예산), 알림(중복 방지), 일일 보고서, REST API, 간단 대시보드, ABOF 브리지(내보내기).

**제외(기획서 02장 범위 제외 그대로)**: 실계좌 자동이체, 상품 자동가입, 매매 주문, 레버리지 권유, 수익 보장, 타인 대상 자문, 상용 서비스.

**추후**: React/TypeScript 정식 프론트엔드(현재는 FastAPI가 제공하는 단일 페이지 대시보드), 국토부 실거래가·금투협·KRX 어댑터, LLM 요약 공급자 구현, Windows 작업 스케줄러 등록 스크립트, 이메일/메신저 알림.

## 3. 아키텍처

모듈러 모놀리스. 계층 간 의존은 위 → 아래 방향만 허용한다.

```
┌──────────── 출력 ────────────┐  api/ (FastAPI /api/v1), reporting/, 대시보드(static)
├──────────── 생애 설계 ────────┤  services/retirement  (simulator, scenarios, stress)
├──────────── 개인 분석 ────────┤  services/ledger, services/risk
├──────────── 금융 분석 ────────┤  services/products (interest, compare), services/tax
├──────────── 수집 ────────────┤  services/collection (registry, http, validate, diff)
│                               │  providers/financial_data (finlife, ecos, mock)
├──────────── 기반 ────────────┤  core/ (config, db, money, security, clock, logging)
└───────────────────────────────┘  jobs/ (runner, lock, budget)
```

실행 흐름(기획서 03장): `수집 → 변경 감지 → 상품·경제 분석 → 개인 조건 비교 → 은퇴 시나리오 재계산 → 근거 포함 보고서 → 사용자 결정`. 이것이 `jobs/runner.py`의 단계(step) 목록이다.

### 3.1 디렉터리

기획서의 `models/`, `repositories/` 계층은 초기 규모에서는 각 서비스 모듈의 dataclass와 SQL 함수로 흡수했다(테이블 수가 늘면 분리).

```
pfie/
  README.md  AGENTS.md  .env.example  pyproject.toml
  config/pfie.yaml                 # 실행 설정(모드, 예산, 시간대, 비상금 개월 수)
  config/tax_rules.seed.yaml       # 세제·보호한도 규칙 초안(DRAFT)
  config/sources.seed.yaml         # 공식 API 소스 레지스트리 초기값(비활성)
  config/web_sources.yaml          # WDCE 웹 검색·수집 소스
  docs/DEVELOPMENT.md              # 본 문서
  backend/
    migrations/0001_init.sql ...
    app/
      core/        config.py db.py money.py security.py clock.py
      services/collection/   registry.py http.py snapshot.py web.py(WDCE)
      services/products/     interest.py compare.py manual.py
      services/tax/          rules.py engine.py
      services/ledger/       ledger.py csv_import.py liquidity.py
      services/risk/         protection.py scoring.py
      services/retirement/   model.py simulator.py scenarios.py stress.py
      services/reporting/    alerts.py daily.py
      services/abof_bridge/  export.py
      providers/financial_data/ base.py finlife.py ecos.py mock.py
      providers/llm/         base.py (비활성 가드)
      jobs/        runner.py lock.py budget.py
      api/         main.py static/index.html
      cli.py  __main__.py
    tests/  fixtures/ + test_*.py (인수 테스트 T01~T07 매핑)
```

## 4. 데이터 모델

### 4.1 공통 규칙
* **금액**: KRW는 정수 원(`INTEGER`). 외화·비율·금리는 `Decimal`, DB에는 문자열(`TEXT`)로 저장해 부동소수점 오차를 피한다.
* **금리 단위**: 연 %를 `Decimal('4.0')`이 아닌 **비율** `Decimal('0.04')`로 내부 표현. 공시 원본은 `%` 그대로 스냅샷에 보존.
* **시간**: 저장은 UTC ISO-8601(`...Z`), 화면·보고서는 Asia/Seoul. 날짜형 값(공시일, 만기일)은 `YYYY-MM-DD`.
* **SQLite**: `PRAGMA foreign_keys=ON`, `journal_mode=WAL`, `busy_timeout=5000`. 마이그레이션은 `schema_migrations(version)` 테이블로 순차 적용.

### 4.2 테이블 (기획서 13장 테이블 그룹)

| 그룹 | 테이블 | 핵심 컬럼 |
|------|--------|----------|
| 수집 | `sources` | source_id PK, adapter, base_url, auth_env(키 **환경변수 이름**만), allowed_use, refresh_hours, timeout_s, status(`DRAFT/ACTIVE/DISABLED`), consecutive_failures |
| | `collection_runs` | id, run_id FK, source_id FK, started_at, finished_at, status, items, error_code, error_msg(키 마스킹) |
| | `coverage` | source_id, period_start, period_end, status(`OK/MISSING/UNRECOVERABLE`), note |
| 상품 | `products` | product_key PK(`source:fin_co_no:fin_prdt_cd`), kind(`DEPOSIT/SAVINGS/PARKING/CMA/BOND/TRUST/FUND/ETF/INSURANCE`), institution, name, join_way, special_conditions, join_deny, max_limit, source_url, first_seen_at, last_seen_at, sale_status |
| | `product_options` | product_key FK, option_key, rate_type(`S`단리/`M`복리), term_months, base_rate, max_rate, reserve_type(적금: 정액/자유) |
| | `product_snapshots` | id, product_key, disclosed_on, collected_at, raw_hash, parser_version, source_url, payload_json — `UNIQUE(product_key, raw_hash)` |
| | `product_changes` | id, product_key, detected_at, field, old_value, new_value |
| 원장 | `members` | member_id PK, label(본인/배우자), birth_year, birth_month, retire_on, pension_start_on |
| | `accounts` | account_id PK, institution, owner_member_id FK, account_type(`BANK/SECURITIES/ISA/PENSION_SAVINGS/IRP/CMA/CASH`), currency, restriction(`NONE/PENSION_LOCKED/MATURITY_LOCKED`) |
| | `holdings` | holding_id PK, account_id FK, instrument_id, kind, principal_krw, quantity, valuation_krw, valued_on, maturity_on, principal_protected, deposit_protected, product_key(선택) |
| | `transactions` | txn_id PK, account_id FK, txn_on, type(`DEPOSIT/WITHDRAW/TRANSFER_IN/TRANSFER_OUT/BUY/SELL/INTEREST/DIVIDEND/FEE/TAX/INCOME/EXPENSE`), amount_krw(부호 있음), fee_krw, tax_krw, currency, transfer_id, import_hash UNIQUE, memo |
| | `balance_snapshots` | account_id, as_of, balance_krw |
| | `cashflow_rules` | rule_id, member_id, direction(`IN/OUT`), category(`SALARY/BUSINESS/PENSION/ESSENTIAL/EXERCISE/MEDICAL/BUSINESS_EXP/HOUSING`), amount_krw, frequency(`MONTHLY/YEARLY/ONCE`), start_on, end_on, base_year, inflation_linked |
| | `goals` | goal_id, kind(`EMERGENCY/RETIREMENT_LIVING/HOUSING_SWITCH/LONG_TERM/BUSINESS_EXPERIMENT`), target_krw, due_on, cap_krw |
| | `real_estate` | asset_id, complex_name, region_code, area_m2, floor, est_value_krw, valued_on, mortgage_krw, holding_tax_krw_yearly, upkeep_krw_yearly (주소·동호수 저장 금지) |
| 세제 | `tax_rules` | rule_id, jurisdiction, rule_type, version, effective_from, effective_to, source_url, verified_at, conditions_json, parameters_json, status(`DRAFT/VERIFIED/RETIRED`) — `UNIQUE(rule_id, version)` |
| 시나리오 | `scenarios` | scenario_id, name, version, assumptions_json, created_at |
| | `scenario_runs` | run_id, scenario_id, scenario_version, input_hash, engine_version, created_at, summary_json |
| | `monthly_results` | run_id FK, ym, income, expense, tax, investment_return, withdrawal, balance, unfunded, home_net, real_balance |
| 운영 | `runs` | run_id, mode, status(`READY/RUNNING/SUCCESS/PARTIAL/FAILED/CANCELLED`), started_at, finished_at, heartbeat_at, error |
| | `run_steps` | run_id, step, status, finished_at, output_json — `PRIMARY KEY(run_id, step)` |
| | `source_cursors` | source_id PK, last_success_at, last_period |
| | `job_lock` | name PK, owner, acquired_at, heartbeat_at |
| | `reports` | report_id, kind(`DAILY/WEEKLY/MONTHLY`), created_at, path, content_md |
| | `alerts` | alert_id, alert_key UNIQUE, kind, due_on, message, created_at, delivered_at |
| | `llm_usage` | id, at, provider, purpose, cost_krw |
| | `audit_log` | id, at, actor, action, entity, entity_id, detail_json |

## 5. 계산 로직

### 5.1 예금(거치식) 이자
* 단리: `이자 = 원금 × r × n/12`
* 월복리: `이자 = 원금 × ((1 + r/12)^n − 1)`
* 원 미만 절사.

### 5.2 적금(정액적립식) 이자 — 기획서 06장 예시
매월 초 납입, k번째 납입분은 `n−k+1`개월 이자.
* 단리: `이자 = P × r/12 × Σ_{k=1..n}(n−k+1) = P × r/12 × n(n+1)/2`
* 월복리: `이자 = Σ P × ((1 + r/12)^(n−k+1) − 1)`

**검증값**: 월 50만 원, 연 4% 단리, 12개월 → 원금 6,000,000 / 세전 이자 130,000 / 세금 20,020(소득세 14% 18,200 + 지방소득세 1,820) / **세후 이자 109,980**. (`tests/test_t02_interest_tax.py`)

### 5.3 원천징수
세율은 규칙 `WITHHOLDING_INTEREST` 에서 읽는다. 소득세 = `floor(이자 × income_rate / 10) × 10`, 지방소득세 = `floor(소득세 × local_ratio / 10) × 10` (10원 미만 절사). 규칙이 `VERIFIED`가 아니면 `TaxResult(confirmed=False, after_tax=None, after_tax_range=(최저, 최고), reason=...)`.

### 5.4 중도해지
`중도해지이자 = 경과기간 기준 단리 × 중도해지 적용률`. 중도해지율은 상품별 약관값을 수동 입력(`early_rate` 또는 기본이율 대비 비율 구간표). 미입력 시 "약관 확인 필요"로 표시하고 계산하지 않는다.

### 5.5 동일 조건 비교와 IRR
* 비교 입력: 월 납입 가능액 `M`, 비교 기간 `T`, 일시금 `L`.
* 적금 월 한도 초과분은 **대체 상품(기본: 파킹통장 금리)** 으로 운용한 것으로 합산 → 같은 돈·같은 기간 비교.
* 세후 현금흐름(납입 −, 만기 수령 +)의 월 IRR을 이분법으로 구해 `(1+irr_m)^12 − 1` 로 연환산.
* 우대조건 확인 전에는 `base_rate`로 계산하고 `max_rate` 결과는 `reference_only=True`.
* 예금과 시장가격형(ETF 등)은 같은 순위표에 올리지 않는다(종류별 그룹).

### 5.6 원장 정확성 (기획서 07장)
* 계좌 간 이체는 `TRANSFER_OUT`/`TRANSFER_IN` 두 거래를 같은 `transfer_id` 로 저장. 소득·지출 집계에서 제외.
* CSV 가져오기: 행마다 `import_hash = sha256(account|date|amount|memo|seq)` → 중복 가져오기 무시. `=,+,-,@,\t,\r`로 시작하는 텍스트 셀은 내보낼 때 `'` 접두(수식 삽입 방어). 금액 셀은 숫자 검증.
* 대사: `잔액스냅샷(as_of) − (직전 스냅샷 + Σ거래)` ≠ 0 이면 `ReconcileIssue` 생성.
* 매입·매도·배당·이자·평가손익 분리: 실현손익(SELL−원가), 미실현(valuation−principal)을 따로 집계.

### 5.7 가용자금·비상금
```
즉시가용 = Σ 잔액(restriction=NONE 계좌의 현금성/만기도래 보유)  # 연금계좌·주택·미실현이익 제외
비상금목표 = 월 필수생활비 × emergency_months(기본 12, 최대 24)
비상금부족 = max(0, 비상금목표 − 즉시가용)
신규투자가능 = max(0, 즉시가용 − 확정지출(향후 N개월) − 비상금목표)
비상금충족률 = min(1, 즉시가용 / 비상금목표)
```

### 5.8 예금자보호 집중도
`기관 × 소유자` 단위로 `원금 + 예상이자` 합산 → 규칙 `DEPOSIT_PROTECTION.limit_krw` 초과 시 경고. 보호 대상 여부 미확인 보유자산은 "확인 필요".

### 5.9 추천 점수 (기획서 09장)
4개 기준을 0~5 등급으로 평가해 가중합(30/30/25/15) → 0~100 점.
* 유동성(30): 만기 ≤ 필요시점이면 5, 초과 개월 수에 따라 감점, 중도해지 불가 시 0.
* 원금안정(30): 원금보장+예금자보호 5, 원금보장 4, 채권(투자등급) 3, 혼합 2, 주식형 1, 미상 0.
* 세후수익·비용(25): 같은 그룹 내 세후 연환산 수익률의 상대 순위로 0~5.
* 가입조건·관리편의(15): 우대조건 확인/충족, 가입방법(비대면), 한도 적합성.
* **차단 조건**(점수와 별도): 자격 미충족, 필수 위험정보 누락, 비상금 부족 상태에서 유동성 낮은 상품, 데이터 기한 경과(stale). 차단된 후보는 점수가 있어도 추천 목록에서 제외하고 사유를 표시.

### 5.10 은퇴 월별 시뮬레이터 (기획서 10장)
월 t에 대해:
```
r_m = (1 + r_annual)^(1/12) − 1
운용손익_t = max(0, 월초잔액_t) × r_m            # 음수 잔액에 수익 금지
외부순유입_t = 급여 + 사업소득 + 국민연금 + 주택연금 + 기타소득 − 세금
자산전환_t = 주택 매각대금 − 신규 주택 매입 − 거래비용 (해당 월)
순유출_t = 생활비(물가 반영) + 일시비용 + 보유세·수선비
월말잔액_t = 월초잔액 + 운용손익 + 외부순유입 + 자산전환 − 순유출
월말잔액 < 0 이면 → 미충당액(unfunded) += |월말잔액|, 월말잔액 = 0
```
* 물가: `생활비_t = 기준생활비 × (1+π)^(경과년수)`; 기준연도 구매력 기준. 연 단위 계단 상승(매년 1월) 또는 월 연속 중 선택(기본: 연 계단, 기획서 검증 예시와 일치: 2,400만 → 1년 후 2,448만).
* 국민연금: 개시 금액은 `base_year` 화폐가치로 입력, 개시 후 매년 물가만큼 인상(`indexed=True`). `is_net=False`이면 `pension_tax_rate`(사용자 입력, 기본 0과 "확인 필요") 적용.
* 주택연금: 조회값(월지급금)을 입력. 지급유형 `FIXED`(정액) / `STEP_UP`(n년마다 x% 증가) 지원. 대출잔액 = 누적 지급 + 초기보증료 + 연 보증료 + 이자 복리, 주택순가치 = max(0, 주택가 − 대출잔액). 금융잔액에 주택가치를 더하지 않는다.
* 주택 전환: 매각월에 `매각가 − 매입가 − 비용` 이 자산전환 순유입. 기획서 검증 예시: 9억 − 3.3억 − 0.7억 = 5억.
* 조기퇴직: 은퇴월 이후 급여 0, 은퇴월에 퇴직금(세후, 사용자 입력) 유입.
* 유족: 사망월 이후 생활비 × `survivor_expense_ratio`(기본 0.7), 국민연금은 `survivor_pension_rule`(본인 연금 승계 비율 또는 유족연금 입력값).
* 결과: 월별 행 + 연도 집계(소득·생활비·세금·운용손익·인출·연말 잔액·주택순가치·실질잔액), `first_shortfall_ym`, `emergency_maintained`(전 기간 비상금 하한 유지 여부), `end_balance`, `total_unfunded`.
* 재현성: `input_hash = sha256(정렬된 assumptions JSON + engine_version)` 을 `scenario_runs` 에 저장.

### 5.11 스트레스 테스트
물가 {1,2,3}% × 수익률 {0,2,4}% 9개 조합 + 옵션: 초기 투자손실(첫 달 −x%), 의료·돌봄 일시비용(시점·금액), 사업소득 {0,30,50,100}만 원(기본안에서는 0). 각 조합의 `first_shortfall_ym`, 100세 잔액을 표로 반환.

## 6. 수집 엔진 (기획서 04~05장)

* **어댑터 인터페이스**: `fetch(cursor) -> FetchResult(items, raw_pages, coverage, errors)`; `validate(raw)`; `normalize(raw) -> list[ProductRecord | SeriesPoint]`.
* **HTTP 클라이언트**: `https`만 허용, 소스 레지스트리에 등록된 호스트만 허용(SSRF 방어), 리다이렉트 비허용, 응답 크기 상한, timeout. 상태코드 처리:
  * 429 → `Retry-After` 준수(상한 있음), 5xx → 지수 백오프(최대 3회), 401/403 → 재시도 없이 "설정·권한 확인", 404/410 → 연속 실패 카운트, 임계치(3) 이상이면 소스 `DISABLED`.
* **검증**: HTTP 200이어도 JSON 파싱, 필수 필드, API 자체 오류코드(finlife `err_cd != "000"`, ECOS `RESULT.CODE`), 페이징(`now_page_no` vs `max_page_no`) 누락, HTML 응답, 빈 응답 감지.
* **스냅샷**: `raw_hash` 가 같으면 저장 생략, 다르면 새 스냅샷 + 필드별 diff를 `product_changes` 로 기록(기본/우대 금리, 만기, 한도, 가입조건, 판매상태).
* **최신성**: `stale_after_days`(기본 7) 경과 상품은 추천 차단 + 경고.
* **과거 기간**: 시계열(ECOS)은 커서 이후 누락 구간을 `max_days_per_batch` 단위로 소급, 스냅샷형(finlife)은 최신만 수집하고 미실행 기간을 `coverage.UNRECOVERABLE` 로 표시.
* **소스 등록 절차**: `pfie source test <id>` (연결 시험 → 표본 파싱 → 건수/시간 출력) → `pfie source activate <id>`. API 키는 환경변수에서만 읽고, 로그·오류 메시지·URL 표시에서 마스킹.

### 6.1 웹 검색·수집 — WDCE 엔진 사용

공식 API(금감원 finlife, ECOS StatisticSearch)를 뺀 **모든 웹 검색·웹 수집은 WDCE 엔진**([bigheartkr/WDCE](https://github.com/bigheartkr/WDCE))으로 한다. PFIE는 웹 수집기를 따로 만들지 않는다.

* 역할 분담: WDCE = 정책 확인 → 수집(RSS·공공 API·크롤러·스크레이퍼·브라우저·AI 웹 검색) → 정책 적용 → 중복 거르기 → `Record(ai_allowed, url_normalized, content_hash, expires_at)`. PFIE = 소스 설정, 저장(`web_items`), 실행 간 중복 확인(`PfieSeenStore`), 보관기간 삭제, 보고서 표시, AI 입력 판단.
* 설정: `config/web_sources.yaml` (WDCE 형식). 키는 `key_env` 이름만. 약관 미확인은 `읽을거리`(제목·링크만, `ai_allowed=0`). WDCE가 약관 미확인 소스·네이버 검색 API를 거부한다.
* 기본 소스: 한국은행 보도자료·연합뉴스 경제 RSS, AI 웹 검색(예적금 특판, 세제·연금 제도 변경, 주택연금·예금자보호), 키 등록 후 켜는 ECOS 100대 지표·재정경제부 보도자료.
* AI 웹 검색은 사용자 PC의 Claude Code 구독 로그인으로 동작한다(API 키 불필요). 없으면 해당 소스만 `FAILED`로 기록되고 실행은 `PARTIAL`.
* 실행 단계 `collect_web` (QUICK 모드는 건너뜀). 재개 시 이미 성공한 웹 소스는 다시 수집하지 않는다. 결과는 일일 보고서 "금융·제도 소식" 절에 제목·링크·출처·날짜(KST)로 표시한다. 최대 20건을 소스마다 번갈아 뽑아 소스별로 묶는다. AI 검색의 발행일은 WDCE(0.5.1 이상)가 원문 페이지의 meta·JSON-LD에서 읽는다. 발행일이 없는 항목은 수집일을 발행일처럼 쓰지 않고 "발행일 미확인"으로 표시하며 같은 소스 안에서 뒤에 둔다.
* AI 요약 입력은 `public_docs_for_ai()` → `ai_allowed=1` 항목만 `PublicDocument`로.
* 테이블: `web_items`, `web_collect_runs` (`migrations/0002_web_items.sql`).
* 의존성: `wdce` (Python ≥ 3.12), Windows에서는 `tzdata`. WDCE에 태그가 없어 커밋으로 고정, 태그가 생기면 태그로 바꾼다.

## 7. 실행 작업 (기획서 11장)

* **모드**: `QUICK`(저장 데이터로 알림·보고서), `INCREMENTAL`(기본: 커서 이후 수집 + 실패 재시도 + 분석 + 보고서), `DEEP`(선택 상품·시나리오 심층), `FULL`(전체 스냅샷 + 재대사 + 모든 시나리오).
* **단계**: `collect → collect_web → detect_changes → analyze_products → personal_check → retirement → alerts → report`.
* **상태**: `READY → RUNNING → SUCCESS | PARTIAL | FAILED | CANCELLED`. 단계 완료는 트랜잭션으로 `run_steps` 에 기록. 같은 run_id로 재개 시 완료 단계는 건너뜀.
* **잠금**: `job_lock` 행 + heartbeat(30초). heartbeat가 `stale_lock_seconds`(기본 300) 이상 오래되면 강제 종료로 간주하고 탈취 가능. 이전 RUNNING 실행은 재개 대상.
* **예산**: `llm_usage` 합계가 일/월 한도(3,000원/50,000원)를 넘으면 AI 단계를 건너뛰고 `budget_exceeded` 기록(결정론 계산은 계속).
* **보고서 파일**: 임시 파일 작성 → `os.replace` 원자 교체.
* **알림**: 만기 30/7/1일 전, 금리 변경, 정책 시행, 현금 부족 예상. `alert_key`(예: `maturity:{holding_id}:7`) UNIQUE로 중복 0건 보장. 실행이 지연되어 여러 알림 시점을 지나쳤으면 가장 가까운 시점 1건만 생성.

## 8. 보고서·화면

* 일일 보고서(Markdown): 오늘 검토할 사항(상품 변경, 만기, 비상금, 미확인 입력, 데이터 상태) + 각 항목의 **기준일·출처 URL·가정·확인 필요**. AI 의견은 별도 섹션(`[AI 의견]`)으로만.
* 대시보드(현재 단일 HTML): 홈(가용자산, 비상금 충족률, 만기 예정, 최근 보고서, 누락 상태), 금융상품 비교, 은퇴 시뮬레이션 실행.

## 9. REST API (`/api/v1`)

| 메서드·경로 | 기능 |
|-------------|------|
| `GET /health` | 상태 |
| `POST /runs`, `GET /runs/{id}` | 실행 시작(모드), 상태·단계·누락 조회 |
| `GET /products`, `POST /products/compare` | 상품 검색(종류·기간·최신성), 동일 조건 비교 |
| `GET /portfolio`, `POST /transactions`, `POST /transfers` | 자산 현황(가용자금·비상금·보호한도), 거래·이체 등록 |
| `GET /tax-rules`, `POST /tax-rules/{id}/verify` | 유효 규칙 조회, 사용자 확인 후 활성화 |
| `GET /alerts` | 알림 |
| `POST /scenarios`, `POST /scenarios/{id}/run`, `POST /scenarios/{id}/stress` | 가정 저장, 시뮬레이션, 스트레스 |
| `GET /reports/latest`, `GET /sources` | 최근 보고서, 소스 상태 |

변경 API는 로컬(127.0.0.1)에서만 받는다. CORS 비활성.

## 10. 보안·개인정보

* 주소·동호수·주민번호·계좌비밀번호 필드 자체가 없음(스키마 수준 차단). `real_estate` 는 단지명·지역코드·면적·층만.
* API 키: `.env`/OS 환경변수 → `SecretStr`, `redact()` 로 로그·예외 메시지 마스킹.
* LLM 공급자: 기본 비활성. 입력 타입을 `PublicDocument` 로 제한하는 가드. 외부 문서 텍스트는 "데이터" 구획에 넣고 지시로 해석하지 않음.
* ABOF 브리지: 공개 데이터(출처 ID, 발행·수집일, 지표, 단위, 라이선스) JSON 내보내기 + 사업 실험 예산 상한·집행 합계만.
* 백업: `pfie backup` → SQLite online backup API로 `backups/pfie-YYYYMMDD-HHMMSS.db`, `pfie restore <file>`.

## 11. 로드맵과 현재 구현 상태

| 단계 | 작업 | 이번 구현 |
|------|------|-----------|
| P0 기반 | DB, 설정, 로컬 실행, Mock Adapter, 비밀 관리 | ✅ |
| P1 상품 수집 | 금감원 예·적금, ECOS 어댑터, 스냅샷/오류 표시 | ✅ 코드·픽스처 테스트 (실제 키 호출은 사용자 키로 검증 필요) |
| P2 계산·원장 | 상품 비교, 자산/거래/목표, 대사, 유동성 | ✅ |
| P3 운영 MVP | 누적 실행, 재개, 비용 제한, 대시보드·보고서 | ✅ (대시보드는 단일 HTML) |
| P4 절세·확장 | 세제 규칙, 국채·신탁·ETF 수동 비교, 소스 확장 | 🔶 규칙 엔진·시드(DRAFT)·수동 상품 등록 / 국채·ETF 공식 소스 미구현 |
| P5 생애 설계 | 주택·국민/주택연금, 100세 시뮬, 스트레스 | ✅ |
| P6 안정화 | ABOF 연결, 백업 복원, 장기 사용 검증, 클라우드 준비 | 🔶 내보내기·백업/복원만 |

## 12. 테스트 매핑 (기획서 15장)

| ID | 테스트 파일 | 확인 내용 |
|----|------------|----------|
| T01 | `test_t01_collection.py` | finlife/ECOS 픽스처 정상 파싱, HTML·빈 응답·페이징 누락·API 오류코드 감지 |
| T02 | `test_t02_interest_tax.py` | 기획서 예시(109,980원), 예금 단리/복리, 중도해지, 10원 절사 경계, 한도 초과 대체상품, IRR |
| T02+ | `test_risk.py` | 예금자보호 한도(예상이자 포함), 추천 점수 가중치·차단 조건, 그룹 내 수익 비교 |
| T03 | `test_t03_ledger.py` | 이체 중복 집계 방지, CSV 중복 가져오기, 수수료, 평가손익, 대사 불일치 탐지, 수식 삽입 방어 |
| T04 | `test_t04_tax_rules.py` | 시행일 경계, DRAFT 규칙 → 세후 미확정, 버전 교체 |
| T05 | `test_t05_retirement.py` | 0% 수익·0% 물가 산술 일치, 물가 2% 예시(2,448만), 조기퇴직, 잔액 부족(음수 수익 금지), 주택매각 5억, 유족, 주택연금 대출잔액 |
| T06 | `test_t06_runs.py` | 강제 종료 후 재개(완료 단계 재사용, 중복 저장 없음), 404/429/5xx 처리, 30일 이상 미실행 catch-up, 잠금 탈취 |
| T07 | `test_t07_security_budget.py` | 키 마스킹, 비등록 호스트 차단, LLM 가드, 예산 초과 차단, 백업·복원, ABOF 내보내기에 개인정보 없음 |
| T01+ | `test_web_wdce.py` | WDCE 연동: 정책 거부(미확인·네이버 API), 읽을거리 발췌 제거, 실행 간 중복, 보관기간 삭제, AI 입력 경계, 실행 단계·보고서 |
| T08 | 수동 | 30일 실사용 — 자동화 대상 아님 |

## 13. 사용자 확인이 필요한 값 (코드가 추정하지 않음)

급여, 월 저축 가능액, 계좌 잔액, 퇴직금(세후), 실제 국민연금 예상액·개시월·세전/세후, 주택연금 조회값, 주택 시세, 세제 규칙 수치(시드는 모두 `DRAFT`), 예금자보호 한도, 상품별 중도해지율·우대조건 충족 여부.
