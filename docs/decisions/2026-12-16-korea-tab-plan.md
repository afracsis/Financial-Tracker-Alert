# 2026-12-16 · 🇰🇷 한국 탭 계획과 1단계(데이터 점검)

## 결정 (TW님, 2026-12-16)
- 한국 탭은 **관찰 전용 별도 탭**이다. TMRS·Fragility 점수에는 넣지 않는다.
- 게이지 셋 모두 만든다: 주식 과열 · 부동산 과열 · 부채 취약성. 데이터 점검은 **부채부터** 하나씩.
- 부동산은 **전국과 서울을 따로** 본다(게이지 두 개). 서울은 거품이 먼저 생기는 곳, 전국은 가계부채 위험과 연결.
- 점수 기준(수준 백분위 50→95 · 속도 0→2σ 반반, 0.5 주의 / 0.7 과열)은 **바로 확정하지 않는다**. 3단계에서 2007·2021 고점은 높게, 2008~09·2022~23 저점은 낮게 나오는지 확인한 뒤 확정한다.
- API 키(ECOS·R-ONE·KOSIS·data.go.kr)는 TW님이 발급한다. 그 전까지는 키 없이 되는 출처(FRED의 BIS·IMF·OECD 한국 시리즈, Yahoo, pykrx)부터 점검하고, 키가 들어오면 같은 점검을 다시 돌려 실제 데이터를 확인한다.

## 단계
1. **데이터 점검 (이 PR)**: `korea.py` → `docs/data/korea-diag.json`. 시리즈마다 상태·관측 수·첫/마지막 날짜·이력 연수·최신값. 화면과 점수 없음.
2. 관찰 탭: 차트와 카드만.
3. 게이지 점수화 + Korea Regime 지도(X=과열, Y=부채), 위 검증 후 기준 확정.

## 키 연결 방법 (발급 후)
1. 저장소 Settings → Secrets and variables → Actions 에 추가: `ECOS_API_KEY`, `REB_API_KEY`, `KOSIS_API_KEY`, `DATA_GO_KR_KEY`.
2. `.github/workflows` 의 `Generate data snapshot` 단계 `env:` 에 각각 한 줄씩 추가 (예: `ECOS_API_KEY: ${{ secrets.ECOS_API_KEY }}`).
3. Run workflow 후 `korea-diag.json` 의 `sources.*.status` 가 `key_set`, 각 시리즈 `status` 가 `ok`/`reachable` 인지 확인.

키가 없으면 해당 출처는 `no_key` 로 건너뛴다. 응답 본문·오류 문구에 키가 섞이면 `***` 로 가려 공개 저장소에 키가 올라가지 않게 한다.

## 미확인
- `unverified` 표시 시리즈 ID(FRED 일부, ECOS 통계표 코드)는 첫 실행 결과로 확인 후 고친다.
- pykrx(KRX)는 Actions(미국 IP)와 KRX 로그인 정책에 막힐 수 있다. 막히면 KOSPI 시총은 다른 출처(ECOS 증시 통계 등)로 대체를 검토한다.
