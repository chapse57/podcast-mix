"""RAG 서비스(service/ 의 ask) 답을 채점에 넣는다. 진우가 실행한다(진짜 LLM 을 부른다).

RUBRIC.md 질문(기본 전부)을 한국어 문장 그대로 ask(질문, limit) 에 넣고,
고른 에피소드(picks)를 mix.eval_runs 에 방식 service 로 기록한다:
  run_id = ask 의 run_id(mix.service_runs 와 같음), 순위 = picks 순서, similarity 는 비움,
  모델 e5, 거르기 v2, 사본 = 그 실행이 검색한 사본(service_runs.snapshot_id, 없으면 최신).
실패한 답(error)이나 고른 것이 없는 답은 기록하지 않고 이유만 보여 준다.
고른 것이 그 실행의 검색 결과(candidates) 밖이면 '결과 밖'으로 표시한다(grounding.py 가 자세히 본다).
ask 는 PARALLEL.md 2회차 약속 a 의 모양만 믿는다. 서비스가 쓰는 DB 와 --db 가 같아야 한다(기본 podcast).

사용:
  .venv\\Scripts\\python service_answers.py                 ①②③ 을 물어 기록
  .venv\\Scripts\\python service_answers.py --questions 2   2번만
  .venv\\Scripts\\python service_answers.py --dry           묻고 보여 주기만 (eval_runs 에 쓰지 않음.
                                                              service_runs 기록은 서비스가 한다)
그다음: report.py (서비스 칸), judge.py / claude_judge.py cards pending (점수), grounding.py (근거 검사)
"""

import argparse
import sys
import uuid

import mixdb
from embedding import get_spec
from evaluation import SERVICE, load_rubric, pending_judgments, record_service_run

MODEL = "e5"
FILTER_VERSION = 2
DEFAULT_LIMIT = 5


def load_ask():
    """service/pipeline.py 의 ask. 없으면 알려 주고 멈춘다(시험은 가짜 ask 를 넘긴다)."""
    try:
        from service.pipeline import ask
    except ImportError as e:
        raise SystemExit(f"서비스(service/pipeline.py 의 ask)를 불러오지 못함: {e}")
    return ask


def call_ask(ask, question, limit):
    """ask 는 실패해도 예외를 던지지 않기로 했지만(약속 a), 던지면 error 로 바꿔 다음 질문으로 간다.
    ValueError 는 약속대로 입력이 잘못된 것(빈 질문, limit 1~10 밖)이라 따로 적는다.
    error 앞머리는 llm:·db:·search: 등 무엇이든 실패로 친다(앞머리로 가르지 않는다)."""
    try:
        res = ask(question, limit)
    except ValueError as e:
        return {"run_id": None, "picks": [], "candidates": [], "note": None,
                "error": f"입력 오류(빈 질문·limit 범위): {e}"}
    except Exception as e:  # noqa: BLE001 — 질문 하나가 죽어도 나머지는 돈다
        return {"run_id": None, "picks": [], "candidates": [], "note": None, "error": f"ask 예외: {e!r}"}
    if not isinstance(res, dict):
        return {"run_id": None, "picks": [], "candidates": [], "note": None,
                "error": f"ask 가 dict 가 아닌 것을 돌려줌: {type(res).__name__}"}
    return res


def service_row(conn, run_id):
    """mix.service_runs 의 (snapshot_id, candidates) 또는 None (기록이 실패했거나 표가 없을 때)."""
    if conn.execute("select to_regclass('mix.service_runs')").fetchone()[0] is None:
        return None
    return conn.execute("select snapshot_id, candidates from mix.service_runs where run_id = %s",
                        (run_id,)).fetchone()


def cell(text):
    return " ".join(str(text if text is not None else "").split()).replace("|", "\\|")


