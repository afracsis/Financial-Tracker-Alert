# ADR: TMRS v2 — 세 축 재설계 + Fragility 축 (PR #27 ~ #33)

**날짜**: 2026-12-08
**상태**: 승인됨 · 구현 완료
**대체**: Stage 1 ~ 3.7 의 TMRS v1 산식, LDS v1, Inverse Turkey v1, Fragility Regime Map(밸류 합성 Y축)
**설계 문서**: Claude Doc "TMRS 점검 · 확정 설계안" (TW님 공유본)

---

## 1. 배경

v1 점검에서 확인된 문제:

- Actions 스냅샷은 매일 빈 DB 에서 시작 → 수동 입력(AA CP)·이력 기반 지표가 작동하지 않음.
- RRP·Discount Window·SOFR−EFFR 기준이 구조적으로 상시 점수를 냄.
- 밸류·레버리지(느린 지표)가 L3(시장 반응)에 섞여 Inverse Turkey 가 사실상 발동 불가.
- LDS 는 (장벽−현재)/장벽 이라 평상시 상한이 ~0.55, HYG 일간이 합성치를 지배.
- 운영 체제가 Replit → GitHub Pages(docs/) + Actions 일 1회(07:15 KST) 로 바뀜. 텔레그램 알람은 쓰지 않음(TW님이 매일 아침 직접 확인).

## 2. 설계 원칙

1. 시장 깊은 곳(자금 배관 → 신용)의 이상을 **사전**에 포착. 주가 낙폭 같은 결과값은 넣지 않는다.
2. 불안정한 데이터는 욕심내지 않는다. 결측·오래된 지표는 점수에서 빼고 화면에 표시.
3. 빠른 스트레스(TMRS)와 느린 취약성(Fragility)을 분리.
4. 숫자 옆에 해석 메모(입찰 결과, 변화율 등)를 붙인다.

## 3. TMRS v2 (PR #27, #28, #29/#30)

- 지표 점수 s = 정상 경계 0 → 위기 경계 1 선형 연속 점수.
- 레이어 점수 = 가중치 × Σ(cap·s) ÷ Σ(유효 지표 cap) → 결측이 있어도 100점 만점 유지.
- 가중치: L1 자금·금리 배관 45 / L2 신용 30 / L3 시장 반응 15 / Divergence 10.
- 등급: 20 미만 정상, 40 주의, 60 스트레스, 그 이상 위기.
- 신선도: 일간 7일, 주간 14일, 월간 100일, 분기 300일 초과 시 제외.

| 레이어 | 지표 (cap) | 정상 → 위기 |
|---|---|---|
| L1 | SOFR−IORB (6) | 0 → 15bp |
| L1 | CP 스프레드 A2/P2−AA (6) | 20 → 50bp (AA 는 FRED 자동) |
| L1 | SRF + DW 주간 증가 (5) | 0.5 → 20 $B |
| L1 | MOVE (5) | 80 → 150 |
| L1 | TGA 주간 증가 (3, 주간 평균 WTREGEN 기준. 증가=지준 흡수만 점수, 감소는 0. 2026-12-28 표현 정정) | 30 → 150 $B |
| L1 | SOFR 90일 평균 괴리 (0, 참고. 2026-12-28까지 3) | 5 → 30bp |
| L1 | 국채 입찰 수요 (4) | 만기별 max(응찰률 하락 0→15%, 딜러 낙찰 +0→10%p), 45일 이내 입찰만 |
| L1 | 10Y 텀프리미엄 (4) | max(수준 1→2%, 20일 변화 +0.10→+0.40%p) |
| L2 | Single-B OAS (6) | 350 → 600bp |
| L2 | CCC OAS (5) | 900 → 1,500bp |
| L2 | AI 신용 바스켓 (5) | 아래 4절 |
| L2 | HY OAS (4) | 3.0 → 5.5% |
| L2 | HYG 20일 낙폭 (4) | −1 → −5% |
| L2 | IG OAS (3) | 100 → 180bp |
| L2 | LQD 일간 (2) | −0.5 → −2.0% |
| L3 | VIX (4) | 20 → 35 |
| L3 | VIX ÷ VIX3M (4) | 0.90 → 1.10 |
| L3 | VVIX (3) | 90 → 140 |
| L3 | SKEW (3 → 0, 2026-12-29 v2.3 참고로 전환) | 130 → 160 |
| L3 | KRE ÷ SPY 20일 (3) | −3 → −15% |

