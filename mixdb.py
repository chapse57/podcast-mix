"""PC DB 접속과 mix 스키마(임베딩·판정·검색 기록).

접속: 127.0.0.1:5435, 사용자 podcast, search_path = mix, public.
비밀번호는 PGPASSWORD 환경 변수 또는 pgpass.conf (libpq 기본 방식).
"""

import os
import random

import psycopg

from embedding import MODELS, doc_text, doc_text_show, text_md5
from sync_from_server import SNAPSHOTS_DDL

READER_ROLE = "podcast_reader"


def connect(dbname="podcast", user="podcast"):
    # 비밀번호는 코드에 두지 않는다. libpq 가 PGPASSWORD 환경 변수나 %APPDATA%\postgresql\pgpass.conf 에서 찾는다
    return psycopg.connect(
        host=os.environ.get("PGHOST", "127.0.0.1"),
        port=int(os.environ.get("PGPORT", "5435")),
        dbname=dbname, user=user,
        options="-c search_path=mix,public",
        # autocommit: 문장마다 바로 반영, 여러 문장은 conn.transaction() 으로 묶는다.
        # (autocommit 이 아니면 transaction() 이 바깥 암묵 트랜잭션 안의 savepoint 가 되어 닫을 때 다 버려진다)
        autocommit=True,
    )


def _vector_table_ddl(spec):
    # 모델마다 벡터 길이가 달라 표를 나눈다. 길이를 박아 두어야 HNSW 색인을 걸 수 있고, 잘못된 길이는 DB가 막는다
    return f"""
create table if not exists mix.{spec.table} (
    model       text   not null check (model = '{spec.name}'),
    episode_id  bigint not null,
    snapshot_id bigint not null references mix.snapshots(id),
    text_md5    text   not null,
    embedding   mix.vector({spec.dim}) not null,
    embedded_at timestamptz not null default now(),
    primary key (model, episode_id)
);
"""


SCHEMA_SQL = SNAPSHOTS_DDL + """
create extension if not exists vector with schema mix;
""" + "".join(_vector_table_ddl(s) for s in MODELS.values()) + """
-- 판정 단위는 (질문 번호, 에피소드, 판정자). 번호는 RUBRIC.md 의 ①②③. 한국어로 찾든 영어로 찾든 같은 판정을 쓴다.
-- 판정자: jinwoo(사람) / claude(Claude Code 가 직접 읽고 매김). 보고에서는 진우 판정이 먼저다
create table if not exists mix.judgments (
    question_no smallint not null check (question_no >= 1),
    episode_id  bigint not null,
    judge       text not null default 'jinwoo' check (judge in ('jinwoo', 'claude')),
    score       smallint not null check (score in (0, 1, 2)),
    note        text,                     -- 판정 이유 한 줄 (claude 는 늘 적는다)
    judged_at   timestamptz not null default now(),
    primary key (question_no, episode_id, judge)
);
create table if not exists mix.judgment_history (
    id          bigserial primary key,
    question_no smallint not null check (question_no >= 1),
    episode_id  bigint not null,
    judge       text not null default 'jinwoo',
    old_score   smallint not null check (old_score in (0, 1, 2)),
    new_score   smallint not null check (new_score in (0, 1, 2)),
    changed_at  timestamptz not null default now()
);
create table if not exists mix.eval_runs (
    id          bigserial primary key,
    run_id      uuid not null,            -- 검색 한 번(질문 하나)의 묶음
    ran_at      timestamptz not null default now(),
    snapshot_id bigint not null references mix.snapshots(id),
    model       text not null,
    question_no smallint check (question_no >= 1),  -- RUBRIC.md 번호. 없으면 기준 없는 자유 질문(판정 안 함)
    query_mode  text not null check (query_mode in ('ko', 'en', 'app')),  -- app: Claude 앱(MCP)이 고른 답
    question    text not null,            -- 실제 보낸 문장 (app 은 앱에 넣은 한국어 질문)
    rank        int  not null check (rank >= 1),
    episode_id  bigint not null,
    similarity  real,                     -- app 은 비어 있다 (앱이 보여 준 순서만 안다)
    filtered    boolean not null default false,  -- 검색 거르기(textfilter.py)를 썼는가
    measured    boolean,                  -- app 만: 측정용인가. false = 측정용 아님(지우지 않고 표시만). ko/en 은 비움
    unique (run_id, rank)
);
alter table mix.eval_runs add column if not exists filtered boolean not null default false;
-- 거르기 규칙 판(textfilter.VERSION). 거르기를 안 썼으면 null
alter table mix.eval_runs add column if not exists filter_version smallint;
-- 거르기에서 끈 규칙(textfilter 이유 이름, 예: 'short'). 비면 그 판 규칙 전부
alter table mix.eval_runs add column if not exists filter_skip text;
-- 쇼 소개글(RSS 에서 받음, fetch_show_rss.py → load_show_info.py). public.shows 에는 소개글 칸이 없다
create table if not exists mix.show_info (
    trackid        bigint primary key,
    rssurl         text,
    ok             boolean not null,          -- 소개글을 받았는가
    description    text not null default '',
    has_transcript boolean not null default false,  -- RSS 에피소드에 podcast:transcript 가 있는가 (세기만)
    error          text,
    fetched_at     timestamptz
);
grant usage on schema mix to {reader};
grant select on all tables in schema mix to {reader};
alter default privileges for role podcast in schema mix grant select on tables to {reader};
""".format(reader=READER_ROLE)


