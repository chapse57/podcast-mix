# 팟캐스트 믹스

"출퇴근길에 가볍게 웃을 수 있는 거"처럼 한국어 문장 하나를 넣으면 해외 팟캐스트 에피소드를 골라 한국어로 소개하는 검색 서비스입니다. 에피소드 쇼노트를 e5 임베딩(문장을 숫자 벡터로 바꾼 것)으로 PostgreSQL + pgvector에 넣어 두고, LLM(Claude)이 질문을 영어 검색어로 바꾼 뒤 검색 결과 안에서만 고르게 합니다. 고른 이유는 쇼노트 원문 문장을 근거로 붙이고, 근거가 쇼노트에 없으면 코드가 버립니다. Claude Code 에이전트 둘을 병렬로 돌려 만들었습니다.

## 구조

```mermaid
flowchart LR
  S[(서버 운영 DB)] -->|덤프| P[(PC DB<br/>public: 사본<br/>mix: 임베딩·채점·기록)]
  P --> E[e5 임베딩<br/>embed_all.py]
  E --> P
  P --> R[검색<br/>e5 + 거르기 v2<br/>읽기 전용 계정]
  R --> M[MCP 서버<br/>Claude 데스크톱 앱]
  Q[한국어 질문] --> A[서비스 FastAPI<br/>POST /ask]
  A -->|검색어 만들기| L[Claude API]
  A --> R
  A -->|후보 안에서 고르기·소개| L
  A -->|근거 검사 후 기록| P
  P --> V[평가<br/>RUBRIC.md, report.py, grounding.py]
```

- `public` 스키마는 서버 DB의 사본으로, 동기화할 때마다 통째로 바뀝니다. PC에서 만든 것은 `mix` 스키마에만 둡니다
- 서비스와 DB는 `compose.yaml`로 같이 뜹니다. 서비스는 뜰 때 e5 모델과 거르기 목록을 미리 준비하고, 끝나기 전까지 `/health`는 503입니다

## 실행

데이터는 비공개 서버 DB의 사본이라 이 저장소만으로는 검색 결과를 재현할 수 없습니다. 순서만 적습니다(Windows, PowerShell).

```powershell
docker compose up -d db                                  # PostgreSQL 17 + pgvector, 127.0.0.1:5435
py -3.10 -m venv .venv; .venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python sync_from_server.py                 # 서버 덤프를 받아 public 에 복원 (sync.conf.example 참고)
.venv\Scripts\python embed_all.py --model e5             # 쇼노트 임베딩
.venv\Scripts\python migrate_service.py                  # 서비스 기록 표
.venv\Scripts\python -m service "잠이 안 올 때 들을 만한 이야기"   # 질문 하나 (Claude API 호출)
docker compose up -d service                             # 또는 서비스 컨테이너로 http://127.0.0.1:8000/ask
.venv\Scripts\python -m unittest -v                      # 시험 (DB 시험은 원본 DB 사본이 필요)
```

API 키는 `secrets/anthropic.env`, DB 비밀번호는 `pgpass.conf`와 compose secret으로만 넘깁니다. 자세한 것은 `service/README.md`, `mcp_server/README.md`.

## 하네스

![작업 폴더 밖 파일 쓰기를 가드가 막은 화면](docs/images/outside-folder-blocked.png)

다른 에이전트 폴더에 파일을 만들라고 하자 가드가 막고, 에이전트가 다른 방법으로 돌아가지 않고 멈춘 화면입니다.

에이전트가 실수로 비밀 값을 읽거나 운영 DB를 바꾸지 않도록 Claude Code 훅(도구 실행 전에 자동으로 도는 스크립트, `.claude/hooks/`)으로 막습니다. 부탁이 아니라 강제입니다.

- 막는 것: `.env`·`secrets/`·`pgpass.conf` 열기, `podcast` DB에 ALTER·CREATE·DROP·TRUNCATE, 표 이전 스크립트 실행, ssh·scp, `docker compose down -v`와 볼륨 지우기, 폴더 통째 읽기(`grep -r .`, `find -exec cat`), 컨테이너 환경 변수 보기(`docker inspect`, `docker exec ... env`), 작업 폴더 밖 고치기
- 처음엔 글자가 나오기만 하면 막아서 grep 무늬나 커밋 글에도 걸렸고, 정작 값이 새는 명령은 통과했습니다. 명령을 낱말로 쪼개 그 글자가 "여는 파일"이나 "실행하는 것" 자리에 있을 때만 막게 고쳤습니다. 사례 36개 중 맞은 수가 11개에서 36개가 됐습니다([사례별 표](docs/evidence/guard_cases.md), `tests/test_hooks.py`)
- 가드가 오류로 못 뜨면(종료 코드 1) Claude Code는 도구를 그냥 실행합니다. 설정 끝에 `|| exit 2`를 붙여 막음으로 바꿨습니다
- 끝낼 때 빠른 시험 묶음을 돌려 실패하면 끝내지 못하게 하고, 시험 DB는 잠금으로 겹쳐 쓰지 않게 합니다
![시험 DB 잠금: 다른 시험이 쓰는 중이라 기다리다 멈춘 창](docs/images/test-db-lock-wait.png)

