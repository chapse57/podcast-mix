# 병렬 작업

에이전트 두 개가 각자 git worktree(같은 저장소를 다른 폴더·다른 브랜치로 꺼낸 것)에서 따로 일한다.
main에 합치는 것은 진우만 한다.
회차마다 '누가 어디서' 표가 하나씩 있다. 창이 열릴 때 훅(`session_info.py`)이 모든 회차 표를 읽어 역할을 맞춘다.

## 누가 어디서 — 1회차 (끝남, main에 합침)

| | 에이전트 1 | 에이전트 2 |
|---|---|---|
| 할 일 | MCP 서버 | 하네스 보강 |
| 폴더 | `..\podcast-dev-mcp` | `..\podcast-dev-harness` |
| 브랜치 | `agent-mcp` | `agent-harness` |
| 시험 DB | `podcast_test_mcp` | `podcast_test_harness` |
| 고칠 수 있는 파일 | `mcp_server/` 아래 전부, `tests/test_mcp*.py` | `.claude/` 아래(단 `settings.local.json`의 `env`는 그대로), `CLAUDE.md`, 훅 스크립트, `tests/test_hooks*.py` |
| 불러 쓰기만 | `search.py`, `textfilter.py` (그 밖의 기존 `.py`도 읽기만) | 기존 `.py` 전부 |

- 에이전트 1의 폴더 이름을 `mcp/`로 하지 않는다. MCP 파이썬 패키지 이름(`mcp`)을 가려서 `import mcp`가 깨진다
- 원래 폴더(`podcast-dev`, main)와 시험 DB `podcast_test`는 진우 몫이다

## 누가 어디서 — 2회차: RAG 서비스

목표: 공고 요건 "LLM 에이전트나 RAG를 Python·SQL 서비스로 운영". 지금은 검색(R, retrieval = 찾아오기)만 우리 코드이고
답 쓰기(G, generation = 글 만들기)는 Claude 데스크톱 앱이 한다. 답 쓰기까지 우리 서비스 안으로 가져온다.

| | 에이전트 A | 에이전트 B |
|---|---|---|
| 할 일 | 서비스 본체 | 평가와 운영 |
| 폴더 | `..\podcast-dev-service` | `..\podcast-dev-evalops` |
| 브랜치 | `agent-service` | `agent-evalops` |
| 시험 DB | `podcast_test_service` | `podcast_test_evalops` |
| 고칠 수 있는 파일 | `service/` 아래 전부, `tests/test_service*.py`, `requirements.txt`, `parallel-log/agent-service.md` | `evaluation.py`, `report.py`, `claude_judge.py`, `compose.yaml`, 새 파일 `service_answers.py`·`grounding.py`·`Dockerfile`·`.dockerignore`·`migrate_grounding.py`(필요하면), `tests/test_evalops*.py`, `parallel-log/agent-evalops.md` |
| 불러 쓰기만 | `mcp_server/searcher.py`(고치지 않는다), `mixdb.py`, `textfilter.py`, `embedding.py`, `migrate_service.py` | `migrate_service.py`, `mixdb.py`, 그 밖의 기존 `.py`. `service/`는 읽지도 기대지도 않는다(약속 a 모양만 믿는다) |

### LLM

- Claude API(anthropic 파이썬 SDK, `.venv`에 설치됨). 모델은 설정으로 바꾼다: 환경 변수 `SERVICE_MODEL`, 기본값 `claude-haiku-5-5`
- 키는 서비스 전용 파일 `podcast-dev\secrets\anthropic.env`의 `ANTHROPIC_API_KEY`(합친 뒤 정리에서 `.env`에서 옮김.
  `.env`는 DB용이라 키를 두면 compose 의 db 컨테이너까지 받는다). **에이전트는 `.env`도 `secrets/`도 읽지 않는다**(훅이 막는다)
- 키를 시스템·사용자 환경 변수로 만들지 않는다. 만들면 Claude Code가 구독 대신 그 키(유료)를 쓴다.
  서비스 프로세스가 뜰 때 자기 프로세스 안에만 넣는다(A: 환경 변수 `ANTHROPIC_API_KEY`가 없으면 `.env` 파일에서 그 한 줄만 읽어
  `os.environ`이 아니라 클라이언트에 바로 넘긴다. 파일 위치는 환경 변수 `SERVICE_ENV_FILE`, 기본은 원래 폴더 `secrets\anthropic.env`.
  시험은 임시 파일로 한다). compose 에서는 `env_file: secrets/anthropic.env`로 서비스 컨테이너에만 넘긴다