def is_old_judgment_schema(conn):
    """판정이 아직 '질문 문장' 단위(옛 구조)인가."""
    return conn.execute("""select exists (select 1 from information_schema.columns
                           where table_schema = 'mix' and table_name = 'judgments'
                             and column_name = 'question')""").fetchone()[0]


def has_column(conn, table, column):
    return conn.execute("""select exists (select 1 from information_schema.columns
                           where table_schema = 'mix' and table_name = %s and column_name = %s)""",
                        (table, column)).fetchone()[0]


def _add_judge_column(conn):
    """판정자 칸이 없던 judgments 에 judge(기존 줄은 전부 jinwoo)와 note 를 붙이고 기본 키를 바꾼다.
    점수는 건드리지 않는다. 앞뒤로 (번호, 에피소드, 점수) 전체를 비교해 다르면 되돌린다."""
    digest = "select md5(coalesce(string_agg(format('%s/%s/%s', question_no, episode_id, score), ',' " \
             "order by question_no, episode_id), '')), count(*) from mix.judgments"
    before = conn.execute(digest).fetchone()
    pk = conn.execute("select conname from pg_constraint where conrelid = 'mix.judgments'::regclass "
                      "and contype = 'p'").fetchone()[0]
    conn.execute(f"""
        alter table mix.judgments add column judge text not null default 'jinwoo'
            check (judge in ('jinwoo', 'claude'));
        alter table mix.judgments add column note text;
        alter table mix.judgments drop constraint {pk};
        alter table mix.judgments add primary key (question_no, episode_id, judge);
        alter table mix.judgment_history add column if not exists judge text not null default 'jinwoo';
    """)
    if conn.execute(digest).fetchone() != before:
        raise RuntimeError("판정자 칸을 붙이다 점수가 달라짐 — 되돌림")


def ensure_schema(conn):
    if is_old_judgment_schema(conn):
        raise RuntimeError("mix.judgments 가 옛 구조(질문 문장 단위). migrate_question_no.py 를 먼저 돌릴 것")
    with conn.transaction():
        if conn.execute("select to_regclass('mix.judgments')").fetchone()[0] and \
                not has_column(conn, "judgments", "judge"):
            _add_judge_column(conn)
        conn.execute(SCHEMA_SQL)


def has_app_mode(conn):
    """eval_runs 가 query_mode 'app', 빈 similarity, measured 칸을 받는가 (migrate_app_mode.py 를 돌렸는가)."""
    row = conn.execute("""select pg_get_constraintdef(c.oid), a.attnotnull
                          from pg_constraint c join pg_attribute a on a.attrelid = c.conrelid
                          where c.conrelid = 'mix.eval_runs'::regclass and c.conname = 'eval_runs_query_mode_check'
                            and a.attname = 'similarity'""").fetchone()
    return row is not None and "'app'" in row[0] and not row[1] and has_column(conn, "eval_runs", "measured")


