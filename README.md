# PFIE
Personal Financial Intelligence Engine — 근로소득 기반 자산 형성부터 은퇴 후 자산 운용·인출까지 관리하는 **개인용 로컬 프로그램**.

- 설계 근거: *PFIE 평생 자산관리 시스템 종합 개발 기획서 v0.1* (2026.12.03)
- 개발 명세: [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)

> 투자 권유·수익 보장 프로그램이 아니다. 자동이체·자동가입·매매 주문 기능은 없다.
> 세율·보호한도 등 규칙은 모두 `DRAFT`로 시작하며, 공식 출처를 확인해 활성화하기 전에는 세후 금액을 확정 표시하지 않는다.

## 빠른 시작

```bash
python3.12 -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env                               # API 키는 환경변수로만

cd backend
python -m app init                                 # DB 생성 + 세제 규칙/소스 초안 적재
python -m app demo-scenario --balance 300000000    # 기획서 초기 프로필로 은퇴 시나리오 저장
python -m app source activate mock                 # 오프라인 데모 소스
python -m app run --mode INCREMENTAL               # 수집 → 분석 → 은퇴 재계산 → 보고서
python -m app serve                                # http://127.0.0.1:8765 대시보드, /api/docs
```

실제 공식 소스 연결:

```bash
export PFIE_FSS_API_KEY=...   # 금감원 금융상품한눈에
export PFIE_ECOS_API_KEY=...  # 한국은행 ECOS
python -m app source test fss_finlife_deposit      # 연결 시험 → 표본 파싱 → 건수/시간
python -m app source activate fss_finlife_deposit
python -m app tax list
python -m app tax verify KR_WITHHOLDING_INTEREST 1 # 공식 출처 확인 후
```

## 테스트

```bash
python -m pytest           # 인수 테스트 T01~T07 (docs/DEVELOPMENT.md §12)
```

## 구성
| 영역 | 모듈 |
|------|------|
| 수집 | 공식 API: `services/collection`, `providers/financial_data` (finlife, ecos, mock) · 웹 검색·수집: [WDCE](https://github.com/bigheartkr/WDCE) 엔진 (`services/collection/web.py`, `config/web_sources.yaml`) |
| 금융 분석 | `services/products` (이자·세후·중도해지·IRR 비교), `services/tax` (시행일 규칙 엔진) |
| 개인 분석 | `services/ledger` (원장·이체·CSV·대사·가용자금), `services/risk` (보호한도·추천 점수) |
| 생애 설계 | `services/retirement` (월 단위 100세 시뮬레이션, 주택·국민/주택연금, 유족, 스트레스) |
| 운영 | `jobs` (모드·잠금·재개·예산), `services/reporting` (알림·일일 보고서), `api` (FastAPI /api/v1) |
