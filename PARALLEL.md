# 병렬 작업

에이전트 두 개가 각자 git worktree(같은 저장소를 다른 폴더·다른 브랜치로 꺼낸 것)에서 따로 일한다.
main에 합치는 것은 진우만 한다.

## 누가 어디서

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

## 공통 규칙

1. 자기 파일만 고친다. 위 표에 없는 파일(`search.py`, `textfilter.py`, `mixdb.py`, `tests/pgtest.py`, `requirements.txt`, `PARALLEL.md` 등)을 고쳐야 하면 **멈추고 보고**한다
2. 상대 에이전트 파일을 고쳐야 할 때도 멈추고 보고한다
3. 시험 DB는 자기 것만 쓴다. `podcast`는 읽기만, `podcast_test`와 상대 시험 DB는 건드리지 않는다
4. 새 패키지가 필요하면 멈추고 보고한다. `.venv`는 세 폴더가 같이 쓰므로 `pip install`은 진우가 한다
5. worktree 폴더에서 `docker compose`를 쓰지 않는다. compose 프로젝트 이름이 폴더 이름을 따라가서 빈 DB를 새로 만들거나 기존 컨테이너를 다시 만들 수 있다. 컨테이너는 원래 폴더에서만 다룬다
6. main에 합치기, push, 브랜치 지우기는 하지 않는다. 진우가 한다
7. 완료 기준은 `CLAUDE.md`와 같다: 자기 폴더에서 시험 전체 통과 출력 + 바꾼 파일 목록 + 남은 것

## 폴더 설정 (진우가 한 번만, 이미 되어 있음)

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
