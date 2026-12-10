# Claude Code 작업 지시: 주택·가계부채·상업용 부동산 보강 (2026-12-10 합의)

> 저장소: afracsis/Financial-Tracker-Alert
> 시작 전에 `CLAUDE.md`, `docs/HANDOFF.md`, `docs/decisions/2026-12-10-fragility-regroup-financial-leverage.md` 를 먼저 읽을 것.
> 대화는 "TW님" 호칭과 존댓말로 한다. 작은 PR 로 나누고, UI 는 미리보기 스크린샷을 먼저 보여드린다.

## 배경

- 현재 Fragility 에는 주택 관련 항목이 없다. 가계 원리금상환비율(TDSP) 안에 모기지 상환액이 섞여 있는 정도다.
- 처음 합의한 "부채 잔고(민간·기업·정부)" 에서 **가계부채가 빠져 있다.** 지금은 연방부채, 기업부채, DSR 뿐이다.
- 모기지는 가계부채의 약 70% 이므로 빈칸을 메운다.
- 상업용 부동산(CRE) 은 은행 데이터로 자동 수집한다. Trepp CMBS 연체율은 유료 시계열이므로 **점수에 넣지 않고** 카드에 참고 메모로만 붙인다.

## 원칙 (TW님)

- 불안정한 데이터는 점수에 넣지 않는다.
- 결과값(주가 낙폭)은 점수에 넣지 않는다.
- 행동(매수·매도) 뉘앙스의 라벨은 쓰지 않는다.
- 새 지표나 산식 변경은 `docs/decisions/` 에 ADR 로 남긴다.

---

## PR A. Fragility 점수 항목 추가 (`fragility.py`)

`FRAG_SPEC` 에 두 항목을 추가한다.

| key | 이름 | group | src | unit | dir | mode | chg | freq |
|---|---|---|---|---|---|---|---|---|
| `mortgage_delinq` | 모기지 연체율 (은행, 단독주택) | 가계신용 | `("fred", "DRSFRMACBS")` | % | 1 | level+speed | pp | Q |
| `hh_debt_gdp` | 가계부채 / GDP | 부채 잔고 | `("ratio", "CMDEBT", "GDP", 100.0)` | % | 1 | level+speed | pp | Q |

메모
- `DRSFRMACBS`: 분기, 1991~, 2026년 3분기 1.81%. 은행 보유분만 집계하며 GSE·MBS 로 넘어간 대출은 빠진다. 카드 설명에 이 한계를 한 줄 적는다.
- `CMDEBT`: 가계·비영리 부채(Z.1). `ratio_series` 가 분자 중앙값이 1000 을 넘으면 자동으로 ÷1000 하므로 단위를 확인한다. `GDP` 는 `start="1947-01-01"` 로 받고 있다.
- 묶음 가중(밸류 30 / 시장·금융 레버리지 25 / 부채 잔고 25 / 가계신용 20)은 그대로 둔다.
- `docs/index.html` 의 `IND_SOURCE` 에 두 항목의 출처 설명을 추가한다.

## PR B. 참고 카드 추가 (점수 미반영, group `"참고"`)

`"참고"` 묶음은 F 에 들어가지 않고 극단·가속 목록에서도 빠진다(기존 `abs_liab` 와 같은 방식).

| key | 이름 | src | unit | dir | freq | 메모 |
|---|---|---|---|---|---|---|
| `home_equity_share` | 주택 자기자본 비율 | `("ratio", "OEHRENWBSHNO", <가계 부동산 시가 id>, 100.0)` | % | −1 | Q | 낮을수록 위험. 2006~2011 년에 급락했던 완충 지표. 분모 id 는 Z.1 가계 부동산 시가(`BOGZ1FL155035015Q` 로 추정) — FRED 에서 확인할 것 |
| `price_rent` | 주택가격 / 임대료 | `("ratio", "CSUSHPISA", "CUSR0000SEHA", 1.0)` | 배 | 1 | M | Case-Shiller 전국 ÷ CPI 주거 임대료. 수준만 봄(mode `level`) |
| `cre_delinq` | 상업용 부동산 대출 연체율 (은행) | `("fred", "DRCRELEXFACBS")` | % | 1 | Q | 2026년 3분기 1.48%. Trepp 메모가 이 카드에 붙는다(PR C) |

몇 주 지켜본 뒤 점수 연결 여부를 TW님과 정한다.

## PR C. Trepp CMBS 연체율 메모 (은행 CRE 카드에 표시)

목적: 은행 CRE 연체율은 만기 연장으로 부실이 덜 드러난다(2026년 3분기 1.48%). CMBS 는 같은 시기 7%대다. 이 차이를 카드에서 함께 보이게 한다.

