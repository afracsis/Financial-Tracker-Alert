# 01. 구조 진단 (외부 감사)

- 대상: `afracsis/Financial-Tracker-Alert`, `main` 커밋 `9dec21e` (2026-12-28 기준)
- 방법: 소스 읽기, git 이력 집계, 저장소에 커밋된 `docs/data/*.json` 읽기. 앱과 스냅샷 스크립트는 실행하지 않았고 코드도 고치지 않았다.
- 줄 번호는 모두 위 커밋 기준이다.

**표시 규칙**

| 표시 | 뜻 |
|---|---|
| **[사실]** | 코드, git 이력, 커밋된 데이터에서 직접 확인 |
| **[계산]** | 코드의 산식에 커밋된 값을 넣어 손으로 계산. 실제 장애를 재현한 것은 아님 |
| **[의견]** | 감사자의 판단 |

현재 운영 경로는 GitHub Actions → 빈 SQLite → JSON 커밋 → GitHub Pages다(`docs/HANDOFF.md:16-18`). Replit 서버와 텔레그램은 쓰지 않는다. 그래서 피해를 **현재 운영**과 **서버 모드(현재 미사용)**로 나누어 적었다.

---

## 요약

1. **소스 하나가 거절 응답을 해도 전체는 멈추지 않는다. 대신 조용히 다른 점수가 나온다.** [사실] 빠진 지표는 분모에서 제외되고, 레이어가 통째로 비면 0점이 된다(`app.py:1622-1630`). 점수를 보류하는 최소 커버리지 기준은 없다.
2. **2026-12-28 값에서 FRED만 빠지면 총점이 26.0(주의)에서 19.5(정상)로 내려간다.** [계산] 위험이 줄어서가 아니라 데이터가 빠져서 등급이 좋아진다.
3. **이미 일어나고 있는 사례가 있다.** [사실] BIS의 한국 DSR은 12-23 이후 110건에서 0건이 됐다. 이전 정상 데이터는 덮어써졌고 수집 메모는 비어 있다.
4. **예비 소스가 이름만 남은 곳이 있다.** [사실] 국채 입찰은 TreasuryDirect, CAPE는 datasets CSV 하나에 사실상 의존한다.
5. **실패가 드러나지 않는다.** [사실] 스냅샷 스크립트는 수집이 실패해도 정상 종료하고 "데이터 기준" 시각을 새로 찍는다(`scripts/generate_snapshot.py:71-72`, `:442-445`).
6. **화면과 무관한 모듈이 데이터 갱신을 막을 수 있다.** [사실] 스냅샷이 `app.py` 전체를 import하므로 로그인 라이브러리가 없어도 갱신이 시작되지 않는다(`scripts/generate_snapshot.py:30`, `app.py:28-37`).

---

## 1. 기능 목록과 담당 파일·함수

### 1-1. 현재 운영 중인 기능 [사실]

화면 함수는 모두 `docs/index.html`에 있다.

