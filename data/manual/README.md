# 수동 입력 데이터

## ai_cds.csv — AI 기업 CDS (점수 미반영, 비교용)

기사에서 확인한 CDS 수치를 한 줄씩 추가합니다. 대시보드의 "AI 신용 바스켓" 카드에서
주가 기반 부도거리(Merton DD) 옆에 나란히 표시됩니다. TMRS 점수에는 들어가지 않습니다.

| 열 | 예 | 설명 |
|---|---|---|
| date | 2026-11-20 | 기사에 나온 CDS 기준일 |
| name | ORCL | CRWV, NBIS, ORCL, 9984.T 중 하나 |
| tenor | 5Y | 만기 |
| cds_bp | 140 | bp |
| source | Bloomberg | 출처 |

GitHub 웹에서 이 파일을 열어 연필 아이콘으로 수정하거나, 채팅으로 알려주시면 Claude가 커밋합니다.