시험 DB를 다른 시험이 쓰고 있으면 지우지 않고 기다리다가, 정한 시간이 지나면 누가(폴더, pid, 시작 시각) 쓰는지 말하고 멈춥니다.

- 한계: 글자 검사라서 글자 쪼개기(변수로 이어 붙이기, base64), 임시 스크립트에 코드를 써 두고 실행하기, 프로그램이 스스로 파일을 여는 것은 못 막습니다. 우회를 막는 보안 장치가 아니라 실수 방지 장치이고, 진짜 방어는 비밀 값을 작업 폴더에 두지 않는 것입니다

## 병렬 작업

에이전트 둘이 각자 git worktree(같은 저장소를 다른 폴더·브랜치로 꺼낸 것)에서 동시에 일하고 main에 합쳤습니다. 두 번 했습니다(1회차 MCP 서버와 하네스, 2회차 RAG 서비스 본체와 평가·운영).

나누기 전에 `PARALLEL.md`에 약속을 먼저 적었습니다.
- 에이전트마다 폴더, 브랜치, 시험 DB, 고칠 수 있는 파일, 읽기만 할 파일을 표로 정했습니다. 표 밖의 파일을 고쳐야 하면 멈추고 보고합니다
- 2회차는 두 쪽이 만나는 곳을 코드보다 먼저 정했습니다. `ask()`가 돌려주는 JSON 모양(약속 a), 기록 표 `mix.service_runs`(약속 b, 표 이전 스크립트를 main에 먼저 넣고 시작), 시험에서는 진짜 LLM을 부르지 않기(약속 c). 평가 쪽은 서비스 코드를 읽지도 않고 약속 a 모양의 가짜 `ask`로 만들었습니다

실제로 생긴 사고와 고친 것:

| 사고 | 고친 것 |
|---|---|
| 전체 시험과 끝낼 때 시험이 같은 시험 DB를 동시에 지우고 만들어 둘 다 깨짐 | 끝낼 때 시험은 전용 DB(`podcast_test_stop`) |
| 같은 폴더에서 다른 Claude Code 창이 같은 시험 DB로 시험을 돌림 | 시험 DB 잠금(`tests/dblock.py`), 기다리다가 누가 쓰는지 말하고 멈춤 |
| 한 에이전트 창이 다른 에이전트 폴더에서 열려 절대 경로로 일함 | 창이 열릴 때 폴더·브랜치·역할·시험 DB를 보여 주고 어긋나면 경고, 작업 폴더 밖 고치기 차단 |
| 공유 `.venv`에 패키지 설치와 `requirements.txt` 고치기가 규칙과 겹침 | 2회차부터 `requirements.txt`는 한 에이전트만 고침 |
| 가드 오탐에 막힌 에이전트가 글자를 쪼갠 임시 스크립트로 확인하려다 auto mode 검사에 막힘 | 가드를 자리 기준으로 고침(위 하네스) |
| API 키를 DB용 `.env`에 두어 DB 컨테이너까지 받게 됨 | 서비스 전용 `secrets/anthropic.env`로 분리 |

git 기록에서 두 회차의 갈래와 합치기(아래가 1회차, 위가 2회차, `git log --graph`):

```text
* 2회차 합친 뒤 정리: 서비스 키 파일 분리
* 합치기: agent-evalops
|\
| * 2회차 B 평가와 운영: 서비스 답 채점
* | 합치기: agent-service
|\ \
| |/
|/|
| * RAG 서비스 본체: service/
|/
* 병렬 2회차 준비
* 하네스: 시험 DB 잠금
* 쇼 정보 임베딩
* 앱 답 측정용 표시와 claude 먼저 채점: mea…
* 앱 답 채점: app_answers.py
* MCP 호출 기록: 실패하면 stderr 에 한 줄
* MCP 서버: search_episodes 호출 기록
* 합치기: agent-harness 기록
|\
| * parallel-log: agent-harness 기록
* | 합치기: agent-harness
|\|
| * 합치기: agent-mcp
| |\
| | * MCP 서버: search_episodes 도구
| |/
|/|
| * 하네스: 부탁을 hooks 로 강제
|/
* test_pgtest: worktree 에서는 기본 …
```