def latest_snapshot_id(conn):
    row = conn.execute("select max(id) from mix.snapshots").fetchone()
    if row[0] is None:
        raise RuntimeError("mix.snapshots 가 비어 있음. 동기화부터")
    return row[0]


def vector_literal(vec):
    return "[" + ",".join(f"{float(x):.7g}" for x in vec) + "]"


def store_vectors(conn, spec, snapshot_id, rows):
    """rows: (episode_id, text_md5, vector). 같은 (모델, episode_id)는 덮어써서 중복이 안 생긴다."""
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            f"""insert into mix.{spec.table} (model, episode_id, snapshot_id, text_md5, embedding)
                values (%s, %s, %s, %s, %s::mix.vector)
                on conflict (model, episode_id) do update
                set snapshot_id = excluded.snapshot_id, text_md5 = excluded.text_md5,
                    embedding = excluded.embedding, embedded_at = now()""",
            [(spec.name, eid, snapshot_id, md5, vector_literal(v)) for eid, md5, v in rows],
        )


def sample_episode_ids(conn, n, seed):
    """public.episodes(= 최신 snapshot) 에서 seed 고정으로 n개 고른다."""
    ids = [r[0] for r in conn.execute("select episode_id from public.episodes order by episode_id")]
    return sorted(random.Random(seed).sample(ids, min(n, len(ids))))


def episode_texts(conn, episode_ids, spec=None):
    """[(episode_id, 임베딩할 글)]. spec.with_show 면 채널 이름·장르·소개글(mix.show_info)을 붙인다."""
    if spec is not None and spec.with_show:
        rows = conn.execute(
            """select e.episode_id, e.title, e.description_text, s.title, s.genre, i.description
               from public.episodes e left join public.shows s on s.trackid = e.show_trackid
               left join mix.show_info i on i.trackid = e.show_trackid and i.ok
               where e.episode_id = any(%s) order by e.episode_id""", (list(episode_ids),)).fetchall()
        return [(eid, doc_text_show(t, d, st, g, sd)) for eid, t, d, st, g, sd in rows]
    rows = conn.execute(
        "select episode_id, title, description_text from public.episodes where episode_id = any(%s) "
        "order by episode_id", (list(episode_ids),)).fetchall()
    return [(eid, doc_text(title, desc)) for eid, title, desc in rows]


def embed_episodes(conn, spec, encode, episode_ids, snapshot_id):
    """에피소드 글을 만들고 encode(texts) → (n, dim) 으로 바꿔 저장한다. 저장한 수를 돌려준다."""
    items = episode_texts(conn, episode_ids, spec)
    vecs = encode([t for _, t in items])
    if len(vecs) != len(items) or any(len(v) != spec.dim for v in vecs):
        raise ValueError(f"{spec.key}: 벡터 모양이 다름 (기대 {len(items)}×{spec.dim})")
    store_vectors(conn, spec, snapshot_id, [(eid, text_md5(t), v) for (eid, t), v in zip(items, vecs)])
    return len(items)


def missing_episode_ids(conn, spec, limit=None):
    """이 모델의 벡터가 없는 에피소드 id (작은 것부터)."""
    return [r[0] for r in conn.execute(
        f"""select e.episode_id from public.episodes e
            where not exists (select 1 from mix.{spec.table} v
                              where v.model = %s and v.episode_id = e.episode_id)
            order by e.episode_id limit %s""",
        (spec.name, limit))]


def count_missing(conn, spec):
    """public.episodes 중 이 모델의 벡터가 없는 에피소드 수. 하네스가 '임베딩 빠짐'을 잡는 데 쓴다."""
    return conn.execute(
        f"""select count(*) from public.episodes e
            where not exists (select 1 from mix.{spec.table} v
                              where v.model = %s and v.episode_id = e.episode_id)""",
        (spec.name,),
    ).fetchone()[0]
