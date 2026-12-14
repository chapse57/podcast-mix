"""벡터가 없는 에피소드만 임베딩한다. 100개씩 저장하므로 끊겨도 다시 돌리면 이어진다.

사용: .venv\\Scripts\\python embed_all.py --model e5|qwen|e5_show [--db podcast]
e5_show 는 load_show_info.py 로 소개글을 넣은 뒤에 (소개글이 없는 채널은 이름·장르만 붙는다).
마지막 줄: `== 완료: <모델> 빠진 수 0 ==` 또는 `== 실패: ... ==`, 종료 코드 0/1.
"""

import argparse
import sys
import time

import mixdb
from embedding import encode_docs, get_spec, load_model

CHUNK = 100  # 이만큼 임베딩할 때마다 저장하고 한 줄 찍는다


def _log(msg):
    print(msg, flush=True)  # 파일로 돌려도 진행률이 바로 보이게


def embed_all(conn, spec, encode, chunk=CHUNK, log=_log):
    """encode(texts) → 벡터들. 새로 넣은 수를 돌려준다."""
    snap = mixdb.latest_snapshot_id(conn)
    todo = mixdb.count_missing(conn, spec)
    total = conn.execute("select count(*) from public.episodes").fetchone()[0]
    log(f"{spec.name}: 전체 {total}, 할 것 {todo} (snapshot {snap})")
    done, t0 = 0, time.perf_counter()
    while True:
        ids = mixdb.missing_episode_ids(conn, spec, limit=chunk)
        if not ids:
            break
        done += mixdb.embed_episodes(conn, spec, encode, ids, snap)
        el = time.perf_counter() - t0
        eta = el / done * (todo - done)
        log(f"  {done}/{todo}  {el / 60:.1f}분 지남, 남은 예상 {eta / 60:.1f}분")
    return done


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="e5 | qwen")
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    spec = get_spec(args.model)
    model = load_model(spec)
    with mixdb.connect(args.db) as conn:
        mixdb.ensure_schema(conn)
        if spec.with_show and not conn.execute("select count(*) from mix.show_info").fetchone()[0]:
            # 소개글 없이 만들면 '빠진 것만' 채우는 방식이라 나중에 소개글을 넣어도 다시 안 만든다
            print(f"== 실패: {spec.key} 는 소개글이 필요함. load_show_info.py 먼저 ==")
            return 1
        embed_all(conn, spec, lambda texts: encode_docs(model, spec, texts))
        missing = mixdb.count_missing(conn, spec)
    if missing:
        print(f"== 실패: {spec.key} 빠진 수 {missing} ==")
        return 1
    print(f"== 완료: {spec.key} 빠진 수 0 ==")
    return 0


if __name__ == "__main__":
    sys.exit(main())