- 시험에서는 진짜 LLM을 부르지 않는다(약속 c)

### 약속 (두 에이전트가 이걸 기준으로 따로 만든다)

**a. `service/pipeline.py`의 `ask(question: str, limit: int = 5) -> dict`**

```python
{
  "run_id": "uuid 문자열",            # mix.service_runs.run_id 와 같다. B 는 eval_runs 에 이 run_id 를 쓴다
  "question": "받은 한국어 질문",
  "search_queries": ["영어 검색어", ...],   # LLM 이 만든 1~3개
  "candidates": [123, 456, ...],      # 검색 결과 episode_id (검색 순서). 여러 검색어면 합친 순서
  "picks": [                          # 0~limit 개, 한 채널 2개까지, candidates 안에서만
    {"episode_id": 123, "channel": "채널", "title": "에피소드 제목",
     "intro_ko": "쇼노트에 있는 내용으로만 쓴 한국어 소개",
     "evidence": ["근거로 쓴 쇼노트 문장(원문 그대로)", ...]}
  ],
  "note": "좋은 후보가 3개뿐입니다" 또는 null,   # limit 개를 못 채운 이유 등 한국어 한 줄
  "elapsed_ms": 1234,
  "model": "claude-haiku-5-5",
  "tokens": {"input": 1000, "output": 300},     # LLM 호출 전부 합. 못 불렀으면 0
  "error": null                       # 실패면 이유 문자열(예: "db: 접속 실패 ...", "llm: 시간 초과 ...")
}
```

- 실패해도 예외를 던지지 않고 위 모양에 `error`를 채워 돌려준다. 못 채운 칸은 빈 목록·null
- `limit`은 1~10. 벗어나면 `ValueError`(POST /ask 는 422)
- (A 가 더함, 합칠 때 확인) 빈 질문(공백뿐 포함)도 `ValueError`(POST /ask 422). 예외는 이 둘(입력 잘못)뿐이다.
  B 의 `service_answers.py`는 빈 질문은 묻지 않고, ValueError 는 "입력 오류"로 적고 다음 질문으로 간다
- (A 가 더함) `error` 앞머리는 `llm:`, `db:` 말고 `search:`(DB 가 아닌 검색 실패, 예: e5 모델 파일)도 있다.
  앞머리로 가르지 말고 `error`가 있으면 실패로 친다(B 의 `service_answers.py`·`grounding.py`가 그렇게 한다)
- 기록은 `ask()`가 한다(성공·실패 모두 한 줄). 기록이 실패해도 답은 돌려주고 `error`에 적지 않는다(로그에 남긴다)

**b. 기록 표 `mix.service_runs`** — `migrate_service.py`(이번 공유 준비에서 만듦)에 정해져 있다. 진우가 실행한다.

| 칸 | 뜻 |
|---|---|
| `run_id` uuid unique | 약속 a 의 run_id |
| `asked_at` | 시각 (기본 now()) |
| `question`, `search_queries`(jsonb), `candidates`(bigint[]), `picks`(jsonb), `note` | 약속 a 그대로 |
| `elapsed_ms`, `model`, `input_tokens`, `output_tokens`, `error` | 약속 a 그대로 (tokens 를 둘로 나눔) |
| `search_model`, `filter_version`, `snapshot_id` | 검색 조건 (e5, textfilter.VERSION, 검색한 사본) |

- 같은 스크립트가 `mix.eval_runs.query_mode`에 `'service'`를 허용한다(B 가 서비스 답을 채점에 넣는 자리)
- 검색은 읽기 전용 계정(`podcast_reader`), 기록(insert)은 `podcast` 계정(`mixdb.connect` 기본)
- 시험 DB 에서는 각자 시험 코드에서 `migrate_service.migrate(conn)`를 불러 표를 만든다. `mixdb.py`는 고치지 않는다

**c. 시험에서는 진짜 LLM을 부르지 않는다.** 가짜 LLM(정해진 답을 돌려주는 것)으로 시험한다.
진짜 호출은 진우가 실행하는 명령에서만(예: A 의 `python -m service ...`, B 의 서비스 실행 명령).

### 에이전트 A (agent-service, 서비스 본체)