1. **수집 시점**
   - 별도 예약을 잡지 않는다. 매일 07:15 Actions 실행(`scripts/generate_snapshot.py`) 때 함께 확인한다.
   - Trepp 은 매달 초 영업일 며칠 안에 TreppTalk 블로그에 월간 "CMBS Delinquency Report" 를 올린다. 실제 URL 은 확인할 것.
   - 새 기준월이면 받고, 이미 받은 달이면 건너뛴다.
2. **받는 값**
   - 기준월
   - 전체 연체율
   - 오피스 연체율, 임대주택(multifamily) 연체율
   - 글 URL
   - 숫자는 본문에서 정규식으로 읽는다.
3. **저장**
   - `docs/data/trepp-cmbs.json` 에 월별로 한 줄씩 누적한다. 예: `[{"month":"2026-11","overall":7.73,"office":11.87,"multifamily":8.25,"url":"…","fetched":"2026-12-02"}]`
   - Actions 는 매일 빈 DB 로 시작하고 `docs/data/` 만 커밋하므로 반드시 이 경로의 파일에 쌓는다.
   - 수집에 실패하면 기존 파일을 그대로 둔다.
4. **표시**
   - `cre_delinq` 카드 아래에 메모를 붙인다. 예: "Trepp CMBS 연체율 7.73% (2026-11 기준, 오피스 11.87%) · 기사"
   - 다음 달 값이 들어오면 화면은 최신 값으로 덮어쓴다.
   - 기준월이 45 일보다 오래되면 회색으로 "갱신 지연" 을 붙인다.
5. **진단**: `signal-desk.json` 의 `fetch_diag.trepp` 에 HTTP 상태, 찾은 기준월, 파싱 성공 여부를 남긴다.
6. **Actions(미국 클라우드 IP) 에서 Trepp 이 막히면** 자동 수집을 빼고 대안 중 하나로 간다. TW님과 상의한다.
   - 대안 1: Claude 예약 작업이 매달 초 기사를 찾아 `docs/data/trepp-cmbs.json` 에 한 줄을 넣는 작은 PR 을 올리고, TW님이 머지한다.
   - 대안 2: `data/manual/` CSV 수동 입력(지금의 `ai_cds.csv` 방식).
   - 참고: 2026-11 값은 CRE Daily 가 2026-12-02 에 Trepp 수치를 기사로 냈다.

## (나중에, 필요하면) 🏠 부동산 관찰 탭

- 점수와 무관한 관찰 탭이다. Liquidity 탭처럼 `realestate.py` → `docs/data/realestate.json` + 탭 하나로 만든다.
- 후보 지표: 주택 착공 `HOUST`, 허가 `PERMIT`, 30년 모기지 금리 `MORTGAGE30US`, 신규주택 재고 개월수 `MSACSR`, Case-Shiller 추이, CRE 가격(BIS).
- 이번 작업 범위는 아니다. TW님이 원하실 때 진행한다.

---

## 검증

1. 브랜치를 올리고 TW님께 Actions 탭에서 해당 브랜치로 **Run workflow** 를 요청드린다.
2. 브랜치에 커밋된 `docs/data/signal-desk.json` 에서 확인한다.
   - `fetch_diag.fragility_fred`: 새 FRED id 별 건수, 첫·마지막 날짜
   - Fragility 항목 값과 백분위
   - F 변화
   - `fetch_diag.trepp`
3. 예상: 모기지 연체가 낮은 편이라 F 는 크게 오르지 않을 것이다. 가계부채/GDP 는 2008 년 정점보다 낮다.
4. 미리보기 스크린샷을 TW님께 보여드린 뒤 머지한다.

## 문서

- ADR: `docs/decisions/2026-12-1x-fragility-housing.md`
  - 추가 항목과 이유(가계부채 빈칸, 모기지 비중)
  - 은행 데이터의 한계
  - Trepp 을 점수에서 뺀 이유
- `docs/HANDOFF.md`: PR 표, 코드 지도, 데이터 소스 메모, 남은 과제를 갱신한다.

## 참고 링크

- https://fred.stlouisfed.org/series/DRSFRMACBS
- https://fred.stlouisfed.org/series/DRCRELEXFACBS
- https://fred.stlouisfed.org/series/OEHRENWBSHNO
- https://www.credaily.com/briefs/cmbs-delinquency-rate-falls-14-bps-to-7-73-in-november/ (Trepp 2026-11: 전체 7.73%, 오피스 11.87%, 임대주택 8.25%)
