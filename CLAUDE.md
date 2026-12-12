# CLAUDE.md

작업을 시작하기 전에 읽을 것:

1. `docs/HANDOFF.md`: 진행 경위, TW님의 판단 원칙, 운영·검증 방식, 남은 과제
2. `docs/decisions/2026-12-08-tmrs-v2-redesign.md`: 점수 산식·지표·임계값 기준 (TMRS v2 · Lindy v2 · Inverse Turkey v2 · Fragility)

핵심 규칙:

- 운영은 GitHub Pages(`docs/`)와 Actions(빈 DB에서 `scripts/generate_snapshot.py`)로 한다. Actions는 수동 실행(`workflow_dispatch`)만 있고 예약 실행은 없다(2026-12-12~). 매일 07:15 KST에 Claude 루틴이 그날 실행이 없으면 대신 실행한다. Replit과 텔레그램은 쓰지 않는다.
- 코드 변경은 TW님과 합의한 뒤 작은 PR로 올린다. UI 변경은 미리보기 스크린샷을 먼저 보여준다.
- 결과값(주가 낙폭)은 점수에 넣지 않는다. 불안정한 데이터는 제외한다. 행동(매수·매도) 뉘앙스의 라벨은 쓰지 않는다.
- 새 지표나 산식 변경은 `docs/decisions/`에 ADR로 남긴다.
- 대화는 "TW님" 호칭과 존댓말로 한다.