참고(cap 0): RRP, HYG 일간, MOVE/VIX, SOFR 90일 평균 괴리(2026-12-28), SKEW(2026-12-29, `2026-12-29-skew-cap0.md`).
제외: Korea CDS, JPY 베이시스(수집 반복 실패), ERP, 주가 낙폭, Put/Call.

## 4. AI 신용 바스켓 (PR #29, #30)

대상: CoreWeave, Nebius, SoftBank Group, Oracle. 유료 CDS 대신 무료 대용.

- **Merton 부도거리(DD)**: Bharath-Shumway 단순형. 부채점 F = 단기부채 + ½ 장기부채, μ = 4%.
- **점수는 자기 과거 2년 DD 백분위로** 매긴다(50%ile → 0, 5%ile → 1, 비중 70%). 절대 DD 는 고변동 AI 주식에서 상시 1σ 근처라 쓸 수 없었다.
- **OTM 풋 IV ÷ 실현변동성** 1.0 → 1.6 (비중 30%). yfinance 가 주는 IV 는 자리표시값(0.125)이 섞여 호가 중간값으로 Black-Scholes IV 를 직접 계산.
- 바스켓 s = ½ 최댓값 + ½ 평균. 표시값은 최저 DD.
- 수동 CDS 비교칸: `data/manual/ai_cds.csv` (점수 미반영).

## 5. 국채 입찰 (PR #28, #30)

- 소스: Treasury FiscalData `auctions_query` + TreasuryDirect `/TA_WS/securities/auctioned` 병합.
  FiscalData 는 공표가 수주 늦고, TreasuryDirect `search` 는 HTTP 500 이라 `auctioned` 신형 스키마(…CompetitiveParAwarded) 를 파싱.
- 입찰마다 만기, 응찰률, 딜러 비중, 직전 같은 만기 대비 변화를 메모로 표시.

## 6. Lindy Distance v2 (PR #31)

- σ거리 d = (장벽 − 현재) ÷ (σ × √20). σ = max(최근 20일 일간변화 σ, 장기 롤링 σ 중앙값).
- 지표 LDS = min(d / 4, 1). 등급 0.50 / 0.25 / 0.10 공통.
- 합성 = 가중 평균. 어느 지표든 0.25 이하이면 한 단계 하향(최약고리).

| 지표 | 장벽 | 가중 |
|---|---|---|
| Single-B OAS | 600bp | 6 |
| CP 스프레드 | 50bp | 6 |
| CCC OAS | 1,500bp | 5 |
| HY OAS | 7.0% | 4 |
| AI 신용 | 각 사 자기 과거 2년 하위 5% DD | 4 |
| HYG 20일 낙폭 | −5% | 3 |

- 20일 내 장벽 도달 확률 3종: 정규 2(1−Φ(d)), 팻테일 t(3) 단위분산, 최대무지 Beta(m+1, n−m) 중앙값·95% 상한(겹치지 않는 20일 창).
- ⚠ 표시: max(정규, t3, 최대무지 **중앙값**) > 5%. 설계안은 95% 상한이었으나 이력이 짧아 상한이 상시 5~10% 라 중앙값으로 변경.
- v1 의 텔레그램 Lindy 붕괴 알람 제거.

## 7. Inverse Turkey v2 (PR #32)