| 기능 | 수집 | 계산·조립 | 화면 |
|---|---|---|---|
| TMRS 총점 | 아래 각 소스 | `_compute_tmrs` `app.py:1245`, `_lin_score` `app.py:1170` | `loadSignalDesk` `:2424`, `renderSignalDesk` `:2503` |
| Lindy Distance | DB 이력 | `_lds_one` `app.py:1001`, `calculate_composite_lds` `app.py:1025` | `renderSignalDesk` `:2562-2605` |
| Inverse Turkey | 없음 (TMRS 결과 사용) | `inverse_turkey_v2` `app.py:1692` | `renderSignalDesk` `:2607-2653` |
| Fragility | `refresh_fragility_fred` `app.py:3432` | `compute_fragility` `fragility.py:262`, `_compute_fragility_axis` `app.py:1217` | `updateRegimeMap` `:3012` |
| 밸류·레버리지 | `refresh_erp` `app.py:2750`, `refresh_buffett` `:2829`, `refresh_cape` `:2909`, `refresh_margin_debt` `:3018` | `calculate_valuation_composite` `app.py:1082` | `renderIndicatorStatus` `:2676` |
| AI 신용 바스켓 | `_fetch_ai_credit_one` `app.py:3829`, `load_ai_cds_manual` `:3977` | `merton_dd` `app.py:3777`, `_ai_credit_score` `:3998` | `renderIndicatorStatus` `:2676` |
| 국채 입찰 수요 | `fetch_treasury_auctions` `app.py:3633` | `_auction_panel` `app.py:3721` | `renderIndicatorStatus` `:2676` |
| 점수 이력 누적 | 없음 | `_update_score_history` `scripts/generate_snapshot.py:213` | `renderSignalDesk` `:2669-2672` |
| Liquidity 탭 | `fetch_mspd` `liquidity.py:158` | `build_liquidity` `liquidity.py:202` | `loadLiquidity` `:1930` |
| Korea 탭 | `_ecos_obs` `korea.py:559`, `_rone_obs` `:585`, `_bis_dsr_obs` `:682` | `build_korea` `korea.py:781`, `_burden_frame` `:732` | `loadKorea` `:1806` |
| Korea 소스 점검 | `build_korea_diag` `korea.py:494` | 같은 함수 | 없음 (`korea-diag.json`만 생성) |
| Fed Rate 탭 | `refresh_nyfed` `app.py:4292` | `get_nyfed` `app.py:4829` | `loadNyfed` `:3298`, `loadNyfedHistory` `:3855` |
| Fed Operation 탭 | `refresh_fedop` `app.py:4268` | `get_fedop` `app.py:4927` | `loadFedOp` `:3446` |
| Credit 탭 | `refresh_single_b_oas` `app.py:2439`, `refresh_ig_oas` `:2469`, `refresh_lqd` `:2495`, `refresh_hyg` `:2553` | `get_data` `app.py:4449` | `loadData` `:2051` |
| Volatility 탭 | `refresh_move` `app.py:2334`, `refresh_skew` `:2400` | `get_volatility` `app.py:5105` | `loadVolatility` `:3720` |
| SEC 공시 메모 | `build_sec_diag` `sec_check.py:122` | `build_sec_filings` `sec_check.py:70` | `buildSecFilingsNote` `:2858` |
| Trepp CMBS 메모 | `_update_trepp` `scripts/generate_snapshot.py:318` | 같은 함수 | Fragility 카드 메모 |
| Claude 해석 | 외부 루틴 호출 `.github/workflows/update-dashboard.yml:73-93` | `scripts/interpretation_brief.py`, `scripts/archive_interpretation.py` | `renderSignalNote` `:2438` |

### 1-2. 숨겨졌거나 쓰지 않는 기능 [사실]

| 기능 | 파일·함수 | 상태 |
|---|---|---|
| JPY Swap | `scrape_jpy_forward` `jpy_scraper.py:179`, `refresh_jpy` `app.py:5372` | 탭 숨김(`docs/index.html:618`). 매번 수집을 시도하지만 `docs/data/jpy.json`은 전부 `null`, 상태는 "데이터 수신 실패" |
| Portfolio | `fetch_all` `portfolio_scraper.py:927`, `refresh_portfolio` `app.py:5551` | 탭 숨김(`docs/index.html:617`). 스냅샷에서 수집 생략(`app.py:5731-5733`) |
| ERS | `docs/index.html:846` | 탭 숨김(`docs/index.html:619`) |
| Google 로그인 | `auth.py:103-181`, `require_login` `app.py:4342` | 정적 페이지에서는 작동하지 않음 |
| 예약 수집 | `start_scheduler` `app.py:1840` | 서버 모드 전용 |
| 텔레그램 알림 | `check_and_alert` `telegram_alerts.py:159`, `alert_inverse_turkey` `:279` | 사용 안 함 |
| Replit 동기화 | `sync_from_github.py` | 사용 안 함 |

---

## 2. 크기, 긴 함수, 중복 로직

### 2-1. 파일별 줄 수 [사실]

| 파일 | 줄 | 파일 | 줄 |
|---|---:|---|---:|
| `app.py` | 5,958 | `scripts/scripts/analyze_jpy_distribution.py` | 201 |
| `docs/index.html` | 4,365 | `scripts/debug_valuation.py` | 199 |
| `templates/index.html` | 3,705 | `jpy_scraper.py` | 189 |
| `korea.py` | 983 | `auth.py` | 181 |
| `portfolio_scraper.py` | 970 | `templates/login.html` | 173 |
| `scripts/generate_snapshot.py` | 453 | `scripts/scripts/test_telegram_alert.py` | 158 |
| `telegram_alerts.py` | 440 | `sec_check.py` | 144 |
| `liquidity.py` | 420 | `scripts/interpretation_brief.py` | 143 |
| `fragility.py` | 319 | `sync_from_github.py` | 107 |
| `scripts/analyze_cp_effr.py` | 211 | `.github/workflows/update-dashboard.yml` | 93 |
| | | `scripts/archive_interpretation.py` | 43 |
| | | `gunicorn.conf.py` | 30 |