def run(conn, numbers, ask, limit=DEFAULT_LIMIT, save=True, out=print, rubric=None):
    """돌려주는 값: {'asked', 'saved', 'skipped', 'errors', 'empty', 'outside', 'no_record'}"""
    rubric = rubric or load_rubric()
    spec = get_spec(MODEL)
    stats = dict.fromkeys(("asked", "saved", "skipped", "errors", "empty", "outside", "no_record"), 0)
    for no in numbers:
        q = rubric.get(no)
        out("")
        out(f"## {q.label}")
        if not (q.ko or "").strip():                    # ask 는 빈 질문에 ValueError(422). 묻지 않는다
            stats["errors"] += 1
            out("기록 안 함: 한국어 질문이 비었음 (RUBRIC.md 확인)")
            continue
        res = call_ask(ask, q.ko, limit)
        stats["asked"] += 1
        meta = [f"run_id {res.get('run_id')}", f"모델 {res.get('model')}", f"{res.get('elapsed_ms')}ms"]
        tokens = res.get("tokens") or {}
        if tokens:
            meta.append(f"토큰 입력 {tokens.get('input')} · 출력 {tokens.get('output')}")
        out(" · ".join(meta))
        if res.get("search_queries"):
            out("검색어: " + " / ".join(res["search_queries"]))
        if res.get("note"):
            out(f"안내: {res['note']}")
        if res.get("error"):
            stats["errors"] += 1
            out(f"기록 안 함: 실패 — {res['error']}")
            continue
        picks = [p for p in res.get("picks") or [] if p.get("episode_id") is not None]
        if not picks:
            stats["empty"] += 1
            out("기록 안 함: 고른 것이 없음")
            continue
        try:
            run_id = uuid.UUID(str(res.get("run_id")))
        except ValueError:
            stats["errors"] += 1
            out(f"기록 안 함: run_id 가 uuid 가 아님 ({res.get('run_id')!r})")
            continue
        row = service_row(conn, run_id)
        candidates = set(row[1] if row else res.get("candidates") or [])
        out("| 순위 | 채널 | 제목 | episode_id | 검색 결과 | 소개 |")
        out("|---|---|---|---|---|---|")
        for rank, p in enumerate(picks, 1):
            inside = int(p["episode_id"]) in candidates
            stats["outside"] += not inside
            out(f"| {rank} | {cell(p.get('channel'))} | {cell(p.get('title'))} | {p['episode_id']} "
                f"| {'안' if inside else '**결과 밖**'} | {cell(p.get('intro_ko'))} |")
        if row is None:
            stats["no_record"] += 1
            out("주의: mix.service_runs 에 이 run_id 기록이 없음 (근거 검사는 ask 가 돌려준 candidates 로 못 함)")
        if not save:
            continue
        if record_service_run(conn, spec, no, q.ko, run_id, [int(p["episode_id"]) for p in picks],
                              FILTER_VERSION, row[0] if row else None):
            stats["saved"] += 1
            out(f"기록함: {len(picks)}개 (방식 {SERVICE}, {spec.key}, 거르기 v{FILTER_VERSION})")
        else:
            stats["skipped"] += 1
            out("기록 안 함: 같은 run_id 가 이미 있음")
    out("")
    out(f"물음 {stats['asked']}개, 기록 {stats['saved']}개, 실패 {stats['errors']}개, 고른 것 없음 {stats['empty']}개, "
        f"결과 밖 {stats['outside']}개" + (f", service_runs 기록 없음 {stats['no_record']}개" if stats["no_record"] else ""))
    return stats


def main(argv=None, ask=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", type=int, nargs="+", metavar="번호", help="RUBRIC.md 번호 (기본: 전부)")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="ask 의 limit (1~10)")
    ap.add_argument("--dry", action="store_true", help="묻고 보여 주기만, eval_runs 에 쓰지 않음")
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    if not 1 <= args.limit <= 10:
        ap.error("--limit 은 1~10")
    rubric = load_rubric()
    numbers = args.questions or [q.no for q in rubric.questions]
    for no in numbers:
        rubric.get(no)                        # 없는 번호면 묻기 전에 멈춘다
    ask = ask or load_ask()
    with mixdb.connect(args.db) as conn:
        stats = run(conn, numbers, ask, args.limit, save=not args.dry, rubric=rubric)
        if stats["saved"]:
            print(f"서비스 답 중 미판정 {len(pending_judgments(conn, mode=SERVICE))}개 "
                  "→ judge.py 또는 claude_judge.py cards pending, 근거 검사는 grounding.py")
    return 1 if stats["errors"] and not stats["saved"] else 0


if __name__ == "__main__":
    sys.exit(main())