- 아래 U = (L1 심각도 + L2 심각도) / 2, 표면 S = L3 심각도 (0~1).
- 게이지 = max(0, U − S) × (0.75 + 0.5F) × 100. F 는 Fragility(8절).
- 단계: 관찰 U ≥ 0.20 / 경계 U ≥ 0.30 & S ≤ 0.35 / 감지 U ≥ 0.40 & S ≤ 0.25. 모든 단계에 U > S 필요(2026-12-28 감사 A3, 이전엔 관찰에만 있었음). F ≥ 0.70 이면 한 단계 상향. 레이어 커버리지 미달이면 "판정 보류".
- Divergence(10점) = 게이지 ÷ 10 (같은 정보를 한 곳에서만 계산).
- 화면: 게이지, 단계, N일째, 아래·표면 막대, 아래를 끌어올리는 상위 3개, 아래 점수의 1년 백분위(이력 20일 이상부터).
- 이력: `docs/data/score-history.json` 에 일별 누적(it_gauge, it_stage, it_under, frag).

## 8. Fragility 축 (PR #33)

TMRS 합계에는 더하지 않는다. IT 승수와 Regime Map Y축에만 쓴다.

- 지표 점수 s = ½ 수준(30년 백분위 50%ile → 0, 95%ile → 1) + ½ 속도(1년 변화가 10년 분포 대비 0σ → 0, 2σ → 1).
- 금액 지표(리볼빙)·신차판매·중고차 CPI 는 속도만. 비율 지표의 변화는 %p, 금액은 %.
- 민간 신용/GDP 갭(BIS QUSPAM770A): 단측 HP 필터(λ = 400,000), +2%p → 0, +10%p → 1.
- F = Σ 묶음 가중 × 묶음 평균 ÷ Σ 유효 묶음 가중.

| 묶음 (가중) | 지표 |
|---|---|
| 밸류 (30) | Buffett Indicator, Shiller CAPE(수집될 때만) |
| 레버리지 (20) | Margin Debt / GDP, Net Credit Ratio |
| 부채 잔고 (30) | 연방부채/GDP (GFDEGDQ188S), 연방 이자비용/세수 (A091RC1Q027SBEA ÷ W006RC1Q027SBEA), 비금융기업 부채/GDP (BCNSDODNS ÷ GDP), 가계 DSR (TDSP), 신용/GDP 갭 |
| 가계신용 (20) | 카드 연체율 (DRCCLACBS), 카드 상각률 (CORCCACBS), 리볼빙 (REVOLSL), 신차판매 (TOTALSA), CPI 중고차 (CUSR0000SETA02) |

- 조합 신호: 카드 연체 1년 상승 + 중고차 가격 1년 하락이 동시에 나오면 표시.
- 카드마다 직전·3개월·1년 대비 변화 메모.
- 제외: MVLOAS(2024-10 이후 공표 중단), Manheim, NY Fed HHDC, Fitch 서브프라임 오토(수동 입력), ERP.
- FRED 시리즈는 `fred_series` 공용 테이블에 저장, 비어 있으면 1960년부터 전체 이력 수집.
- **Regime Map**: X = L1 ÷ 45, Y = F, 0.5 기준 사분면. F 가 없으면 기존 밸류 합성으로 폴백.

## 9. 운영

- GitHub Actions(매일 07:15 KST, `scripts/generate_snapshot.py`) → `docs/data/*.json` → GitHub Pages.
- 수집 진단은 `signal-desk.json` 의 `fetch_diag`(입찰 소스별 건수, Fragility FRED 시리즈별 건수·최신일).
- 브랜치 검증은 Actions 탭에서 브랜치를 골라 Run workflow.

## 10. 첫 실데이터 (2026-12-08 17:26 KST)

- TMRS 21.3 (주의) · L1 4.47 / L2 11.43 / L3 5.37. CCC OAS 1,358bp, AI 바스켓 4사 모두 DD 하위 0~3%ile.
- LDS 0.60, AI 바스켓이 장벽 아래라 최약고리 하향. IT 없음 (U 0.24, S 0.36).
- Fragility F 0.33: 레버리지 0.57, 밸류 0.45, 부채 잔고 0.24, 가계신용 0.05. Regime: Strong Long.