문서와 JSON 데이터는 뺐다.

### 2-2. 가장 긴 함수 10개

Python은 구문 분석(AST)으로, JavaScript는 괄호 짝으로 셌다. JavaScript 값은 근사치다. 미사용 화면인 `templates/index.html`은 순위에서 뺐다. [사실]

| # | 함수 | 위치 | 줄 | 실제 피해가 있는가 [의견] |
|---:|---|---|---:|---|
| 1 | `init_db` | `app.py:153-649` | 497 | 대부분 테이블 선언이라 길이는 문제가 아니다. 데이터 삭제가 섞인 것이 문제다(아래 설명) |
| 2 | `_compute_tmrs` | `app.py:1245-1685` | 441 | **있음.** 계산 중 야후를 호출하고 DB에 저장하므로, 산식만 따로 검증할 수 없다(4-1) |
| 3 | `loadFedOp` | `docs/index.html:3446-3717` | 272 | 작음. 탭 하나의 렌더링이지만, 중간 오류가 나면 그 뒤 카드는 그려지지 않는다(`:3714`) |
| 4 | `_startup_full_refresh` | `app.py:5685-5912` | 228 | 낮음. 단계마다 예외를 막는 순차 목록이라 읽기 쉽다 |
| 5 | `build_liquidity` | `liquidity.py:202-420` | 219 | **있음.** 예외 한 건이 탭 전체 갱신을 막는다(5-3) |
| 6 | `refresh_margin_debt` | `app.py:3018-3233` | 216 | 낮음. 다운로드와 엑셀 해석이 한곳에 있지만 피해는 지표 두 개에 그친다 |
| 7 | `loadData` | `docs/index.html:2051-2266` | 216 | 중간. 전체가 `try` 하나라 앞쪽 오류가 뒤쪽 카드를 막고 콘솔에만 남는다(`:2263-2265`) |
| 8 | `start_scheduler` | `app.py:1840-2054` | 215 | 없음(현재 미사용) |
| 9 | `build_korea` | `korea.py:781-956` | 176 | 낮음. 항목별로 격리돼 있다(`korea.py:786-791`) |
| 10 | `get_fedop` | `app.py:4927-5101` | 175 | 낮음. 화면용 조립이 대부분이다 |

**`init_db`의 삭제 구문** — [사실] 시작할 때마다 Single-B OAS가 650bp를 넘는 행을 지운다(`app.py:635-640`). 과거에 잘못 받은 시리즈를 치우려던 코드다. 그런데 점수의 위기 기준은 600bp다(`app.py:1384-1385`).
- 현재 운영: 매번 빈 DB에서 시작하고 이 삭제가 수집보다 먼저 실행되므로 영향이 없다.
- 서버 모드: 650bp를 넘는 실제 위기 때 재시작하면 진짜 값이 지워진다. [의견]

### 2-3. 중복 로직

**이미 결과가 갈라진 중복**

| 중복 | 위치 | 실제 피해 |
|---|---|---|
| 오래된 데이터 판정 기준 | 주간 14일 `app.py:1167`, 30일 `fragility.py:82` | [사실] 지금 은행 레버리지(12-09 자료)는 `snapshot`에서 `stale: true`, `fragility.items`에서 `stale: false`다(`docs/data/signal-desk.json`). **한쪽에서는 만료로 표시된 값이 Fragility 점수에는 들어간다** |
| 화면 두 벌 | `docs/index.html`, `templates/index.html` | [사실] 이름이 같은 함수 39개 중 17개의 내용이 다르다. Korea·Liquidity 탭은 `docs`에만 있다. [의견] 서버 모드로 돌아가면 옛 화면이 나온다. 현재 운영 피해는 잘못된 파일을 고칠 위험 정도다 |

**지금은 결과가 같지만 한쪽만 고치면 어긋나는 중복**

| 중복 | 위치 | 어긋나면 생기는 피해 [의견] |
|---|---|---|
| 지표 임계값 | 계산 `app.py:1273-1543`, 화면 설명 `app.py:800-837` | 화면에 적힌 기준과 실제 점수 기준이 달라진다 |
| 지표 배점(cap) | `TMRS_SPEC` `app.py:1140-1164`, `add()` 인자 `app.py:1273-1543` | 점수와 커버리지 표시가 서로 다른 배점을 쓴다 |
| 레이어 만점 45·30·15 | `app.py:1729-1731`, `app.py:4658`, `scripts/generate_snapshot.py:292` | 배점을 바꾸면 해석 문구와 Regime Map 좌표가 틀어진다 |
| 전일·7일 전 비교 | `app.py:4625-4645`, `scripts/generate_snapshot.py:251-262` | 앱 쪽 결과는 스크립트가 덮어쓴다. 앱만 고치면 화면이 바뀌지 않는다 |
| JPY 연율화 | `app.py:5291-5298`(4자리), `app.py:5463-5470`(2자리) | 이력과 화면의 반올림이 다르다. 현재 미사용 |

