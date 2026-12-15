"""읽기 전용 에피소드 검색. search.py(--model e5 --filter)와 같은 순서를 내되, 어떤 쓰기도 하지 않는다.

- 접속: podcast_reader(읽기 전용 계정) + 세션도 default_transaction_read_only. 이중으로 쓰기를 막는다
- 순위 SQL 은 evaluation.search_with_vector 의 SELECT 와 같다. 그 함수는 mix.eval_runs 에 기록을 쓰므로 부를 수 없다.
  둘이 어긋나지 않는지는 tests/test_mcp.py 가 search.py 를 돌려 비교한다
- 거르기는 textfilter.excluded_episodes(v2) 그대로. 계산이 무거워 최신 snapshot 이 바뀔 때만 다시 한다
- 모델은 처음 쓸 때 한 번만 불러온다(동시에 와도 잠금으로 한 번). warm() 으로 미리 준비할 수 있다
- 들고 있던 연결이 서버 쪽에서 끊기면(DB 재시작) 한 번만 다시 연결해 그 검색을 다시 한다
"""

import logging
import os
import threading
import time

import psycopg

import mixdb
import textfilter
from embedding import encode_queries, get_spec, load_model

DEFAULT_LIMIT = 5
MAX_LIMIT = 10
SNIPPET_CHARS = 300
DB_ENV = "PODCAST_MCP_DB"   # 시험에서만 바꾼다. 기본은 podcast
log = logging.getLogger("service")

# evaluation.search_with_vector 의 SELECT 와 같다 (링크 칸만 더함)
SEARCH_SQL = """select e.episode_id, coalesce(s.title, '(채널 없음)'), e.title,
                   1 - (v.embedding <=> %s::mix.vector) as sim,
                   e.show_trackid, coalesce(e.raw->>'trackViewUrl', e.audio_url), e.description_text
            from mix.{table} v
            join public.episodes e on e.episode_id = v.episode_id
            left join public.shows s on s.trackid = e.show_trackid
            where v.model = %s and not (v.episode_id = any(%s::bigint[]))
            order by v.embedding <=> %s::mix.vector
            limit %s"""


def check_limit(limit):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit 은 1~{MAX_LIMIT} 정수 (받은 값: {limit!r})")
    return limit


def connect_readonly(dbname=None):
    conn = mixdb.connect(dbname or os.environ.get(DB_ENV, "podcast"), user=mixdb.READER_ROLE)
    conn.execute("set default_transaction_read_only = on")
    return conn


def snippet(description_text, boilerplate=frozenset(), chars=SNIPPET_CHARS):
    """홍보·링크·채널 되풀이 문장을 뺀 쇼노트 앞부분 (textfilter.clean_content)."""
    text = textfilter.clean_content(description_text, boilerplate)
    if len(text) <= chars:
        return text
    cut = text.rfind(" ", 0, chars + 1)
    return text[: cut if cut > chars // 2 else chars] + "…"


class Searcher:
    """모델·접속·거르기 목록을 한 번만 준비해 두고 검색한다. encode 를 주면 진짜 모델 대신 쓴다(시험용)."""

    def __init__(self, dbname=None, model="e5", encode=None):
        self.dbname = dbname
        self.spec = get_spec(model)
        self._encode = encode
        self._conn = None
        self._exclude = (None, None)  # (snapshot_id, {episode_id: 이유})
        self._lock = threading.Lock()
        self._model_lock = threading.Lock()

    def encode(self, text):
        if self._encode is None:
            with self._model_lock:
                if self._encode is None:          # 기다리는 동안 다른 쪽이 불러왔으면 그대로 쓴다
                    model = load_model(self.spec)
                    self._encode = lambda texts: encode_queries(model, self.spec, texts)
        return list(self._encode([text])[0])

    def warm(self):
        """모델과 거르기 목록을 미리 준비한다. {'model': 초, 'filter': 초, 'excluded': 뺀 수}"""
        t0 = time.perf_counter()
        self.encode("warm up")
        t1 = time.perf_counter()
        with self._lock:
            n = len(self._retry(lambda conn: self.excluded(conn)))
        t2 = time.perf_counter()
        return {"model": round(t1 - t0, 2), "filter": round(t2 - t1, 2), "excluded": n}

    def conn(self):
        if self._conn is None or self._conn.closed:
            self._conn = connect_readonly(self.dbname)
        return self._conn

    def excluded(self, conn):
        snap = mixdb.latest_snapshot_id(conn)
        if self._exclude[0] != snap:
            self._exclude = (snap, textfilter.excluded_episodes(conn))
        return self._exclude[1]

    def _boilerplate(self, conn, show_trackid, cache):
        if show_trackid not in cache:
            descs = [r[0] for r in conn.execute(
                "select description_text from public.episodes where show_trackid = %s", (show_trackid,))]
            cache[show_trackid] = textfilter.channel_boilerplate(descs)
        return cache[show_trackid]

    def _retry(self, work):
        """work(conn). 들고 있던 연결이 끊겨 있었으면(OperationalError 뒤 conn.broken) 한 번만 다시 연결해 다시 한다."""
        conn = self.conn()
        try:
            return work(conn)
        except psycopg.OperationalError as e:
            if not (conn.broken or conn.closed):
                raise
            log.warning("DB 연결이 끊겨 있어 한 번 다시 연결함: %s: %s", type(e).__name__,
                        str(e).strip().splitlines()[0] if str(e).strip() else "")
            self._conn = None
            return work(self.conn())

    def search_vector(self, qvec, limit=DEFAULT_LIMIT):
        """질문 벡터로 찾는다. [{rank, episode_id, channel, title, snippet, link, similarity}]"""
        check_limit(limit)
        with self._lock:
            return self._retry(lambda conn: self._search(conn, qvec, limit))

    def _search(self, conn, qvec, limit):
        exclude = self.excluded(conn)
        rows = conn.execute(SEARCH_SQL.format(table=self.spec.table),
                            (mixdb.vector_literal(qvec), self.spec.hf_name, list(exclude),
                             mixdb.vector_literal(qvec), limit)).fetchall()
        boiler = {}
        return [{"rank": rank, "episode_id": eid, "channel": show, "title": title,
                 "snippet": snippet(desc, self._boilerplate(conn, show_id, boiler)),
                 "link": link, "similarity": round(float(sim), 4)}
                for rank, (eid, show, title, sim, show_id, link, desc) in enumerate(rows, 1)]

    def search(self, query, limit=DEFAULT_LIMIT):
        check_limit(limit)
        query = (query or "").strip()
        if not query:
            raise ValueError("query 가 비어 있음")
        return self.search_vector(self.encode(query), limit)

    def close(self):
        if self._conn is not None:
            self._conn.close()