- `service/` 폴더. 흐름: 한국어 질문 → LLM이 영어 검색어 1~3개로 바꿈 → 기존 검색(`mcp_server/searcher.py`를 가져다 쓰되
  고치지 않는다, e5 + 거르기 v2, 읽기 전용 계정) → LLM이 후보 안에서만 5개를 고르고 쇼노트에 있는 내용으로만 한국어 소개
  (좋은 후보가 5개가 안 되면 몇 개뿐이라고 말함, 한 채널 2개까지) → 결과와 기록(약속 a·b)
- LLM 이 후보 밖 episode_id 를 내거나 한 채널 3개 이상을 내면 코드가 걸러 낸다(LLM 을 믿지 않는다)
- FastAPI 로 `POST /ask`(본문 `{"question": "...", "limit": 5}`, 답은 약속 a), `GET /health`(DB 접속·모델 설정 상태)
- DB가 꺼지거나 LLM 호출이 실패하면 이유를 담아 답한다(500 으로 죽지 않는다)
- LLM 부르는 부분은 갈아 끼울 수 있게(진짜 = anthropic, 시험 = 가짜). 시험은 `tests/test_service*.py`
- 진우가 칠 명령: 서버 띄우기(uvicorn), 질문 하나 바로 묻기. 사용법을 `service/README.md`에
- `requirements.txt`는 A만 고친다(fastapi, uvicorn, anthropic, httpx 는 이미 `.venv`에 설치됨. `pip freeze`로 갱신)

### 에이전트 B (agent-evalops, 평가와 운영)

- B 는 약속 a 의 모양만 믿고 **가짜 ask** 로 만든다. `service/` 폴더는 고치지 않고 import 도 시험에서는 가짜로 바꿔 끼운다
- ① 질문 3개(RUBRIC.md 번호)를 서비스로 돌려 `eval_runs`에 방식 `service`로 기록하는 명령(`service_answers.py`).
  run_id 는 ask 의 run_id, 순서는 picks 순서, similarity 는 비움, e5·거르기 v2 로 적는다.
  `report.py` 요약에 "서비스" 칸(앱 칸 옆)
- ② 근거 검사(`grounding.py`): 고른 것이 그 실행의 검색 결과(candidates) 안에 있는지(코드로), 소개가 쇼노트에 없는 말을
  지어냈는지(claude 판정 — `claude_judge.py`처럼 Claude Code 가 카드를 읽고 매긴다, API 를 부르지 않는다. 판정 근거 문장 포함)
  → report 에 "결과 밖 n개, 지어낸 소개 n개". 판정을 저장할 표가 필요하면 `migrate_grounding.py`(새 파일, 진우가 실행)
- ③ 운영: `compose.yaml`로 DB와 서비스가 같이 뜨게. 서비스는 DB가 준비된 뒤 시작(db healthcheck + `depends_on: condition: service_healthy`),
  다시 시작 정책(`restart: unless-stopped`), 서비스 상태 확인(`GET /health`).
  - 기존 `db` 서비스의 `container_name`, 볼륨 `pgdata`, 포트, `./dump` 연결은 바꾸지 않는다(바꾸면 데이터가 안 보인다)
  - 서비스 컨테이너의 DB 접속은 `PGHOST=db`, `PGPORT=5432`(`mixdb.connect`가 읽는다). 비밀번호·키는 `env_file`로만, 값을 파일에 적지 않는다
  - e5 모델은 `.hf-cache`를 읽기 전용으로 연결해 다시 받지 않게
  - **worktree 에서 `docker compose up`·`down` 금지**(규칙 5). 확인은 `docker compose config`(문법만)까지. 실제로 띄우는 것은 진우가 main 에서
- `service/`가 아직 없어도 B 의 시험이 통과해야 한다

### 2회차 공통

- 자기 worktree 밖은 고치지 않는다(훅이 막는다). 공유 파일(`mixdb.py`, `migrate_service.py`, `PARALLEL.md`, `CLAUDE.md`,
  `mcp_server/`, `tests/pgtest.py`, `tests/test_eval.py` 등)을 고쳐야 하면 멈추고 보고한다
- 새 패키지가 필요하면 멈추고 보고한다(`.venv`는 공유, 설치는 진우)
- 끝나면 `parallel-log/agent-service.md`·`parallel-log/agent-evalops.md`에 기록(시작·끝 시각, 한 일, 막힌 것)을 남기고 자기 브랜치에 커밋한다
- 완료 기준: 자기 폴더에서 전체 시험 통과 출력(마지막 줄 `OK`) + 바꾼 파일 목록 + 남은 것