**피해가 작은 복사**

- [사실] FRED 변환 함수 `get_fred`가 한 파일에 세 벌 있다(`scripts/generate_snapshot.py:93-104`, `:132-143`, `:185-196`).
- [사실] MOVE와 SKEW 수집(`app.py:2285-2331`, `:2354-2397`), LQD와 HYG 수집(`app.py:2495-2550`, `:2553-2606`)이 거의 같다.
- [사실] ECOS, R-ONE, BIS 해석 코드가 점검용과 화면용으로 따로 있다(`korea.py:187-228`과 `:559-582`, `:326-352`와 `:585-599`, `:374-400`과 `:682-702`). 매 실행마다 두 경로가 모두 돈다(`scripts/generate_snapshot.py:156-159`, `:204-207`).
- [의견] 마지막 항목은 비용이 있다. 외부 요청이 늘고, 점검이 성공해도 화면용 수집이 성공했다는 뜻은 아니다.

---

## 3. git 이력

전체 345커밋(2026-04-08 ~ 12-28) 중 머지 81건을 뺀 264건을 셌다. 이 가운데 101건은 데이터만 바꾼 커밋이다. 파일 이름 변경은 추적하지 않았다. [사실]

### 3-1. 자주 바뀐 파일

| 데이터 커밋 포함 | 횟수 | 데이터 전용 커밋 제외 | 횟수 |
|---|---:|---|---:|
| `docs/data/meta.json` | 94 | `app.py` | 65 |
| `docs/data/signal-desk.json` | 93 | `docs/index.html` | 39 |
| `docs/data/main.json` | 93 | `templates/index.html` | 22 |
| `docs/data/nyfed.json` | 93 | `korea.py` | 16 |
| `docs/data/jpy.json` | 93 | `scripts/generate_snapshot.py` | 13 |
| `docs/data/score-history.json` | 89 | `docs/HANDOFF.md` | 13 |
| `app.py` | 65 | `fragility.py` | 9 |

### 3-2. 함께 바뀌는 파일

비율은 두 파일 중 **덜 바뀐 쪽** 기준이다.

| 파일 쌍 | 함께 | 비율 | 해석 [의견] |
|---|---:|---:|---|
| `docs/index.html` + `fragility.py` | 8 | 89% | 지표를 추가하면 화면도 손봐야 한다 |
| `app.py` + `telegram_alerts.py` | 4 | 80% | 표본이 5건뿐이라 결론 내리기 어렵다 |
| `docs/index.html` + `scripts/generate_snapshot.py` | 10 | 77% | JSON 형식과 화면이 묶여 있다 |
| `app.py` + `templates/index.html` | 15 | 68% | 서버 모드 시절의 묶음이다 |
| `app.py` + `fragility.py` | 5 | 56% | 계산은 분리됐지만 연결부는 `app.py`에 남아 있다 |
| `app.py` + `docs/index.html` | 15 | 38% | `app.py` 변경의 다수는 화면과 무관하다 |

- [사실] **100% 함께 바뀌는 코드 파일 쌍은 없다.** 매 실행 함께 커밋되는 것은 `docs/data/*.json` 묶음이다.
- [사실] 화면은 JSON의 필드 이름을 직접 읽지만(예: `docs/index.html:2563-2566`), 필드가 바뀌었는지 확인하는 자동 테스트는 찾지 못했다. 워크플로도 파일 목록만 출력한다(`.github/workflows/update-dashboard.yml:50-51`).
- [의견] 따라서 피해는 "자주 바뀐다"가 아니라 **한쪽만 바꿔도 배포 전에 걸러지지 않는다**는 데 있다.

---

## 4. 수집·계산·화면·인증이 섞인 곳

### 4-1. `app.py`: 네 가지가 모두 있다 [사실]

