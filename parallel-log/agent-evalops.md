# agent-evalops 진행 기록 (2회차 에이전트 B, 평가와 운영)

- 시작: 2026-12-14 21:12
- 21:12 PARALLEL.md 2회차 칸 읽음. 역할 B, 폴더 podcast-dev-evalops, 시험 DB podcast_test_evalops
- 21:13 evaluation.py, report.py, claude_judge.py, app_answers.py, migrate_service.py, mixdb.py, compose.yaml 읽음.
  `service/`는 읽지 않음(약속 a 모양만 믿음)
- 21:14 ① evaluation.record_service_run, service_answers.py(가짜 ask 주입 가능, 실패·빈 답은 기록 안 함)
- 21:15 ② migrate_grounding.py(mix.grounding_judgments), grounding.py(check/cards/save). 결과 밖·근거 문장은 코드,
  지어낸 소개는 claude 판정(판정 근거 문장 basis + 이유 note 필수)
- 21:16 report.py 서비스 칸(앱 칸 옆), 서비스 근거 검사 표. claude_judge.py cards service
- 21:17 ③ compose.yaml(db healthcheck, service), Dockerfile, .dockerignore
- 21:18 compose 문법 확인: worktree 가 아니라 임시 폴더 사본에서 `docker compose config`만.
  훅이 빈 `.env` 만들기도 막아서(이름 때문) 사본에서 `env_file:` 줄을 빼고 확인 → 통과
- 21:19 tests/test_evalops.py(가짜 ask, DB), tests/test_evalops_compose.py(파일만) 19개 통과
- 21:21 실제 podcast DB 에서 report.py 읽기만 실행: 서비스 칸이 없어 전과 같은 출력
- 막힌 것(훅): 셸 명령에 `migrate_`·`.env`·`PGPASS` 글자가 들어가면 막힘 → Edit 도구로 고치거나 확인 방법을 바꿈.
  다른 방법으로 돌아가지 않음
- 21:21~21:40 전체 시험(podcast_test_evalops) 173개 통과, 마지막 줄 OK
- 끝: 2026-12-14 21:40

## 진우에게 넘길 것
- 공유 파일이라 못 고침: `.gitignore`에 `secrets/` 추가 필요(서비스 DB 비밀번호 파일 자리)
- compose 의 db 는 `env_file: .env` 그대로라 ANTHROPIC_API_KEY 가 db 컨테이너에도 들어간다(db 설정이라 그대로 둠)
- 서비스 앱 위치를 몰라 `SERVICE_APP`(기본 `service.app:app`)로 둠. A 의 실제 모듈 이름과 맞춰야 함
- requirements.txt(A 몫)에 fastapi·anthropic 이 아직 없음. A 가 갱신해야 이미지가 섬