## 공통 규칙

1. 자기 파일만 고친다. 위 표에 없는 파일(`search.py`, `textfilter.py`, `mixdb.py`, `tests/pgtest.py`, `requirements.txt`, `PARALLEL.md` 등)을 고쳐야 하면 **멈추고 보고**한다
2. 상대 에이전트 파일을 고쳐야 할 때도 멈추고 보고한다
3. 시험 DB는 자기 것만 쓴다. `podcast`는 읽기만, `podcast_test`와 상대 시험 DB는 건드리지 않는다
4. 새 패키지가 필요하면 멈추고 보고한다. `.venv`는 세 폴더가 같이 쓰므로 `pip install`은 진우가 한다
5. worktree 폴더에서 `docker compose`를 쓰지 않는다. compose 프로젝트 이름이 폴더 이름을 따라가서 빈 DB를 새로 만들거나 기존 컨테이너를 다시 만들 수 있다. 컨테이너는 원래 폴더에서만 다룬다
6. main에 합치기, push, 브랜치 지우기는 하지 않는다. 진우가 한다
7. 완료 기준은 `CLAUDE.md`와 같다: 자기 폴더에서 시험 전체 통과 출력 + 바꾼 파일 목록 + 남은 것

## 폴더 설정 (진우가 한 번만)

2회차부터는 `new_worktree.py`가 아래를 한 번에 한다(원래 폴더에서 실행):

```powershell
cd C:\Users\PC\podcast-dev
.venv\Scripts\python new_worktree.py service    # ..\podcast-dev-service, agent-service, podcast_test_service
.venv\Scripts\python new_worktree.py evalops    # ..\podcast-dev-evalops, agent-evalops, podcast_test_evalops
```

각 worktree에는 원래 폴더를 가리키는 연결(디렉터리 junction)이 셋 있다. git에서 빠지는 폴더라 커밋되지 않는다.

| worktree 안 | 가리키는 곳 | 이유 |
|---|---|---|
| `.venv` | `..\podcast-dev\.venv` | torch 등 다시 설치하지 않게 |
| `.hf-cache` | `..\podcast-dev\.hf-cache` | e5·Qwen 모델 파일을 다시 받지 않게 |
| `dump` | `..\podcast-dev\dump` | 컨테이너는 원래 폴더 `dump`만 `/dump`로 본다 |

시험 DB 이름은 각 worktree의 `.claude/settings.local.json`(git 제외)에 적혀 있어, 그 폴더에서 연 Claude Code의 명령에 자동으로 붙는다.

```json
{ "env": { "PODCAST_TEST_DB": "podcast_test_mcp" } }
```

사람이 터미널에서 직접 시험할 때 (PowerShell):

```powershell
cd ..\podcast-dev-mcp
$env:PODCAST_TEST_DB = "podcast_test_mcp"
.venv\Scripts\python -m unittest -v
```

- `PODCAST_TEST_DB`는 `podcast_test` 또는 `podcast_test_<소문자·숫자·_>`만 받는다
- worktree에서 이 값을 안 정하면 시험이 시작하지 않는다(원래 폴더의 `podcast_test`를 덮어쓰지 않게)
- 시험 덤프 파일 이름 앞에 시험 DB 이름이 붙어서, 같은 `dump` 폴더를 써도 안 겹친다
- 비밀번호는 `%APPDATA%\postgresql\pgpass.conf`(세 폴더 공용)에서 libpq가 찾는다

### worktree를 지울 때

junction을 **먼저** 지운다. 순서가 바뀌면 원래 폴더의 `.venv`·모델·덤프가 지워질 수 있다.

```powershell
cd ..\podcast-dev-mcp
cmd /c rmdir .venv .hf-cache dump   # 연결만 지운다 (rmdir 은 /s 없이)
cd ..\podcast-dev
git worktree remove ..\podcast-dev-mcp
```

## 검토 기록

진우가 에이전트 보고와 다른 경로로 확인한 것, 다시 고치게 한 것. 시각은 `2026-12-14 15:30`처럼.

| 시각 | 에이전트 | 확인한 것 / 다시 고치게 한 것 | 결과 |
|---|---|---|---|
| | | | |
