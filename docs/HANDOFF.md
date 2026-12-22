# Financial Tracker — 작업 인수인계 (2026-12-08 ~ 12-10)

> 목적: 다음에 Claude Code 로 이 저장소 작업을 이어갈 때 맥락을 바로 잡기 위한 문서.
> 점수 산식·지표·임계값의 **기준 문서**는 [`docs/decisions/2026-12-08-tmrs-v2-redesign.md`](decisions/2026-12-08-tmrs-v2-redesign.md) 입니다.
> Fragility 는 12-10 개편 ADR 2건이 그 위에 덮어씁니다: [`2026-12-10-fragility-history-valuation-level.md`](decisions/2026-12-10-fragility-history-valuation-level.md), [`2026-12-10-fragility-regroup-financial-leverage.md`](decisions/2026-12-10-fragility-regroup-financial-leverage.md).
> 이 문서는 그 ADR 에 없는 **진행 경위, TW님의 판단 원칙, 운영·검증 방식, 남은 과제**를 담습니다.

---

## 1. 한 줄 요약

"부채 지표를 추가하고 싶다"에서 시작해 TMRS · Lindy Distance · Inverse Turkey 세 축을 다시 설계하고 Fragility 축을 새로 만들었습니다(PR #27~#34). 이후 화면을 정리했고(PR #35~#40), 12-10 에 Fragility 를 개편했습니다(PR #41~#43: 장기 이력 버그 수정, 밸류는 수준만, 금융 레버리지 묶음, 🫧 밸류 극단 표시). 같은 날 💧 Liquidity 관찰 탭(PR #45)을 추가하고 탭 순서를 정리했습니다(PR #46: Signal → Liquidity → Fed Rate → Fed Operation → Credit → Volatility, Data History 탭 제거). 모두 main 에 머지되어 매일 07:15 KST 스냅샷에 반영됩니다.

## 2. 운영 환경 (중요)

- **Replit 은 쓰지 않음.** GitHub Pages(`docs/`) + GitHub Actions(`.github/workflows/update-dashboard.yml`).
- Actions: `workflow_dispatch`(수동 실행)만. **예약(cron) 실행은 없음**(2026-12-12 제거, GitHub 예약이 9~13시간씩 밀려서). 매일 07:15 KST 에 Claude 루틴이 그날 0시 이후 실행이 없으면 대신 실행한다. **push/머지로는 돌지 않음.**
  - `scripts/generate_snapshot.py` 가 **빈 SQLite DB** 에서 시작해 `initial_load()` → `_startup_full_refresh()` → Flask 테스트 클라이언트로 `docs/data/*.json` 생성 후 커밋.
  - 그래서 수동 입력 테이블이나 DB 누적 이력에 의존하는 로직은 Actions 에서 작동하지 않음. 누적이 필요하면 `docs/data/score-history.json`(최대 800일)에 쌓는다.
- **텔레그램 알람은 쓰지 않음.** TW님이 매일 아침 대시보드를 직접 확인. 워크플로에 텔레그램 시크릿도 없음.
- 시크릿: `FRED_API_KEY` 만 (repo secret).
- PR 마다 Vercel 프리뷰가 자동 생성됨(정적 미리보기, 데이터는 브랜치의 docs/data).
- **반영 시점**:
  - 화면 코드(`docs/index.html`)는 머지 후 1~2분 뒤 Pages 에 반영된다.
  - 데이터(json)는 Actions 가 다시 돌아야 바뀐다. 다음 날 07:15 루틴 실행을 기다리거나 Actions 탭에서 main 으로 Run workflow 를 누른다.

## 3. 작업 방식 (TW님과 합의)

- 코드 변경은 **TW님 합의 후**. 작은 PR 단위로 올리고 TW님이 머지.
- 실데이터 검증: 브랜치를 올린 뒤 **TW님이 Actions 탭에서 해당 브랜치를 골라 Run workflow** → 브랜치에 커밋된 `docs/data/signal-desk.json` 을 읽어 확인.
  - 클라우드 Claude 세션은 workflow_dispatch(403)·워크플로 파일 수정 push 가 막혀 있었고, 샌드박스에서 FRED 등 외부 API 접속도 불가했다.
  - 로컬 Claude Code 라면 `FRED_API_KEY` 를 넣고 `python scripts/generate_snapshot.py` 로 직접 검증할 수 있다.
- 수집 진단: `signal-desk.json` 의 `fetch_diag`.
  - `auctions`: 소스별 입찰 건수·최신일
  - `fragility_fred`: FRED 시리즈별 건수, 첫·마지막 날짜 (OFR 은 `OFR:<mnemonic>`)
  - `cape`: 소스별(datasets_csv / yale_xls / multpl) 건수·마지막 달
  - `sofr_iorb`: SOFR·IORB 각각의 기준일 (같은 날짜끼리 비교)
- UI 변경은 **먼저 미리보기(스크린샷)를 보여주고** 승인받은 뒤 PR.
- 문서는 작업이 끝난 뒤 한 번에 정리(PR #34 에서 수행).
- 대화는 "TW님" 호칭과 존댓말.

## 4. TW님의 판단 원칙

1. 목적은 **사전 포착**. 시장 깊은 곳(자금 배관 → 신용)의 이상을 먼저 본다. 주가 낙폭 같은 **결과값은 점수에 넣지 않는다.**
2. **불안정한 데이터는 욕심내지 않는다.** 수집이 반복 실패하거나 공표가 중단되면 제외한다(JPY 베이시스, Korea CDS, Manheim, NY Fed HHDC, Fitch 수동입력, MVLOAS).
3. 빠른 스트레스(TMRS)와 느린 취약성(Fragility)을 섞지 않는다.
4. 숫자 옆에 해석 메모를 붙인다(입찰 결과, 직전·3개월·1년 대비 변화).
5. 화면에 **행동(매수·매도) 뉘앙스의 라벨을 쓰지 않는다.** "Strong Long Entry" 를 상태 이름으로 바꾼 이유.
6. 유료 데이터 대신 무료 대용을 쓴다(AI CDS → Merton DD + 풋 IV). 기사에서 본 CDS 는 수동 비교칸에만 넣고 점수에는 반영하지 않는다.
7. (12-10) **레버리지는 위험가중치 없이 본다.** 바젤 III 위험가중(국채 0%)이나 SLR 처럼 규제 조정이 들어간 지표는 쓰지 않고, 총자산 ÷ 자기자본 그대로 본다. 2008년 이후 레버리지는 은행에서 비은행(헤지펀드·딜러)으로 옮겨갔으므로 옮겨간 곳까지 함께 본다.
8. (12-10) **밸류는 수준의 문제다.** 몇 년째 기록을 경신해도 "고점에 머문다"는 이유로 점수가 깎이면 안 된다(속도 미반영). 백분위는 반드시 장기 이력으로 계산한다.
9. (12-10) 버블 판단은 다섯 번째 축으로 만들지 않는다. F 안에 반영하고, 밸류 묶음이 극단(≥ 0.8)이면 🫧 표시만 붙인다.

## 5. 네 축 읽는 법 (TW님 정리 + 보완, 12-09 합의)

| 축 | 읽는 법 | 함께 볼 것 |
|---|---|---|
| TMRS | 높을수록 스트레스 (20/40/60) | 합계보다 **어느 레이어**에서 나오는지. L1 이면 깊은 신호 |
| Lindy | 작을수록 장벽에 가까움 (0.50/0.25/0.10) | **최약고리**. 하나라도 0.25 이하면 등급 하향. ⚠ = 20일 내 도달확률 > 5% |
| Inverse Turkey | 아래 > 표면이면 경계 | 관찰: 아래 ≥ 0.20 이고 아래 > 표면. **N일째**가 길수록 무게 |
| Fragility | 사분면 위치 + 60일 꼬리 + 🫧 | 꼬리가 **위로** 가는지. F 는 IT 승수(0.75+0.5F)로 다른 신호를 증폭. 🫧 = 밸류 묶음 ≥ 0.8 (위치와 별개로 "버블 영역") |

한 문장: TMRS = 지금 얼마나 아픈가, Lindy = 터지기까지 얼마나 남았나, IT = 시장이 그걸 무시하나, Fragility = 터지면 얼마나 번지나.
아침 확인 순서 제안: IT 단계 → Lindy 최약고리 → TMRS 레이어 구성 → Fragility 꼬리.

## 6. PR 이력

| PR | 내용 | 비고 |
|---|---|---|
| #27 | TMRS v2 산식 (연속 점수, 유효 cap 100점 환산, L1 45/L2 30/L3 15/Div 10) | 첫 실데이터 13.0 |
| #28 | CCC OAS, 10Y 텀프리미엄, 국채 입찰 수요, VIX÷VIX3M, VVIX, KRE÷SPY, `fetch_diag` | FiscalData 입찰 공표 지연 발견 |
| #29 | AI 신용 바스켓 (CoreWeave·Nebius·SoftBank·Oracle) Merton DD + 풋 IV, `data/manual/ai_cds.csv` | 내 수정 커밋 전에 머지됨 |
| #30 | AI DD 를 자기 과거 2년 백분위로 점수화, 풋 IV 를 호가로 BS 직접 계산, TreasuryDirect `auctioned` 병합 | |
| #31 | Lindy Distance v2 (σ거리, 도달확률 3종, 최약고리, AI 장벽 = 자기 하위 5% DD) | 텔레그램 Lindy 알람 제거 |
| #32 | Inverse Turkey v2 (게이지·3단계·N일째·1년 백분위, Divergence = 게이지/10) | `tmrs_scores.it_json` |
| #33 | Fragility 축 (`fragility.py`, `fred_series` 테이블), IT 승수·Regime Map Y = F | 분기 stale 300일, MVLOAS 제외 |
| #34 | ADR + README/Reference/Scoring Logic 에 v2 기준 안내 | Claude Doc 상단 '구현 결과' 절 |
| #35 | Regime 사분면 이름 변경(평온/🦃 조용한 취약/일시적 긴장/균열), 60일 궤적, 묶음 막대·극단/가속 목록 | quadrant 키 calm/quiet_fragile/transient_stress/fracture |
| #36 | Oracle 5Y CDS 400bp+ (2026-12-07) 수동 입력 | 정확값 미공개, Zerohedge 420 미확인 |
| #37 | Signal Desk 상단 2×2 (TMRS·Lindy / IT·Fragility), IT 게이지 추이·단계 기준 | 900px 이하 1열 |
| #38 | 이 문서(HANDOFF.md) + CLAUDE.md | |
| #39 | Fragility 카드에 이력 최고/최저와 시점 자동 표기, 월·분기 기준월 라벨 | Margin/GDP 가 10월분인 건 FINRA 공표 지연(정상) |
| #40 | 메인 탭 AA CP 를 FRED DCPN30 자동 우선(수동·localStorage 는 대체용), SOFR−IORB 같은 날짜 비교 | FOMC 직후 IORB 가 먼저 바뀌어 −24bp 로 보이던 문제 |
| #41 | Fragility 장기 이력 수정(GDP 1947~), Buffett = Z.1 시가총액/GDP(1960~) 연결, 밸류는 수준만 | 밸류 0.46 → 1.00 |
| #42 | Fragility 재편: 시장·금융 레버리지 묶음(은행 H.8·딜러 Z.1·헤지펀드 OFR·NFCI), 초과 CAPE 수익률, 가계 주식 비중, BIS 갭 삭제, ABS 참고 카드, CAPE 복구 | 가중 30/25/25/20 |
| #43 | Regime 카드 🫧 밸류 극단 표시 | |
| #45 | 💧 Liquidity 탭 (관찰용, 점수 미반영): 순유동성·유동성 대비 밸류 갭·재정·발행 구성·QT·M2·회수 신호 7개 | ADR `2026-12-10-liquidity-tab.md` |
| #46 | 탭 순서: Signal → Liquidity → Fed Rate → Fed Operation → Credit → Volatility. Data History 탭 제거 | `history.json` 등 데이터 생성은 그대로 유지 |
| #49 | Fragility 점수 항목 추가: 가계부채/GDP (`hh_debt_gdp`, 부채 잔고), 모기지 연체율 (`mortgage_delinq`, 가계신용) | CMDEBT/GDP 65.65% 30%ile, DRSFRMACBS 1.81% 22.5%ile. ADR `2026-12-10-fragility-housing.md` |
| #50 | Fragility 참고 카드 3종: CRE 연체율 (`cre_delinq`), 주택 자기자본 비율 (`home_equity_share`), 주택가격/임대료 (`price_rent`) | F 미반영. DRCRELEXFACBS 1991~, 자기자본 비율 71.9%로 역사적 최고(dir -1 → 위험 낮음), price_rent 74.1%ile |
| #51 | Trepp CMBS 연체율 메모: `docs/data/trepp-cmbs.json` 월별 누적, `_update_trepp()` 스크래핑, `cre_delinq` 카드 배너 표시 | TreppTalk 블로그 3개 URL 패턴 시도 → graceful fallback. 초기값 2026-11 overall 7.73% |
| #58·#59 | 🇰🇷 한국 데이터 점검 `korea.py` → `korea-diag.json` (FRED BIS·Yahoo·ECOS·R-ONE·KOSIS), 출처 코드 확정 | pykrx 는 Actions 에서 빈 응답 → 제외. ADR `2026-12-16-korea-tab-plan.md` |
| (2단계) | 🇰🇷 Korea 관찰 탭 (점수 미반영): `korea.build_korea()` → `docs/data/korea.json`, Liquidity 다음 탭. 주식·부동산(전국/서울)·부채 카드 3개 + 차트 9개, 과열기/냉각기 배경 띠 | 배지는 상태 문구만. 게이지 점수화는 3단계 |
| (12-22) | AI 신용 카드에 "최근 차입·주요 공시" 메모 (SEC EDGAR, 점수 미반영): `sec_check.py` → `sec-diag.json`·`sec-filings.json` | Oracle·CoreWeave 8-K 항목 분류, 90일. 부채 수치는 회사마다 태그가 달라 Yahoo 값을 대체하지 않음 |
| (12-22) | Signal Desk 우측 "Claude 해석" 사이드바 (점수 미반영): 어제 마지막 업데이트와 지금을 비교한 해석 | 기준 `data/interpretation/guide.md`(TW님 추가 기준이 최우선), 절차 `data/interpretation/README.md` |

## 7. 코드 지도

- `app.py` (Flask, ~5.8k 줄)
  - `TMRS_SPEC`, `LAYER_WEIGHTS`, `_STALE_DAYS` (D7/W14/M100/Q300), `_lin_score`, `_tier_from_s`
  - `_compute_tmrs()`: 지표 dict `inds[key] = {name, layer, cap, value, unit, tier, score, date, freq, note?...}`. cap 0 = 점수 미반영 참고. layer `"F"` = Fragility 카드.
  - `_compute_fragility_axis(conn)` → `fragility.compute_fragility(...)`
  - `inverse_turkey_v2(under, surface, frag, inds)`, `IT_STAGES`
  - `LDS_V2_SPEC`, `calculate_composite_lds(snapshot)`, `_lds_one`, `_hit_probs`, `_max_ignorance`
  - 수집: `refresh_ccc_oas`, `refresh_term_premium`, `refresh_yf_closes`(`yf_close` 테이블), `fetch_treasury_auctions`/`refresh_treasury_auctions`/`_auction_panel`, `refresh_ai_credit`/`_fetch_ai_credit_one`/`merton_dd`/`implied_vol_put`, `load_ai_cds_manual`, `refresh_fragility_fred`
  - `fetch_fred_observations(series_id, limit, start="2020-01-01")`. 긴 이력이 필요하면 start 를 지정한다.
  - `/signal-desk` 응답: snapshot, it, lds, fragility, regime(l1_norm, y, y_source, quadrant), fetch_diag, coverage …
- `fragility.py`: 순수 계산. `GROUP_WEIGHTS`, `FRAG_SPEC`, `FRED_IDS`, `OFR_IDS`, `score_series`(수준 최근 30년 백분위 + 속도 10년 z, mode 로 level/speed/level+speed 선택), `compute_fragility`.
  - `src` 종류: `fred` · `ratio`(분자/분모, 단위 자동 ÷1000) · `table`(DB 테이블) · `splice`(최근 테이블 + 장기 FRED 비율을 겹치는 분기 배율로 연결, Buffett) · `lev`(자산 ÷ (자산−부채)) · `ecy`(100/CAPE − DFII10) · `gap`(BIS 갭, 현재 미사용).
  - 묶음 `"참고"` 는 F 에 넣지 않는 카드(ABS 발행체 부채). 화면의 극단·가속 목록에서도 뺀다.
  - OFR Hedge Fund Monitor 는 `refresh_fragility_fred` 가 `https://data.financialresearch.gov/hf/v1/series/timeseries` 에서 받아 `fred_series` 에 `OFR:<mnemonic>` 으로 저장.
- `scripts/generate_snapshot.py`: json 생성.
  - `score-history.json` 누적 필드: total, l1~l3, div, it_gauge, it_stage, it_under, frag, lds, snap.
  - IT 보강: days_in_stage, under_pct_1y, history. Regime 보강: trail 60일.
- `docs/index.html`: 대시보드. `loadSignalDesk`, `renderIndicatorStatus`, `buildIndicatorCard`, `IND_SOURCE`, `updateRegimeMap`.
- `liquidity.py` → `docs/data/liquidity.json` (`_write_liquidity()` in generate_snapshot). 화면 `pane-liquidity` / `loadLiquidity()`. 점수와 무관.
- `scripts/interpretation_brief.py`: 해석용 비교 브리프, `--needed`(새 해석이 필요한지)·`--check`(형식·없는 숫자·행동 표현 검사). 해석은 Claude 예약 작업이 `docs/data/interpretation.json` 하나만 main 에 직접 커밋한다(TW님 승인 12-22). 실행 시점: main 대시보드 갱신이 끝날 때(`update-dashboard.yml` 마지막 단계, 시크릿 `CLAUDE_NOTE_TOKEN`) + 매일 07:48 KST 확인. 지난 해석은 다음 갱신 때 `scripts/archive_interpretation.py` 가 `docs/data/interpretation-history/날짜.json` 으로 쌓고(하루 마지막 것만), 카드에서 날짜를 골라 본다. 화면은 `renderSignalNote()`, 1360px 이상 사이드바·미만은 맨 위 접이식. `score-history.json` 의 `snap[*].pts`·`lds_ind` 는 이 브리프용(12-22~).
- `sec_check.py`: SEC EDGAR 접속(키 불필요) → `sec-filings.json`(카드 메모)·`sec-diag.json`(진단). 화면은 `buildSecFilingsNote()`. 문구는 8-K 항목 번호 분류이며 내용 요약이 아니다. `www.sec.gov` 는 연락처 없는 User-Agent 를 403 으로 막지만 쓰는 곳은 `data.sec.gov` 라 영향 없다. 막히면 `SEC_USER_AGENT` secret 과 워크플로 `env:` 한 줄을 추가한다.
- `data/manual/ai_cds.csv`: `date,name,tenor,cds_bp,source`. name 은 CRWV/NBIS/ORCL/9984.T. 숫자만 받는다("400bp 초과"는 400 + source 에 설명).

## 8. 데이터 소스 메모 (시행착오)

- **국채 입찰**:
  - FiscalData `auctions_query` 는 수주 늦는다(12-08 기준 최신 10-08).
  - TreasuryDirect `securities/search` 는 HTTP 500.
  - 그래서 `/TA_WS/securities/auctioned?type=Note|Bond&days=120&format=json` 에 브라우저 UA 를 붙여 받고, 신형 필드(`…CompetitiveParAwarded`)는 `_fuzzy` 로 키를 매칭한다.
  - 45일보다 오래된 입찰은 점수에서 뺀다.
- **AI DD**:
  - 고변동 주식이라 절대 DD 는 늘 1σ 근처다 → 자기 과거 백분위로 점수화.
  - yfinance IV 에는 0.125 같은 자리표시값이 섞인다 → bid/ask 중간값으로 BS IV 를 역산한다.
- **Lindy ⚠**: 최대무지 95% 상한은 이력이 짧아 상시 5~10%가 나온다 → 중앙값 기준으로 바꿨다.
- **Fragility FRED**:
  - BCNSDODNS 는 백만 달러, GDP 는 십억 달러라서 `ratio_series` 가 자동으로 ÷1000 한다.
  - REVOLSL 은 백만 달러라 `div` 1000 으로 $B 표시한다.
  - TDSP 는 2005년부터 값이 있다.
  - MVLOAS 는 2024-10 에서 끊겼다(제외).
  - 분기 자료는 분기 시작일 날짜라 Q stale 을 300일로 잡았다.
- **이력 기간 버그(12-10 수정)**: `fetch_fred_observations` 기본 start 가 2020-01-01 이라, GDP 를 쓰는 Buffett·Margin/GDP 백분위가 2020년 이후로만 계산되고 있었다. 긴 이력이 필요한 곳은 반드시 start 를 지정할 것.
- **CAPE**: datasets/s-and-p-500 CSV 에서 1881년~ 이력과 최신월까지 받힌다(12-10 확인). Yale `ie_data.xls`·multpl 은 Actions 에서 막혀 예비 소스로만 남겨 둠.
- **12-10 신규 FRED id**: NCBEILQ027S(비금융기업 주식 시가총액), HNOCEAQ027S·TFAABSHNO(가계 주식·총금융자산; `BOGZ1LM153064105Q` 는 FRED 에서 오류), TLAACBW027SBOG·RALACBW027SBOG(H.8 총자산·잔차, 1973~ 주간), BOGZ1FL664090005Q·BOGZ1FL664190005Q(딜러 자산·부채), NFCILEVERAGE, DFII10(2007~), BOGZ1FL674190005Q(ABS 발행체 부채). FRED 의 EQTA(은행 자본비율)는 중단됨.
- **OFR**: `FPF-ALLQHF_GAV_SUM` ÷ `FPF-ALLQHF_NAV_SUM`, 분기, 2013~, 공표 시차 약 2분기.
- **ETF 날짜**: Yahoo 가 실행 시점에 따라 HYG·LQD·KRE·SPY 의 전일 종가를 빼고 줄 때가 있다(12-10 10:46 실행). 지수(VIX)는 정상. 다음 실행에서 자연 복구되므로 별도 처리 안 함(TW님 결정).

## 9. 최근 실데이터 (2026-12-10 15:16 KST, 개편 후)

- TMRS 19.4 (정상, L1 5.0 / L2 11.0 / L3 3.0 / Div 0.4). Lindy 0.594 경계(최약고리 AI 신용 −0.99σ). IT 관찰 1일째, 게이지 3.6(아래 0.24 > 표면 0.20). 같은 날 07:15 실행은 19.3 — 차이는 SoftBank 장중 가격(AI 신용 4.81 → 4.85점).
- Liquidity: 순유동성 $5.77T 정체(13주 +$6B), 역레포 $1B, TGA $0.96T. 유동성 대비 밸류 갭 2009~ 백분위 W5000 97%, NDX 97%(2003~ 기준 W5000 76%). 회수 신호 2/7(역레포 완충 소진, 실질금리 상승).
- **Fragility F 0.46** (사분면 평온, 경계선 근처) · 🫧 밸류 극단 0.97
  - 밸류 0.97: Buffett 219.7% 100%ile(1960~), CAPE 38.3 89%ile(닷컴이 더 높음), 초과 CAPE 수익률 −0.27%p 99.6%ile, 가계 주식 비중 34.0% 100%ile(1960~ 최고)
  - 시장·금융 레버리지 0.36: Margin/GDP 99%ile, Net Credit 99%ile, 헤지펀드 GAV÷NAV 2.52배 91%ile, 은행 10.5배 51%ile(1년 속도 +1.1σ), 딜러 16.5배 23%ile, NFCI 레버리지 59%ile
  - 부채 잔고 0.29, 가계신용 0.05
- **해석**: 밸류는 역사적 극단이지만, 위험가중치 없이 봐도 은행·딜러 레버리지는 2008년 이전보다 낮다. 레버리지는 Margin·헤지펀드 쪽에 몰려 있다. 그래서 F 는 "극단적 고평가 + 비은행 레버리지" 조합으로 0.46 이다.
- 12-10 산식 변경으로 F 가 0.33 → 0.46 으로 올랐다. Regime 꼬리(60일)에 당분간 이 계단이 보이는데, 시장 변화가 아니다.

## 10. 남은 과제 / 아이디어

- [x] **주택·가계부채·상업용 부동산 보강 (12-10, PR #49~#51 완료)**: 가계부채/GDP·모기지 연체 점수화, CRE·주택자기자본·주택가격임대료 참고 카드, Trepp CMBS 연체율 메모.

- [ ] IT `under_pct_1y` 는 이력 20일(12월 말)부터 표시된다. 그 뒤 단계 기준이 적절한지 점검.
- [ ] Fragility 60일 궤적이 쌓이면(1~2개월 뒤) 사분면 기준 0.5 가 적절한지 점검. 12-10 개편 전후 값이 섞여 있음에 유의.
- [ ] 묶음 가중(30/25/25/20)과 🫧 기준 0.8 은 잠정. 몇 주 운영 후 점검.
- [ ] Liquidity 탭 회수 신호 기준값(QT ±$50억/주, TGA +$1,000억/4주, 역레포 $500억)은 잠정. 몇 주 써 보고 Signal Desk 연결 여부 결정.
- [ ] 헤지펀드 레버리지는 분기·시차 약 2분기. 최신성이 문제되면 OFR 의 레포·베이시스 관련 시리즈를 보강할지 검토.
- [x] CAPE 복구 (12-10, datasets CSV). 이 소스가 끊기면 `fetch_diag.cape` 로 확인.
- [ ] `ai_cds.csv` 는 숫자만 받으므로 "초과" 표기(예: `cds_bp_note` 열)를 추가할지.
- [ ] Oracle 신용등급 하향 여부 모니터링. 필요하면 지표화를 검토.
- [ ] 문서 위치: 설계 논의 Claude Doc https://claude.ai/artifact/EHzjuRtge8dp9zfLEhgJTB (상단 '구현 결과' 절이 요약).

## 11. 데이터가 쌓이고 관리되는 방식 (12-10 TW님께 설명한 내용)

1. **원본 데이터는 앱이 쌓지 않는다.** 매 실행마다 빈 DB 에서 출처(FRED, NY Fed, 재무부, OFR, FINRA, Yahoo)로부터 필요한 기간을 통째로 다시 받는다. 장기 이력(Liquidity 2003~, M2 1960~, Buffett Z.1 1950년대~)은 출처가 보관해 주는 셈이고, 백분위·σ 도 매일 새로 계산한다.
2. **앱이 직접 누적하는 것은 `docs/data/score-history.json` 하나.** 하루 한 줄(같은 날 여러 번 돌리면 마지막 실행이 그날 값), 최대 800일. 총점·L1~L3·Div·IT(게이지·단계·아래)·F·Lindy·지표별 그날 값·등급을 담는다. 전일·7일 전 비교, IT "N일째", 게이지 추이, Regime 60일 궤적이 여기서 나온다. 12-08 부터 쌓이기 시작.
3. **화면 json(signal-desk, liquidity, main, fedop, nyfed, volatility, history 등)은 매 실행 때 덮어쓴다.** 실행마다 커밋되므로 git 이력이 곧 일별 백업이다(`git show <commit>:docs/data/signal-desk.json`).
4. 한계: 출처가 과거 값을 개정하면 화면의 과거 차트도 바뀐다(FRED 개정치). 출처에 이력이 없는 값(AI 바스켓 DD, 입찰 tail, 수동 CDS)은 우리가 쌓은 만큼만 남는다 — 지표별 그날 값은 `score-history.json` 의 `snap` 에 있다.
5. `history.json` 은 Data History 탭 제거(PR #46) 뒤에도 생성을 유지한다(TW님 요청: 쌓인 데이터는 그대로).

## 12. 앱을 확장할 때의 제약과 원칙 (12-10)

- **저장소가 public 이다(Pages 무료).** `docs/data/*.json` 은 누구나 받을 수 있다. 유료 API(FMP·Massive 등) 개인 플랜은 대개 재배포·공개 게시를 금지하므로 원데이터를 json 으로 올리지 않는다. 선택지: 가공값(점수·백분위)만 공개 / 저장소 비공개 전환(GitHub Pro 월 $4, Actions 무료 월 2,000분) / 유료 데이터는 로컬 전용.
- **하루 1회, 서버 없음.** 실시간·장중 시세, 버튼으로 즉시 재계산, 로그인·입력 저장은 안 된다. GitHub 예약(cron) 실행은 실제로 9~13시간씩 밀려서 쓰지 않는다(아침 실행은 Claude 루틴이 맡음). 출처가 이력을 보관하지 않는 데이터는 `score-history.json` 처럼 파일에 직접 쌓아야 한다.
- **출처 접근성.** Actions 는 미국 클라우드 IP 다. Yale·multpl·Investing.com 은 막힌다. 한국 공공 API(국토부 실거래가, 한국부동산원 R-ONE)는 키가 필요하고 해외 IP 에서 되는지 실제 실행으로 확인해야 한다. 미국 부동산(Case-Shiller, 착공, 모기지 연체 등)은 FRED 에 있어 바로 된다.
- **API 키 추가 = repo secret 등록 + 워크플로 `env:` 한 줄.** 클라우드 Claude 세션은 워크플로 파일 push 가 막혀 있으므로 TW님이 직접 넣거나 로컬 Claude Code 로 한다.
- **저장소 크기.** 매 실행 커밋으로 git 이력이 커진다(현재 하루 수백 KB). 종목 수십~수백 개 데이터를 매일 커밋하면 별도 보관처(릴리스 자산, 별도 브랜치 등)를 검토한다.
- **코드 복잡도.** `docs/index.html` 3,949줄, `app.py` 5,879줄이고 app.py 에는 같은 이름의 함수가 두 번 정의된 곳이 많다(나중 정의가 이긴다 — 수정 시 둘 다 확인). 새 영역은 Liquidity 처럼 별도 모듈(`xxx.py` → `docs/data/xxx.json`) + 탭 하나로 붙인다.
- **원칙**: 새 자산시장은 관찰용 탭으로 먼저 → 몇 주 써 본 뒤 점수 연결 여부 결정 → ADR. 공공·무료 원출처 우선. 개별 기업 정보는 앱 목적(시장 전체 사전 감지)과 결이 달라 별도 페이지/앱이 깔끔하다.

## 13. 외부 데이터 서비스 검토 (12-10, 결정: 지금은 도입하지 않음)

- **InvestingPro**: 종목 선별용 완제품 뷰어(Fair Value, 재무건전성, ProPicks). 공식 API 없음, Investing.com 수집은 Actions 에서 반복 실패 → 앱 연동 대상 아님. ProPicks 는 매수 추천 성격이라 원칙(행동 뉘앙스 배제)과도 다르다. 개별 기업을 깊게 볼 때 TW님 개인 도구로만 고려.
- **Massive(구 Polygon)**: 쓴다면 1순위. 목적은 새 지표가 아니라 **Yahoo(yfinance) 대체로 데이터 안정성 확보**(ETF 종가 누락, 옵션 IV 자리표시값 문제). 옵션 플랜 $29~ 에 공식 IV·그릭스 → AI 바스켓 풋 IV 강화.
- **FMP**: AI 바스켓 재무 체력(부채·이자보상배율·FCF) 참고 카드(cap 0) 용도. Premium($69/월, 연납 약 $49)은 미국·영국·캐나다만 → SoftBank 는 Ultimate($139/월, 연납 약 $99) 필요. 저가 API 의 Forward EPS 컨센서스는 정확도가 낮아 밸류 교차 확인은 FactSet 무료 주간 리포트가 낫다.
- Alpha Vantage 는 FRED 와 중복, 기관 피드(FactSet·Bloomberg 등)는 비용 대비 의미 없음.
- **재검토 조건**: Yahoo 결측·오류가 잦아져 점수가 흔들릴 때(`fetch_diag.yf_close` 로 확인) → Massive 한 달 시험. TW님이 개별 기업을 직접 깊게 보거나 매매할 때 → FMP.