| 역할 | 위치 |
|---|---|
| 세션·보안 설정 | `app.py:60-72` |
| DB 스키마 | `app.py:153-649` |
| 수집 | `app.py:654-731`, `:2103-4324` |
| 계산 | `app.py:1001-1764`, `:3772-3942` |
| 화면용 문구·기준표 | `app.py:751-837` |
| 예약 작업 | `app.py:1840-2054` |
| 접근 제한 | `app.py:4333-4359` |
| 화면·API 경로 | `app.py:4364-5680` |

OAuth 처리 자체는 `auth.py`로 나뉘어 있다.

**피해 A. 로그인 문제가 데이터 갱신을 막는다 (현재 운영)**
- [사실] 스냅샷은 `import app`으로 시작하고(`scripts/generate_snapshot.py:30`), 이 줄은 `try` 밖에 있다. `app.py`는 로그인, 스케줄러, JPY·포트폴리오 수집기, 텔레그램 모듈을 맨 위에서 불러온다(`app.py:28-37`).
- [사실] 워크플로는 쓰지도 않는 로그인을 위해 `authlib`를 설치하고 가짜 OAuth 값을 넣는다(`.github/workflows/update-dashboard.yml:35`, `:45-47`).
- [사실] `requirements.txt:1-11`의 라이브러리에는 버전 고정이 없다.
- [의견] 화면에 나오지 않는 모듈의 호환성 문제 하나로 그날 갱신이 통째로 실패할 수 있다.

**피해 B. 점수 계산만 따로 검증할 수 없다 (현재 운영)**
- [사실] `_compute_tmrs`는 DB를 읽고, 야후에서 VIX를 받고(`app.py:1471-1490`), 점수를 계산하고(`:1622-1645`), DB에 쓴다(`:1665-1678`).
- [사실] 시작 과정에서 이 함수가 최소 두 번 돈다(`app.py:5884`, `:5907`). 두 번 다 야후를 다시 부른다.
- [의견] 같은 DB를 넣어도 호출 시점에 따라 점수가 달라질 수 있다. 과거 점수를 재현하거나 산식 변경 전후를 비교하기 어렵다.

**피해 C. 조회 경로가 외부 호출을 한다**
- [사실] `/volatility`는 DB에 VIX가 없으면 응답을 만드는 중에 야후를 부른다(`app.py:5143-5152`).
- [사실] `/fetch-now`는 로그인 없이 외부 수집을 일으킨다(`app.py:4338`, `:5623-5628`).
- [의견] 정적 페이지에는 이 경로들이 없어 외부인이 호출할 수 없다. 서버 모드에서는 외부인이 API 한도를 소모시킬 수 있다.

### 4-2. `scripts/generate_snapshot.py`: 수집·계산·저장 [사실]

- 이름은 JSON 추출이지만 Trepp 웹페이지 해석(`:318-417`)과 Inverse Turkey 지속일·백분위 계산(`:264-287`)도 한다.
- [의견] 피해: `/signal-desk` 응답과 최종 `signal-desk.json`이 다르다. `app.py`만 보고는 화면 값의 출처를 찾을 수 없다.

### 4-3. `docs/index.html`: 화면과 계산 [사실]

- 브라우저가 CP 스프레드와 경고 등급을 다시 계산하는 코드가 있다(`:3140-3191`).
- FRED 자동 값이 있으면 쓰지 않도록 막아 두었다(`:2174`).
- [의견] 피해는 AA 금리 수집이 실패했을 때만 생긴다. 브라우저에 저장된 옛 수동 입력(`:3194-3196`)으로 계산한 값이 카드에 나올 수 있고, 이 값은 TMRS와 다르다.

### 4-4. 섞이지 않은 곳

`fragility.py`는 데이터를 함수로 받아 계산만 한다(`fragility.py:262-263`). `liquidity.py:202-203`과 `korea.py:781`도 수집 함수를 바깥에서 받는다.

---

## 5. 데이터 소스 하나가 죽으면 어디까지 멈추는가

### 5-1. 공통 구조

- [사실] 수집은 한 줄로 차례차례 돈다(`app.py:5685-5912`). 대부분의 단계가 예외를 따로 막으므로 한 단계의 오류는 다음 단계로 번지지 않는다.
- [사실] **DB가 매번 비어 있어서 어제 값으로 버티지 못한다**(`docs/HANDOFF.md:18`, `scripts/generate_snapshot.py:24-26`). 오늘 못 받은 지표는 그날 점수에서 바로 빠진다.
- [사실] 앱 경로가 오류를 내면 이전 JSON이 남는다. 하지만 200 응답에 빈 값이 담기면 이전 정상 JSON을 덮어쓴다(`scripts/generate_snapshot.py:74-86`).

