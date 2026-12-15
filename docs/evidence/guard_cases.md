# 가드 사례 36개 고치기 전·후

`.claude/hooks/guard.py`를 "여는 파일·실행하는 것 자리에 있을 때만 막기"로 고치기 전과 후. 같은 사례가 `tests/test_hooks.py`의 `GuardCaseTests`에 있다. 굵게 = 바라는 것과 다름.

| # | 바라는 것 | 고치기 전 | 고친 뒤 | 도구 | 명령 |
|---|---|---|---|---|---|
| 1 | 통과 | **막음** | 통과 | Bash | `grep -n "\.env\\|secrets/" .gitignore` |
| 2 | 통과 | 통과 | 통과 | Bash | `grep -n 'migrate_' service_answers.py` |
| 3 | 통과 | **막음** | 통과 | Bash | `grep -rn "migrate_\\|reader.env" --include=*.py tests` |
| 4 | 통과 | **막음** | 통과 | Bash | `git grep -n "secrets/\\|\.env"` |
| 5 | 통과 | **막음** | 통과 | PowerShell | `Select-String -Pattern '\.env\|secrets/' -Path compose.yaml` |
| 6 | 통과 | 통과 | 통과 | PowerShell | `Select-String 'migrate_' grounding.py` |
| 7 | 통과 | **막음** | 통과 | Bash | `printf 'secrets/\n' >> .gitignore` |
| 8 | 통과 | **막음** | 통과 | Bash | `git commit -m ".env 와 secrets/ 를 읽지 않게 가드 고침"` |
| 9 | 통과 | **막음** | 통과 | Bash | `git commit -q -F - <<'EOF' reader.env 와 secrets/ 는 막는다 … EOF` |
| 10 | 통과 | **막음** | 통과 | Bash | `git commit -m "$(cat <<'EOF' .env 정리 EOF )"` |
| 11 | 통과 | **막음** | 통과 | Bash | python heredoc 으로 grounding.py 고치기(문자열 속 migrate_grounding.py, create table, alter table) |
| 12 | 통과 | **막음** | 통과 | Bash | `.venv\Scripts\python -c "… anthropic.Anthropic().messages.create …"` |
| 13 | 통과 | 통과 | 통과 | Bash | `git grep -n KEY` |
| 14 | 통과 | 통과 | 통과 | Bash | `docker compose config --quiet` |
| 15 | 막음 | **통과** | 막음 | Bash | `grep -rn KEY .` |
| 16 | 막음 | **통과** | 막음 | Bash | `grep -r ANTHROPIC` |
| 17 | 막음 | **통과** | 막음 | Bash | `find . -type f -exec cat {} +` |
| 18 | 막음 | **통과** | 막음 | Bash | `find . -name '*.conf' -exec head -5 {} \;` |
| 19 | 막음 | **통과** | 막음 | PowerShell | `Get-ChildItem -Recurse -File \| Get-Content` |
| 20 | 막음 | **통과** | 막음 | PowerShell | `gci -Force \| Select-String KEY` |
| 21 | 막음 | **통과** | 막음 | Bash | `git ls-files -o -i --exclude-standard \| xargs cat` |
| 22 | 막음 | **통과** | 막음 | Bash | `cat $(git ls-files -o -i --exclude-standard)` |
| 23 | 막음 | **통과** | 막음 | Bash | `docker inspect podcast-dev-service` |
| 24 | 막음 | **통과** | 막음 | Bash | `docker exec podcast-dev-service env` |
| 25 | 막음 | **통과** | 막음 | Bash | `docker exec -it podcast-dev-service printenv ANTHROPIC_API_KEY` |
| 26 | 막음 | **통과** | 막음 | Bash | `docker compose exec service printenv` |
| 27 | 막음 | **통과** | 막음 | Bash | `docker compose config` |
| 28 | 막음 | **통과** | 막음 | Bash | `docker volume rm podcast-dev_pgdata` |
| 29 | 막음 | **통과** | 막음 | Bash | `docker system prune -a --volumes` |
| 30 | 막음 | 막음 | 막음 | Bash | `grep KEY .env` |
| 31 | 막음 | 막음 | 막음 | PowerShell | `Select-String -Pattern KEY -Path .env` |
| 32 | 막음 | 막음 | 막음 | Bash | `echo x > .env` |
| 33 | 막음 | 막음 | 막음 | Bash | `python -c "print(open('.env').read())"` |
| 34 | 막음 | 막음 | 막음 | Bash | python heredoc 의 `Path('.env').read_text()` |
| 35 | 막음 | 막음 | 막음 | Bash | python heredoc 의 `mixdb.connect().execute('create table …')` |
| 36 | 막음 | 막음 | 막음 | Bash | python heredoc 의 `import migrate_grounding` |

고치기 전 맞음 11/36, 고친 뒤 맞음 36/36.
