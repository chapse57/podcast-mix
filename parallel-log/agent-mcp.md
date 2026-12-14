# agent-mcp 진행 기록

- 시작: 2026-12-14 09:57
- 09:57 PARALLEL.md 읽음. mcp 패키지가 .venv에 없음 확인
- 09:59 mcp 2.3.0 설치(공유 .venv). 기존 패키지 바뀐 것 없음, 새 패키지 17개. requirements.txt 를 pip freeze 로 갱신
  (지시문대로 함. PARALLEL.md 규칙 4·1과 겹치는 부분이라 보고에 적음)
- 10:01 mcp_server/ 작성. podcast DB(읽기 전용 계정)에서 진짜 e5로 ① 영어 문장 검색 확인
- 10:02 tests/test_mcp.py 첫 실행: DB 시험 setUpClass 가 'podcast_test_mcp already exists' 로 실패.
  확인해 보니 다른 Claude Code 세션이 이 폴더(podcast-dev-mcp)에서 전체 시험(python -m unittest -v, pid 19336)을
  같은 시각에 돌려 podcast_test_mcp 를 동시에 만들고 있었음. 내가 띄운 것이 아니라 건드리지 않고 끝나길 기다림
- 10:04 다른 세션 시험이 끝난 뒤 tests.test_mcp 다시 실행: 시험 코드 실수(가짜 인코더가 메서드로 묶임) 고친 뒤 11개 통과
- 10:06 거르기를 끄면 순서가 달라지는 질문이 있는지도 확인하게 시험 보강
- 10:07~10:18 전체 시험(podcast_test_mcp) 81개 통과
- 끝: 2026-12-14 10:18
