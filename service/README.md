# 팟캐스트 믹스 RAG 서비스

한국어 질문 하나를 받아 에피소드를 골라 한국어로 소개한다. 검색(R)과 답 쓰기(G)가 모두 이 서비스 안에 있다.

1. LLM(Claude API)이 질문을 영어 검색어 1~3개로 바꾼다
2. 검색어마다 기존 검색(`mcp_server/searcher.py`, e5 + 거르기 v2, 읽기 전용 계정 `podcast_reader`)으로 10개씩 찾아 합친다
3. LLM이 그 후보 안에서만 `limit`개까지 고르고, 쇼노트(홍보·링크 문장 뺀 앞 1200자)에 있는 내용으로만 한국어 소개와 근거 문장을 쓴다
4. 코드가 다시 거른다(LLM을 믿지 않는다): 후보 밖 id, 같은 id 두 번, 한 채널 3개째, `limit` 넘침은 버린다.
   근거 문장은 쇼노트에 그대로 있는 것만 남긴다(굽은 따옴표 “ ” ‘ ’ 는 곧은 것과 같게 본다. 지운 문장은 로그에).
   남은 근거가 0개인 추천은 버린다(이유 "근거 없음", 로그에). 채널·제목은 검색 결과 값을 쓴다
5. `mix.service_runs`에 한 줄 기록(성공·실패 모두, `podcast` 계정). 기록이 실패해도 답은 나간다(stderr 로그만)

답 모양은 `PARALLEL.md` 2회차 약속 a 그대로. 실패해도 500으로 죽지 않고 `error`에 이유를 담는다
(`llm: 시간 초과 ...`, `llm: API 키 없음 ...`, `db: 접속 실패 ...`).

## 먼저 한 번 (진우)

```powershell
cd C:\Users\PC\podcast-dev
.venv\Scripts\python migrate_service.py        # mix.service_runs 표. 없으면 답은 나오지만 기록이 안 된다
```

## 설정 (모두 환경 변수, 없으면 기본값)

| 이름 | 기본 | 뜻 |
|---|---|---|
| `SERVICE_MODEL` | `claude-haiku-5-5` | 답 쓰는 LLM 모델 |
| `SERVICE_DB` | `podcast` | 검색·기록할 DB |
| `SERVICE_ENV_FILE` | 원래 폴더 `podcast-dev\secrets\anthropic.env` | `ANTHROPIC_API_KEY`를 찾을 파일(서비스 전용, git 제외) |
| `SERVICE_LLM_TIMEOUT` | `60` | LLM 한 번 부를 때 기다리는 초(SDK가 2번 더 재시도) |
| `PGHOST`, `PGPORT` | `127.0.0.1`, `5435` | DB 위치 (`mixdb.connect`가 읽는다) |

API 키: 환경 변수 `ANTHROPIC_API_KEY`가 있으면 그것, 없으면 `SERVICE_ENV_FILE`에서 그 한 줄만 읽어
클라이언트에 바로 넘긴다. 시스템·사용자 환경 변수로 만들지 않는다(만들면 Claude Code가 구독 대신 유료 키를 쓴다).
키는 DB용 `.env`에 두지 않는다(compose 의 db 컨테이너까지 받게 된다). compose 에서는 `env_file: secrets/anthropic.env`로 서비스 컨테이너에만.
DB 비밀번호는 지금처럼 `pgpass.conf`.

## 질문 하나 바로 묻기 (진짜 LLM 호출, 돈이 든다)

```powershell
cd C:\Users\PC\podcast-dev
.venv\Scripts\python -m service --health                              # DB 접속·모델·키 있는지(값은 안 보임)
.venv\Scripts\python -m service "잠이 안 올 때 들을 만한 차분한 이야기"
.venv\Scripts\python -m service "연애 상담" --limit 3
```

첫 질문 전에 검색 준비(e5 모델 불러오기와 거르기 목록 계산)가 한 번 있다. 컨테이너에서 한 번 잰 값은 15.9초 = 모델 5.0초 + 거르기 목록 10.9초(out\ct_log.txt). 서버(아래)는 뜰 때 이 준비를 미리 하고, 끝나기 전 /health 는 503 이다.
결과 JSON이 화면에 나오고, 실패면 종료 코드 1.

## 서버 띄우기

```powershell
cd C:\Users\PC\podcast-dev
.venv\Scripts\python -m uvicorn service.app:app --host 127.0.0.1 --port 8000
```

다른 창에서:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ask -Method Post -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes('{"question": "잠이 안 올 때 들을 만한 이야기", "limit": 5}'))
```

- `POST /ask` 본문 `{"question": "...", "limit": 5}` → 200 + 약속 a. `limit`이 1~10 밖이거나 질문이 비면 422
- `GET /health` → DB(읽기 전용 접속, 최신 snapshot, `service_runs` 표 있는지)·모델·키 상태. 다 괜찮으면 200, 아니면 503
- 문서 화면: http://127.0.0.1:8000/docs

## 시험

진짜 LLM은 부르지 않는다(가짜 LLM, 가짜 API 클라이언트).

```powershell
$env:PODCAST_TEST_DB = "podcast_test"      # worktree 에서는 자기 시험 DB
.venv\Scripts\python -m unittest -v tests.test_service
```
