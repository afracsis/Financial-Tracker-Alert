# Financial Tracker — 작업 인수인계 (2026-12-08 ~ 12-09)

> 목적: 다음에 Claude Code 로 이 저장소 작업을 이어갈 때 맥락을 바로 잡기 위한 문서.
> 점수 산식·지표·임계값의 **기준 문서**는 [`docs/decisions/2026-12-08-tmrs-v2-redesign.md`](decisions/2026-12-08-tmrs-v2-redesign.md) 입니다.
> 이 문서는 그 ADR 에 없는 **진행 경위, TW님의 판단 원칙, 운영·검증 방식, 남은 과제**를 담습니다.

---

## 1. 한 줄 요약

"부채 지표를 추가하고 싶다"에서 시작해 TMRS · Lindy Distance · Inverse Turkey 세 축을 다시 설계하고 Fragility 축을 새로 만들었습니다(PR #27~#34). 이후 화면을 정리했습니다(PR #35~#37). 모두 main 에 머지되어 매일 07:15 KST 스냅샷에 반영됩니다.

## 2. 운영 환경 (중요)

- **Replit 은 쓰지 않음.** GitHub Pages(`docs/`) + GitHub Actions(`.github/workflows/update-dashboard.yml`).
- Actions: 매일 07:15 KST cron + `workflow_dispatch`. **push/머지로는 돌지 않음.**
  - `scripts/generate_snapshot.py` 가 **빈 SQLite DB** 에서 시작해 `initial_load()` → `_startup_full_refresh()` → Flask 테스트 클라이언트로 `docs/data/*.json` 생성 후 커밋.
  - 그래서 수동 입력 테이블이나 DB 누적 이력에 의존하는 로직은 Actions 에서 작동하지 않음. 누적이 필요하면 `docs/data/score-history.json`(최대 800일)에 쌓는다.
- **텔레그램 알람은 쓰지 않음.** TW님이 매일 아침 대시보드를 직접 확인. 워크플로에 텔레그램 시크릿도 없음.
- 시크릿: `FRED_API_KEY` 만 (repo secret).
- PR 마다 Vercel 프리뷰가 자동 생성됨(정적 미리보기, 데이터는 브랜치의 docs/data).
- **반영 시점**:
  - 화면 코드(`docs/index.html`)는 머지 후 1~2분 뒤 Pages 에 반영된다.
  - 데이터(json)는 Actions 가 다시 돌아야 바뀐다. 다음 07:15 실행을 기다리거나 Actions 탭에서 main 으로 Run workflow 를 누른다.

## 3. 작업 방식 (TW님과 합의)

- 코드 변경은 **TW님 합의 후**. 작은 PR 단위로 올리고 TW님이 머지.
- 실데이터 검증: 브랜치를 올린 뒤 **TW님이 Actions 탭에서 해당 브랜치를 골라 Run workflow** → 브랜치에 커밋된 `docs/data/signal-desk.json` 을 읽어 확인.
  - 클라우드 Claude 세션은 workflow_dispatch(403)·워크플로 파일 수정 push 가 막혀 있었고, 샌드박스에서 FRED 등 외부 API 접속도 불가했다.
  - 로컬 Claude Code 라면 `FRED_API_KEY` 를 넣고 `python scripts/generate_snapshot.py` 로 직접 검증할 수 있다.
- 수집 진단: `signal-desk.json` 의 `fetch_diag`.
  - `auctions`: 소스별 입찰 건수·최신일
  - `fragility_fred`: FRED 시리즈별 건수, 첫·마지막 날짜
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

## 5. 네 축 읽는 법 (TW님 정리 + 보완, 12-09 합의)

| 축 | 읽는 법 | 함께 볼 것 |
|---|---|---|
| TMRS | 높을수록 스트레스 (20/40/60) | 합계보다 **어느 레이어**에서 나오는지. L1 이면 깊은 신호 |
| Lindy | 작을수록 장벽에 가까움 (0.50/0.25/0.10) | **최약고리**. 하나라도 0.25 이하면 등급 하향. ⚠ = 20일 내 도달확률 > 5% |
| Inverse Turkey | 아래 > 표면이면 경계 | 관찰: 아래 ≥ 0.20 이고 아래 > 표면. **N일째**가 길수록 무게 |
| Fragility | 사분면 위치 + 60일 꼬리 | 꼬리가 **위로** 가는지. F 는 IT 승수(0.75+0.5F)로 다른 신호를 증폭 |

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
- `fragility.py`: 순수 계산. `GROUP_WEIGHTS`, `FRAG_SPEC`, `FRED_IDS`, `score_series`(수준 30년 백분위 + 속도 10년 z), `gap_series`(단측 HP λ=400k), `compute_fragility`.
- `scripts/generate_snapshot.py`: json 생성.
  - `score-history.json` 누적 필드: total, l1~l3, div, it_gauge, it_stage, it_under, frag, lds, snap.
  - IT 보강: days_in_stage, under_pct_1y, history. Regime 보강: trail 60일.
- `docs/index.html`: 대시보드. `loadSignalDesk`, `renderIndicatorStatus`, `buildIndicatorCard`, `IND_SOURCE`, `updateRegimeMap`.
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
- **CAPE**: Actions 환경에서 수집되지 않는다. 자동 제외 상태.

## 9. 최근 실데이터 (2026-12-09 07:15 KST)

- TMRS 20.5 (주의): L1 4.4/45, L2 11.8/30, L3 4.3/15, Div 0. 커버리지 20/20.
- Lindy 0.584, 최약고리 때문에 경계. σ거리: AI 신용 −1.04σ(장벽 아래), CP 1.46σ⚠, CCC 1.77σ⚠, HYG DD20 2.59σ, Single-B 4.50σ, HY 8.63σ.
- IT 없음: 아래 0.25, 표면 0.28. F 0.33, 승수 ×0.92.
- Fragility F 0.33: 레버리지 0.57, 밸류 0.45, 부채 잔고 0.24, 가계신용 0.05. 사분면 '평온'.
  - 극단(90%ile↑): Net Credit 99, Margin/GDP 96, 연방부채/GDP 94, 이자비용/세수 91, Buffett 91.
- **해석(12-09)**: 신용 최하단(AI·CCC)에만 균열이 있고 위로는 번지지 않은 상태.
  - 계단형 σ거리: AI < CCC < Single-B < HY.
  - 볼 순서: AI DD → CCC(1,500bp) → Single-B(σ거리 2대 진입 여부) → HY.
  - Oracle CDS 400bp+ 는 BBB 인데 HY 수준 가격이라는 뜻이다. 강등되면 $1,250억 fallen angel 이 HY 로 넘어오는 직접 통로가 된다.

## 10. 남은 과제 / 아이디어

- [ ] IT `under_pct_1y` 는 이력 20일(12월 말)부터 표시된다. 그 뒤 단계 기준이 적절한지 점검.
- [ ] Fragility 60일 궤적이 쌓이면(1~2개월 뒤) 사분면 기준 0.5 가 적절한지 점검.
- [ ] CAPE 안정 수집 경로를 찾을지, 계속 제외할지.
- [ ] `ai_cds.csv` 는 숫자만 받으므로 "초과" 표기(예: `cds_bp_note` 열)를 추가할지.
- [ ] Oracle 신용등급 하향 여부 모니터링. 필요하면 지표화를 검토.
- [ ] 문서 위치: 설계 논의 Claude Doc https://claude.ai/artifact/EHzjuRtge8dp9zfLEhgJTB (상단 '구현 결과' 절이 요약).
