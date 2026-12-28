# 2026-12-28 탭 간 표시 정리 (감사 PR 4/6)

외부 감사 B1·B2·B3·B7~B11 반영. 점수 산식은 바꾸지 않는다(score_version 그대로). 화면 표시와 해석 문구만 Signal Desk 기준에 맞춘다.

| 항목 | 이전 | 이후 |
|---|---|---|
| B1 MOVE/VIX | Signal Desk·Volatility 탭이 서로 다른 날짜의 VIX로 나눔(5.58 vs 5.28) | `move_vix_same_day()`: 두 지수가 모두 있는 날짜끼리. 두 탭이 같은 함수 사용, 카드에 기준일 표시 |
| B2 Discount Window | 잔액이 0이 아니면 "긴급 차입 발생!" | Signal Desk `srf_dw`와 같은 주간 증가폭 기준(0.5 / 5 / 20 $B) |
| B3 CP 스프레드 | Credit 탭 30/50bp, Signal Desk 20/35/50bp | `CP_SPREAD_TH = [20,35,50]` 하나로 |
| B3 SOFR−EFFR | NY Fed 탭에서 0/3/8bp 등급 | 참고 표시만(판정은 SOFR−IORB). SOFR 90일 평균 괴리 카드도 등급 제거 |
| B7 전일 대비 | 금리의 상대 변화율 %(HY −0.84%) | bp(−3bp) |
| B8 Net Credit 출처 | "Fed H.8 주간" | FINRA 마진 통계, 월간 |
| B9 Fragility 카드 임계표 | 값 구간(Margin/GDP >3.8% 위기)인데 등급은 Fragility 점수 | 임계표도 Fragility 점수 구간(0.25/0.50/0.75) |
| B10 옛 문구 | Credit 탭 배점 7/4/3pt, 텔레그램 알람, "매일 7:00 / 22:00" | 현재 cap, 알람 없음, "매일 아침 07:15 KST 무렵" |
| B11 해석 문구 | "Layer 2"라면서 Layer 1 지표 나열, 행동 권고 문구 | 우세 레이어 지표만 점수 순, 행동 권고 문구 삭제 |
| 한국 서베이 참고 고점 | 문구 직접 기입 | 데이터에서 계산(이력 최고 · 최근 5년 최고) |