### 5-2. 소스별 영향 범위

| 죽은 소스 | 멈추는 것 [사실] | 계속 도는 것 | 점수 영향 |
|---|---|---|---|
| **FRED** | L1 8개 중 6개, L2 7개 중 4개. Fragility 대부분, Credit 탭 대부분, Liquidity 탭 대부분, Korea의 부채/GDP | NY Fed 금리, 야후 지표, ECOS·R-ONE | **가장 큼** |
| **Yahoo** | L1 MOVE, L2의 AI 신용·HYG·LQD, L3 5개 중 4개, 버핏지표, Liquidity 밸류 갭 | VIX는 FRED로 대체(`app.py:1491-1496`) | **큼.** L3 15점이 VIX 하나로 정해진다 |
| **NY Fed** | SOFR−IORB, SOFR 텀(`app.py:1268`, `:1331`), Fed Rate 탭, Fed Operation 탭 대부분 | 나머지 | 중간. SRF 사용액은 결측이 아니라 **0으로 처리**된다(`app.py:1302-1305`) |
| **TreasuryDirect** | 국채 입찰 지표(5-4) | 나머지 | 작지만 단계 판정을 바꿀 수 있다 |
| **FiscalData** | 단기국채 비중, 입찰의 과거 이력 | TreasuryDirect 최근 결과 | 만기별 결과가 4건 미만이면 그 만기는 빠진다(`app.py:3732`) |
| **CAPE CSV** | CAPE와 이를 쓰는 초과 CAPE 수익률 | 나머지 밸류 | F에만 영향(5-4) |
| **FINRA** | 마진부채/GDP, 순신용 비율 | 나머지 | F에만 영향 |
| **OFR** | 헤지펀드 레버리지 | 나머지 | F에만 영향 |
| **ECOS / R-ONE / BIS** | Korea 탭의 해당 카드 | 미국 지표 전부 | 없음 |
| **SEC** | 공시 메모. 빈 목록으로 덮어쓴다(`scripts/generate_snapshot.py:169-170`) | 나머지 | 없음 |
| **Trepp** | 새 달 값만. 기존 파일은 유지(`scripts/generate_snapshot.py:382-385`) | 나머지 | 없음 |
| **Investing.com** | JPY(이미 실패 중, 탭 숨김) | 나머지 | 없음 |
| **Claude 루틴** | 새 해석. 이전 해석에 "그 전 값 기준"이라고 표시된다(`docs/index.html:2461`) | 점수와 데이터 전부 | 없음 |

### 5-3. 전체가 멈추는 경우

**A. FRED가 거절하지 않고 응답을 끌 때**
- [사실] 시리즈 하나가 최대 15초씩 3번, 대기 6초를 더해 약 51초를 쓴다(`app.py:676-694`). 연속 실패 시 남은 요청을 건너뛰는 장치는 없다.
- [계산] 한 번 실행에 FRED 요청이 약 70회다. 모두 시간 초과면 약 60분으로 작업 제한 20분(`.github/workflows/update-dashboard.yml:12`)을 넘는다. 커밋 단계에 닿지 못해 **FRED와 무관한 탭까지 전부 갱신되지 않는다.** 즉시 거절되면 추가 시간은 약 7분이다.
- [사실] 여유는 줄고 있다. `generated_at`부터 커밋까지 걸린 시간은 12-15까지 대체로 1분 안팎이었고, Korea 탭이 들어간 뒤 최근 10회는 5.0~10.2분이다. 이 시간에는 앞부분의 주 수집이 들어 있지 않다.

**B. MSPD가 JSON이 아닌 응답을 줄 때**
- [사실] `json.loads`가 보호되지 않아(`liquidity.py:171`) `build_liquidity` 전체가 실패한다. 이전 `liquidity.json`은 남지만(`scripts/generate_snapshot.py:121-124`) 화면 상단 시각은 새로 찍힌다.
- [의견] 보조 차트 하나 때문에 탭 전체가 옛 값에 머문다.

### 5-4. 멈추지 않아서 더 위험한 경우

**A. 데이터가 빠지면 등급이 바뀐다** [계산]

12-28 값(`docs/data/signal-desk.json`)을 `app.py:1622-1645`, `:1692-1712` 산식에 넣었다. 기준 행은 실제 게시 점수와 일치한다. Fragility는 실제 값으로 고정했고, VIX는 FRED 값도 같다고 가정했다.

