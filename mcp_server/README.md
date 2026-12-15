# 팟캐스트 믹스 MCP 서버

MCP(Model Context Protocol, Claude 앱이 바깥 도구를 부르는 약속)로 Claude 데스크톱 앱에 검색 도구를 붙인다.

- 도구 1개 `search_episodes(query, limit=5)`: `query`는 영어 문장, `limit`은 1~10
- 한국어 질문은 Claude 앱이 영어로 바꿔 넘긴다. 도구는 후보만 돌려주고, 답은 Claude 앱이 만든다
- 검색: e5 + 거르기 v2. `search.py 문장 --model e5 --lang en --filter`와 순서가 같다(시험으로 확인)
- 돌려주는 것: 채널, 제목, 쇼노트 앞부분 300자(홍보·링크 문장 뺀 것), 에피소드 링크(Apple 팟캐스트), 유사도
- DB는 읽기 전용 계정 `podcast_reader`로만, 세션도 읽기 전용. `mix.eval_runs` 기록도 하지 않는다
- 호출 기록: 부를 때마다 `mcp_server/calls.log`에 JSON 한 줄(시각, query, limit, 돌려준 순위·episode_id, 걸린 ms).
  검색이 실패하면 `error`. git에 올리지 않는다. 기록이 실패해도 검색은 된다. 위치는 환경 변수 `PODCAST_MCP_LOG`로 바꿀 수 있다
  - 위치는 작업 폴더와 무관한 절대 경로다. 서버가 뜰 때 stderr에 `[podcast-mix] 호출 기록: <경로>`, 기록이 실패하면 `[podcast-mix] calls.log 기록 실패 ...` 한 줄.
    앱에서는 `%LOCALAPPDATA%\Claude\Logs\mcp-server-podcast-mix.log`에서 보인다
  - 코드를 고친 뒤에는 앱을 완전히 끄고(트레이 아이콘까지) 다시 켜야 새 코드로 뜬다

## 앱에 등록 (main에 합친 뒤, 원래 폴더 기준)

1. 컨테이너 `podcast-dev-db`가 떠 있어야 한다
2. Claude 데스크톱 앱 → 설정 → 개발자 → 설정 편집(Edit Config). `claude_desktop_config.json`이 열린다
3. `claude_desktop_config.example.json`의 `"podcast-mix": {...}`를 그 파일의 `mcpServers` 안에 넣는다
   (`mcpServers`가 이미 있으면 그 안에 한 항목으로 더한다. 파일을 통째로 바꾸지 않는다)
4. 앱을 완전히 끄고(트레이 아이콘에서 종료) 다시 켠다. 도구 목록에 `search_episodes`가 보이면 된다
5. 서버가 켜지면 뒤에서 e5 모델과 거르기 목록을 미리 준비한다(서비스 컨테이너에서 한 번 잰 같은 준비는 15.9초 = 모델 5.0초 + 거르기 목록 10.9초).
   준비가 끝나기 전에 온 질문은 그 준비가 끝나기를 기다린다(모델은 한 번만 불러온다). 준비가 실패해도 첫 질문 때 다시 한다

비밀번호는 `%APPDATA%\postgresql\pgpass.conf`의 `podcast_reader` 줄을 libpq가 찾는다. 설정 조각에 넣지 않는다.

## 직접 확인

```powershell
cd C:\Users\PC\podcast-dev
.venv\Scripts\python -m unittest -v tests.test_mcp
```
