#!/usr/bin/env bash
# 서버에서 운영 DB 덤프를 떠서 ~/devcopy 에 둔다. PC의 sync_from_server.py 가 `ssh -t` 로 부른다.
# 사용: bash ~/devcopy_dump.sh <compose.yaml 경로> <DB 사용자> <DB 이름>
# 기계가 읽는 줄: COUNT <표> <행수> / FILE <경로> / BYTES <크기> / MD5 <값>. 실패하면 ERROR <이유>, 종료 코드 1.
set -euo pipefail

COMPOSE=${1:?compose.yaml 경로가 필요함}
DB_USER=${2:-podcast}
DB_NAME=${3:-podcast}
OUT_DIR="$HOME/devcopy"
KEEP=3

COUNT_SQL="select table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from public.%I', table_name), false, true, '')))[1]::text::bigint from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1"

TMP=""
fail() {
    echo "ERROR $*"
    [ -n "$TMP" ] && rm -f "$TMP"
    exit 1
}
trap 'fail "명령 실패 (줄 $LINENO)"' ERR

db() { sudo docker compose -f "$COMPOSE" exec -T db "$@"; }
count_rows() { db psql -U "$DB_USER" -d "$DB_NAME" -X -v ON_ERROR_STOP=1 -At -F ' ' -c "$COUNT_SQL"; }

# sudo 비밀번호는 여기서 한 번만 묻는다
sudo -v || fail "sudo 인증 실패"

mkdir -p "$OUT_DIR"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
FILE="$OUT_DIR/podcast-$STAMP.dump"
TMP="$FILE.part"

BEFORE=$(count_rows) || fail "덤프 전 행 수 세기 실패"
[ -n "$BEFORE" ] || fail "public 표가 없음"

db pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "$TMP" || fail "pg_dump 실패"
[ -s "$TMP" ] || fail "덤프 파일이 비어 있음"

db pg_restore --list < "$TMP" > /dev/null || fail "pg_restore --list 실패 (덤프가 깨짐)"

AFTER=$(count_rows) || fail "덤프 후 행 수 세기 실패"
if [ "$BEFORE" != "$AFTER" ]; then
    fail "덤프 전후 행 수가 다름 (수집 중이었음). 잠시 뒤 다시 돌릴 것"
fi

mv "$TMP" "$FILE"
TMP=""

while read -r table rows; do
    [ -n "$table" ] && echo "COUNT $table $rows"
done <<< "$AFTER"
echo "FILE $FILE"
echo "BYTES $(stat -c %s "$FILE")"
echo "MD5 $(md5sum "$FILE" | cut -d' ' -f1)"

# 최근 덤프 3개만 남긴다 (이름에 UTC 시각이 들어 있어 이름순 = 시간순)
ls -1 "$OUT_DIR"/podcast-*.dump | sort | head -n -"$KEEP" | while read -r old; do rm -f "$old"; done
exit 0
