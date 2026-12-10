# ADR: Fragility 주택·가계부채 지표 추가 (2026-12-10)

선행: `2026-12-10-fragility-regroup-financial-leverage.md`

## 배경

Fragility 개편(PR #42) 후 부채 잔고 묶음에 가계부채가 없었다. 현재 `tdsp`(가계 DSR)는 모기지 상환액을 포함하지만, 가계부채 총량과 모기지 연체 현황은 별도 지표가 필요하다. 가계부채는 미국 민간 부채의 큰 축(모기지 약 70%)이므로 "부채 잔고 묶음"의 빈칸을 메운다.

## 결정 (TW님 합의)

### Fragility 점수 항목 추가 (group 별 점수에 반영)

| key | 이름 | group | 출처 | 방향 | mode | 비고 |
|---|---|---|---|---|---|---|
| `hh_debt_gdp` | 가계부채 / GDP | 부채 잔고 | FRED CMDEBT ÷ GDP | ↑ 위험 | level+speed | CMDEBT·GDP 모두 $B 단위. 비율 ~70%대 |
| `mortgage_delinq` | 모기지 연체율 (은행, 단독주택) | 가계신용 | FRED DRSFRMACBS | ↑ 위험 | level+speed | 1991 Q1~, 분기. 2026 Q3 1.81% |

### 묶음 가중

변경 없음(밸류 30 / 시장·금융 레버리지 25 / 부채 잔고 25 / 가계신용 20).

## 한계 및 주의

- **DRSFRMACBS (모기지 연체율)** 는 은행 보유 단독주택 대출만 집계. GSE(패니메이·프레디맥)·MBS로 넘어간 대출은 포함되지 않는다. 화면 출처 설명에 이 한계를 한 줄 표시.
- **CMDEBT** 는 가계·비영리법인 합산. FRED 단위 $B이며, GDP 도 $B이므로 `ratio_series` 자동 ÷1000 미발동(비율 ~70%, 중앙값 < 1000).
- 두 시리즈 모두 `refresh_fragility_fred()`가 `start="1960-01-01"` 로 일괄 수집. 별도 start 지정 불필요.

## 검증

Actions 실행 후 `fetch_diag.fragility_fred` 에서 확인:
- `DRSFRMACBS`: 첫 날짜 1991-01-01 근처, 건수 100개 이상
- `CMDEBT`: 첫 날짜 1952~1960년대, 건수 200개 이상
- Fragility F 소폭 변화 예상 (모기지 연체 현재 낮은 수준)