| 가정 | L1 | L2 | L3 | 총점 | 등급 | Inverse Turkey |
|---|---:|---:|---:|---:|---|---|
| 정상 (실제) | 11.47 | 10.06 | 4.46 | 26.0 | 주의 | 없음 |
| FRED 전체 결측 | 3.75 | 11.28 | 4.46 | **19.5** | **정상** | 없음 |
| Yahoo 결측, VIX만 대체 | 13.04 | 9.31 | 0.00 | 25.3 | 주의 | **경계** (게이지 29.3) |
| NY Fed 결측 | 9.25 | 10.06 | 4.46 | 23.8 | 주의 | 없음 |
| 국채 입찰만 결측 | 12.13 | 10.06 | 4.46 | 26.7 | 주의 | **경계** (게이지 0.5) |
| 전부 결측 | 0 | 0 | 0 | 0.0 | **정상** | 없음 |

- [사실] 레이어의 유효 지표가 없으면 0.0점이다(`app.py:1628`). 이 점수도 `score-history.json`에 정상 기록처럼 쌓인다(`scripts/generate_snapshot.py:219-249`).
- [사실] 완화 장치는 있다. 화면에 "유효 지표 n/n"과 커버리지 색이 나온다(`docs/index.html:2522-2541`). 하지만 등급 배지는 그대로 표시된다(`:2525-2529`).
- [사실] 누적 이력에는 커버리지 값이 없다(`scripts/generate_snapshot.py:227-246`). 지표 목록(`snap`)에서 빠진 항목을 찾아 역추적할 수는 있다. [의견] 점수 차트만 보면 데이터 결측으로 내려간 날과 실제로 위험이 줄어든 날을 바로 구분할 수 없다.
- [의견] **이 문서에서 가장 먼저 다룰 항목이다.**

**B. 실제 사례: BIS 한국 DSR** [사실]
- `korea.json`의 가계 DSR 건수는 12-23에 110에서 0으로 바뀌었고, 최근 네 번의 스냅샷에서 모두 0이다.
- 수집 함수는 실패하면 예외 없이 빈 값을 돌려준다(`korea.py:682-702`). 메모는 예외가 나야 기록되므로(`korea.py:786-791`) `notes`가 비어 있다.
- 새 파일이 이전 110건을 덮어썼다(`scripts/generate_snapshot.py:198-200`).
- 판정은 결측을 "상승 아님"으로 처리한다(`korea.py:752-755`). 지금은 대출금리가 올라 "부담 상승, 아직 연체 전"이 유지된다.
- [의견] 여러 항목이 함께 비면 "빚은 쌓였지만 부담은 완화"라는 안심 문구가 나올 수 있다(`korea.py:762-768`).

**C. 예비 소스가 실제로는 예비가 아니다** [사실]
- **국채 입찰**: FiscalData의 최신 자료는 10-08에 멈춰 있고 TreasuryDirect는 12-22다(`signal-desk.json`의 `fetch_diag.auctions`). 45일이 넘은 결과는 점수에서 빠진다(`app.py:1351-1357`). 따라서 TreasuryDirect만 죽어도 이 지표는 사라진다. TreasuryDirect의 주소 4개 중 2개는 이미 HTTP 500을 낸다.
- **CAPE**: 소스 3개 중 Yale과 multpl은 0건이고 CSV만 1,751건이다(`fetch_diag.cape`). 두 곳이 막힌다는 것은 운영자도 알고 있다(`docs/HANDOFF.md:181`).

**D. 역레포 결측이 0으로 바뀐다** [사실]
- 자료가 없거나 10일보다 오래되면 0으로 넣는다(`liquidity.py:224`). 2013년 이전 공백을 위한 처리지만 최근 결측에도 적용된다.
- [의견] 순유동성이 부풀고 "역레포 완충 소진" 신호(`liquidity.py:378`)가 켜진다.

**E. 실패가 초록색으로 끝난다** [사실]
- 각 단계는 오류를 기록만 하고 넘어간다(`scripts/generate_snapshot.py:41-51`, `:74-86`, `:121-124`). `generated_at`은 수집 결과와 상관없이 정해진다(`:71-72`).
- 화면 상단은 이 시각을 "데이터 기준"으로 보여준다(`docs/index.html:4356-4359`).
- [의견] 이 시각은 "실행 시각"에 가깝다. 운영자는 옛 파일이나 빈 값을 최신 자료로 읽을 수 있다.

---

## 6. 그 밖에 확인한 것