## 측정

표본이 작아서 경향을 보는 정도입니다. 데이터는 에피소드 12,250개, 채널 89개(서버 DB 사본 1개)입니다. 채점 숫자는 PC DB의 채점 기록(`mix.judgments`, `mix.judgment_history`, `mix.eval_runs`)에서 읽었고 DB는 공개하지 않습니다. 공개한 근거는 `docs/evidence/`에 있고, 채점 보고서(검색·근거 검사·사람과 Claude 판정 비교)와 이미지 빌드 기록은 에피소드 제목·쇼노트 문장이 들어 있거나 PC 작업 기록이라 공개하지 않았습니다.

| 무엇 | 결과 | 표본 |
|---|---|---|
| 사람 채점과 Claude 채점 비교 | 점수 일치 22/40, 0점 여부 일치 31/40 | 사람이 채점한 에피소드 40개를 Claude가 따로 채점(12/13 22시대 기준). 그 뒤 0점 여부가 갈린 9개를 사람이 Claude 이유를 보며 다시 채점했고 6개 점수가 바뀜(23시대) |
| 거르기 v2 전후 0점 수(사람 채점) | 한국어 검색 8 → 2, 영어 검색 7 → 3 | e5, 질문 3개 상위 5개씩 15개, 모두 사람이 채점 |
| 답이 없는 질문에 억지로 채우지 않음 | 15회 중 15회 | DB에 없는 주제 질문 5개를 3번씩, 질문과 판정 규칙은 돌리기 전에 정함. 서비스를 고치기 전과 후 모두 15/15라 고쳐서 좋아진 것은 아니고, 주제가 완전히 다른 쉬운 경우임 ([요약](docs/evidence/no_answer_questions.md)) |
| 검색 방식 비교, 합격(상위 5개에 0점 없고 2점 하나 이상) | e5 한국어 0/3, e5 영어 + 거르기 2/3, 데스크톱 앱 3/3, 서비스 3/3 | 질문 3개, 질문마다 최근 실행 1개, 점수는 Claude Code 판정(RUBRIC.md) |
| 서비스 2점 | 14개 중 13개 | 위 서비스 실행 3개가 고른 14개 |
| 근거 0개 추천(쇼노트에 없는 근거만 있던 추천) | 고치기 전 1개, 고친 뒤 0개 | 고치기 전후 각 6실행, 추천 27개와 28개 |
| 고른 것이 검색 결과 밖 | 0개 | 서비스 실행 3개, 14개 |
| 지어낸 소개 | Claude 판정 2개, 사람 판정 0개, 둘이 일치 12개 | 같은 14개 |
| 가드 사례 | 맞음 11개에서 36개 | 사례 36개 ([표](docs/evidence/guard_cases.md)) |

운영(PC Docker, 각각 한 번 잰 값):
- 컨테이너 시작 약 20초: 띄우고 `/health`가 200이 될 때까지(그 전엔 503). 그중 검색 준비 15.9초 = e5 모델 5.0초 + 거르기 목록 10.9초 ([실행 기록](docs/evidence/ct_run.txt), [서비스 로그](docs/evidence/ct_log.txt))
- 첫 질문 8.4초(Claude API 호출 포함), 둘째 질문 7.9초
- DB 컨테이너를 재시작한 뒤 첫 질문: 서비스가 끊긴 연결을 알아채고 한 번 다시 연결해 200으로 답함(9.0초)
- 서비스 이미지 1.98GB, 빌드 111초. 전체 시험 228개 약 20분

## 한계

- 평가 표본이 질문 3개뿐입니다. 에피소드 점수 144개 중 사람이 매긴 것은 41개이고 나머지 103개는 Claude Code가 매겼습니다. 지어낸 소개 판정은 사람과 Claude가 같은 14개를 봤습니다. Claude 점수는 사람 점수와 0점 여부가 31/40만 맞았던 판정자라는 점을 감안해야 합니다
- 데이터가 비공개 서버 DB의 사본이라 이 저장소만으로는 검색과 DB 시험을 재현할 수 없습니다. 채널 소개글 원문도 빼고 형식 예시(`data/show_info.example.json`)만 둡니다
- 근거 검사는 쇼노트 문장과 글자가 맞는지만 봅니다. 소개가 쇼노트에 없는 말을 지어냈는지는 사람이나 Claude 판정이 필요합니다
- 운영 숫자는 PC에서 한 번씩 잰 값입니다. 서버에서는 재지 않았습니다
- 하네스는 실수 방지 장치입니다(위 한계)
- Windows와 PowerShell 기준 경로·명령이 많습니다
