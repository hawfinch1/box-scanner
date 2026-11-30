# AGENTS.md — 박스권 스캐너

먼저 `HANDOFF.md`(구성·실행·배포·확정 규칙·남은 일)와 `README.md`(사용자 설명)를 읽으세요.

## 실행·검사
- 설치: `python -m venv .venv` → `.venv\Scripts\pip install -r requirements-dev.txt`
- 실행: `.venv\Scripts\streamlit run app.py`
- 단위 검사(필수, 네트워크 불필요): `.venv\Scripts\python -m unittest test_outcomes test_history_cases -v`
- 전수 대조(네트워크·수 분): `.venv\Scripts\python verify.py`

## 규칙
- 가상계좌 연결 키는 `.streamlit/secrets.toml` 또는 서버 환경변수로만 설정함. 실제 키·인증 토큰·원시 시세 파일을 저장소에 커밋하지 말 것(공개 저장소).
- `HANDOFF.md` 7장의 확정 규칙(돌파 기준, 기준점, 분모, 추정 불가 기준, 표현)은 사용자 확인 없이 바꾸지 말 것.
- 탐지·특징·유사도 계산에 기준점 이후 데이터를 쓰지 말 것. 바꾸면 "미래 데이터를 바꿔도 결과 불변" 검사를 추가할 것.
- 규칙을 바꾸면 새 규칙 버전 문자열을 만들어 이전 사례와 섞이지 않게 할 것.
- 화면 문구는 한국어, 결론 먼저·짧게. 미검증 수치를 "확률"로 표현하지 말 것.
- 커밋·푸시는 사용자 확인 후. 기능 브랜치 푸시와 공개 배포를 구분할 것. 보조 모듈을 바꿔 배포했다면 Streamlit Cloud 에서 Reboot 필요.

## 브랜치·검토·배포
- 기능 추가·수정마다 최신 `main`을 기준으로 별도 작업 브랜치(예: `feature/returns`, `fix/breakout-display`, `chore/branch-workflow`)를 만들 것.
- `main`에서 직접 작업·커밋·푸시하지 말 것. `main` 병합과 공개 배포는 별도 사용자 확인 후에만 진행할 것.
- 기존 미커밋 변경은 삭제·덮어쓰기·임의 커밋하지 말 것. 먼저 상태와 소유 작업을 확인할 것.
- 승인받은 범위의 커밋은 작업 브랜치에 기록하고, 푸시도 승인된 경우 해당 브랜치만 명시적으로 푸시할 것.
- 작업 완료 시 브랜치 이름·커밋·변경 파일·실행한 검사와 결과·확인하지 못한 사항을 짧게 정리할 것.
- 외부 검토자가 브랜치를 검증한 후, 사용자 병합 승인과 배포 후 공개 화면 확인을 거칠 것.