- **Inverse Turkey 단계 조건** — [사실] "경계"와 "감지"에는 "아래 > 표면" 조건이 없다(`app.py:1705-1708`). 실제로 12-17은 게이지 0.0인데 단계가 "경계"로 기록됐다(`docs/data/score-history.json`). [의견] 의도한 설계인지 확인이 필요하다.
- **TGA 방향** — [사실] ADR은 "TGA 주간 유출 30→150"(`docs/decisions/2026-12-08-tmrs-v2-redesign.md:41`), 코드는 "증가만 점수"(`app.py:1320-1327`)다. [의견] TGA 증가는 시중 자금의 유출이므로 같은 뜻일 수 있지만 표현이 반대로 읽힌다.
- **인계 문서의 옛 정보** — [사실] `docs/HANDOFF.md:184`는 `app.py`에 이름이 같은 함수가 여럿 있다고 적었지만, 현재 커밋에는 없다.
- **서버 모드 잠재 문제 (현재 미사용)**
  - [사실] 동기화 목록에 `fragility.py`가 없다(`sync_from_github.py:27-36`). `app.py:1205-1209`는 import할 때 이 파일이 필요하다. 이 목록만 받은 새 환경에서는 시작되지 않는다.
  - [사실] 허용 이메일이 비어 있으면 모든 Google 계정이 로그인할 수 있다(`auth.py:132`).
  - [사실] 한국 CDS 수집은 TLS 인증서 검증을 끈다(`portfolio_scraper.py:221-225`).

---

## 7. 잘된 점

- **단계별 격리가 있다.** [사실] 수집 한 단계의 예외가 다음 단계를 막지 않는다(`app.py:5697-5910`).
- **결측을 숨기지만은 않는다.** [사실] 지표 단위로 결측·만료·지연을 구분해 화면에 보낸다(`app.py:842-867`, `:1595-1620`). 소스 진단도 JSON에 남긴다(`app.py:4694`). 이번 감사에서 예비 소스 문제를 찾은 근거가 이 기록이다.
- **날짜를 맞춰 비교한다.** [사실] SOFR과 IORB, A2/P2와 AA를 같은 날짜 기준으로 뺀다(`app.py:1258-1260`, `:1278-1282`).
- **일시 오류를 견딘다.** [사실] FRED는 재시도하고(`app.py:676-694`), 야후 일봉이 비면 다시 받는다(`app.py:3489-3524`).
- **새 영역은 분리하고 있다.** [사실] Fragility, Liquidity, Korea, SEC가 별도 모듈이다. [의견] `app.py`를 한 번에 쪼개지 않고 새 기능부터 나누는 방식은 합리적이다.
- **동시 커밋에 대비했다.** [사실] 저장에 실패하면 최신 커밋 위에서 3번까지 다시 시도하고, 끝내 실패하면 작업을 실패로 표시한다(`.github/workflows/update-dashboard.yml:62-69`).
- **데이터 이력이 git에 남는다.** [사실] DSR이 언제 사라졌는지 특정할 수 있었던 이유다.
- **결정 이유가 문서로 남아 있다.** [사실] `docs/decisions/`와 `docs/HANDOFF.md`에 산식과 소스 선택 근거가 있다.

---

## 8. 확인하지 못한 것

- **실제 장애 때의 동작.** 앱 실행이 금지돼 5장의 장애 결과는 코드와 계산으로만 판단했다. 5-4 표는 Fragility, Lindy 변화를 반영하지 않았다.
- **Actions 실행 기록.** 로그를 보지 않아 전체 소요 시간, 과거 실패 횟수, 실제 설치된 라이브러리 버전을 모른다.
- **DSR이 사라진 원인.** BIS의 주소 변경, 차단, 일시 장애 중 무엇인지 확인하지 않았다.
- **외부 소스의 현재 상태.** 직접 호출하지 않았다. 본문의 상태는 커밋된 진단 기록 기준이다.
- **FRED 요청 횟수.** 코드를 따라 센 값이라 실제와 몇 회 다를 수 있다.
- **화면의 실제 모습.** 브라우저로 열지 않아 결측 카드가 어떻게 보이는지는 코드로만 확인했다.
- **저장소 밖 설정.** GitHub 시크릿, Claude 루틴 설정, 서버 모드가 다른 곳에 배포돼 있는지는 볼 수 없었다.
- **덜 읽은 파일.** `portfolio_scraper.py`, `telegram_alerts.py`, 보조 분석 스크립트는 핵심 부분만 읽었다. 숫자가 맞는지(산식의 금융적 타당성)는 이번 범위가 아니다.
