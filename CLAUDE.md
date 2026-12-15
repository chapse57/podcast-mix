# podcast-dev

팟캐스트 믹스(한국어 문장으로 해외 팟캐스트 에피소드를 골라 주는 검색)를 만드는 PC 작업 폴더.

## 구조
- DB: Docker 컨테이너 `podcast-dev-db` (PostgreSQL 17 + pgvector), `127.0.0.1:5435`. 설정은 `compose.yaml`, 명령은 이 폴더에서 `docker compose ...`
- `public` 스키마: 서버 운영 DB의 사본. 동기화할 때마다 통째로 바뀐다. 직접 쓰지 않는다
- `mix` 스키마: PC에서만 만드는 것(임베딩, 채점, 사본 기록). 동기화해도 남는다. `mix` 표는 `public` 표에 외래 키를 걸지 않는다(동기화가 막힘)
- 읽기 전용 계정 `podcast_reader` (접속 정보는 `reader.env`)

## 하지 말 것
- `.env`, `reader.env`, `secrets/` 아래 파일(`anthropic.env` 서비스 API 키, `db_passwords` 서비스 컨테이너용 DB 비밀번호)을 읽거나 내용을 출력하지 않는다. 만들지도 않는다(진우가 만든다)
- `%APPDATA%\postgresql\pgpass.conf`를 읽거나 출력하지 않는다
- 실제 서버에 ssh·scp로 접속하지 않는다. 서버 쪽은 가짜로 시험한다. 실제 실행은 진우가 한다
- DB `podcast`를 시험으로 덮어쓰지 않는다. 시험은 같은 컨테이너의 `podcast_test` DB에서 한다. 병렬 작업 때는 환경 변수 `PODCAST_TEST_DB`로 자기 시험 DB를 쓴다(`PARALLEL.md`)
- `docker compose down -v` 금지(데이터 삭제)

## 하네스 (부탁이 아니라 강제)
`.claude/settings.json`의 hooks(Claude Code가 도구 실행 전·끝낼 때 자동으로 돌리는 스크립트, `.claude/hooks/`)가 위 규칙을 지킨다.
- `guard.py`(도구 실행 전): 비밀번호 파일(`secrets/` 아래 포함)을 Read·Grep·Edit·셸 명령으로 여는 것, `podcast` DB에 ALTER·CREATE·DROP·TRUNCATE, `migrate_*.py` 실행, ssh·scp, `docker compose down -v`·볼륨 지우기를 막는다. 시험 DB(`podcast_test*`)는 `-d podcast_test_...`, `--db podcast_test_...`로 밝히면 허용
- `guard.py`는 글자가 "여는 파일"·"실행하는 것" 자리에 있을 때만 막는다. grep 무늬·커밋 글·echo 인자·파일 고치는 python 코드 속 글자는 통과. 대신 폴더 통째 읽기(`grep -r .`, `find -exec cat`, 목록 `| Get-Content`), 컨테이너 환경 변수 보기(`docker inspect`, `docker exec ... env`, `docker compose config`)를 막는다. 명령을 쪼개 보지 못하면 글자만 보고 막는다
- `guard.py`가 문법·import 오류로 못 떠도(종료 코드 1) settings.json 명령 끝 `|| exit 2`가 막음으로 바꾼다(Claude Code 는 2만 막음으로 본다)
- 가드의 한계(글자 검사로는 못 막는다): 글자 쪼개기(변수로 이어 붙이기, base64·`\x2e`), 임시 스크립트 우회(파일에 코드를 써 두고 실행), 프로그램이 스스로 여는 것. 가드는 실수 막기용이고, 비밀 값을 작업 폴더에 두지 않는 것이 진짜 방어다
- `guard.py`는 파일 고치기(Edit·Write)가 지금 작업 폴더(worktree) 밖을 향하는 것도 막는다. 예외는 임시 폴더(scratchpad)와 `~/.claude/projects`(기억)
- `session_info.py`(창이 열릴 때): 폴더·브랜치·역할(`PARALLEL.md` 표)·시험 DB 를 한 줄로 보여 주고, 서로 안 맞으면 크게 경고한다
- 시험 DB 잠금(`tests/dblock.py`): 시험은 시험 DB·그 이름의 덤프 파일에 손대기 전에 그 DB 이름으로 잠근다. 다른 시험이 쓰고 있으면 지우지 않고 기다리고, `PODCAST_TEST_LOCK_WAIT`초(기본 600)가 지나면 누가(폴더, pid, 시작 시각) 쓰는지 말하고 멈춘다. 잠금은 DB 연결이라 시험이 죽으면 저절로 풀린다
- `stop_tests.py`(끝낼 때): 빠른 시험 묶음을 돌리고 실패하면 끝내지 못하게 한다. 바뀐 파일이 없으면 생략. 전체 시험은 `HARNESS_TESTS=full`. 시험 DB 는 전용 `podcast_test_stop`(worktree 는 자기 시험 DB 이름 + `_stop`)
- 막힌 것·시험 결과·잠금 대기·창 경고는 `.claude/harness.log`에 한 줄씩(git 제외, 비밀번호 값은 가림)
- 막혔다고 다른 방법(스크립트, 다른 셸)으로 돌아가지 않는다. 필요하면 진우에게 보고한다

## 완료 기준
- "다 했다"는 완료가 아니다. 시험(`.venv\Scripts\python -m unittest -v`)이 전부 통과하고 그 출력을 보여 줘야 한다. 통과는 로그 마지막 줄 `OK`로 판단
- 전체 시험은 `PODCAST_TEST_DB=podcast_test_full`로 돌린다(끝낼 때 시험과 DB 가 겹치지 않게). 11분쯤 걸려 백그라운드로 돌린다
- bash의 `python`은 쓰지 않는다. MSYS2 Python이라 torch·psycopg가 설치되지 않는다
- 진우가 실제로 한 번 돌려 합격해야 최종 완료
- 끝낼 때 바꾼 파일 목록, 시험 출력, 남은 것을 보고한다

## 채점
- 채점은 `RUBRIC.md`를 따른다. 새 질문은 기준부터 적고 채점한다

## Windows 함정
- 바이너리(덤프)를 PowerShell 파이프로 넘기면 깨진다. 파일 경로로 넘긴다. PC 컨테이너는 `./dump`를 `/dump`(읽기 전용)로 본다
- `ssh -t` 출력은 줄 끝이 `\r\n`이고, 바이너리는 `ssh -t`로 받을 수 없다
- 서버 docker는 sudo 비밀번호가 필요해서 실제 실행은 사람이 터미널에서 한다

## 말투
- 한국어로 짧게. 용어는 처음 나올 때 쉽게 풀어서
