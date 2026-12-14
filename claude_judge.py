"""Claude Code 가 직접 읽고 매기는 판정(judge = 'claude')을 다루는 도구. API 를 부르지 않는다.

순서:
  1) cards  : 채점할 에피소드 카드(질문, 채널, 제목, 쇼노트 앞 400자 — judge.py 화면과 같음)를 JSON 으로 뽑는다.
              점수는 넣지 않는다(진우 점수를 보기 전에 매기려고).
  2) Claude Code 가 카드를 읽고 RUBRIC.md 기준으로 [{question_no, episode_id, score, note}] JSON 을 쓴다.
  3) save   : 그 JSON 을 judge='claude' 로 저장한다. 진우 판정은 건드리지 않는다.
              "ask_jinwoo": true 인 것(0점·2점이 갈릴 만한 것)은 이유 앞에 '[진우 확인]' 을 붙여
              judge.py --ask 로 진우에게 넘긴다.
  4) compare: 진우·claude 둘 다 매긴 것의 일치율과 어긋난 목록.

사용:
  .venv\\Scripts\\python claude_judge.py cards verify 파일.json   진우가 매긴 것 중 claude 판정이 없는 것
  .venv\\Scripts\\python claude_judge.py cards qwen 파일.json     Qwen 거르기 없음·지금 판 거르기 실행의 미판정
  .venv\\Scripts\\python claude_judge.py cards app 파일.json      측정용 앱 답 상위 5의 미판정
  .venv\\Scripts\\python claude_judge.py cards service 파일.json  RAG 서비스 답(service_answers.py)의 미판정
  .venv\\Scripts\\python claude_judge.py cards pending 파일.json  아무도 안 매긴 것 전부
  .venv\\Scripts\\python claude_judge.py save 파일.json [--skip-unknown]   검색 기록에 없는 것은 건너뜀
  .venv\\Scripts\\python claude_judge.py compare
"""

import argparse
import json
import sys
from pathlib import Path

import mixdb
from embedding import MODELS
from evaluation import (APP, ASK_TAG, CIRCLED, CLAUDE, JINWOO, SERVICE, episode_card, load_rubric,
                        pending_judgments, save_judgment)


def verify_targets(conn):
    """진우가 매겼고 claude 는 아직 안 매긴 (번호, 에피소드)."""
    return conn.execute("""select question_no, episode_id from mix.judgments j
                           where judge = 'jinwoo' and not exists (
                               select 1 from mix.judgments c where c.judge = 'claude'
                                 and c.question_no = j.question_no and c.episode_id = j.episode_id)
                           order by question_no, episode_id""").fetchall()


def qwen_targets(conn):
    """Qwen 의 거르기 없음·지금 판 거르기 실행에 나왔고 아무도 안 매긴 (번호, 에피소드)."""
    return pending_judgments(conn, model=MODELS["qwen3-0.6b"].name, plain_or_current=True)


def make_cards(conn, targets, rubric=None):
    """점수 없이 판정에 필요한 것만. judge.py 가 진우에게 보여 준 것과 같은 카드."""
    rubric = rubric or load_rubric()
    cards = []
    for no, eid in targets:
        card = episode_card(conn, eid)
        if card is None:
            continue
        show, title, desc = card
        q = rubric.get(no)
        cards.append({"question_no": no, "question_ko": q.ko, "question_en": q.en, "episode_id": eid,
                      "show": show, "title": title, "shownote": desc})
    return cards


def save_claude(conn, items, skip_unknown=False, out=print):
    """[{question_no, episode_id, score, note, ask_jinwoo?}] 를 claude 판정으로 저장. 저장한 수.
    ask_jinwoo 가 참이면 이유 앞에 ASK_TAG 를 붙인다(judge.py --ask 로 진우에게 넘김).
    검색 기록에 없는 (번호, 에피소드)는 오류. skip_unknown 이면 건너뛰고 알린다(미리 매긴 판정을 넣을 때)."""
    known = {tuple(r) for r in conn.execute(
        "select distinct question_no, episode_id from mix.eval_runs where question_no is not null")}
    n = 0
    with conn.transaction():
        for it in items:
            key = (int(it["question_no"]), int(it["episode_id"]))
            if key not in known:
                if skip_unknown:
                    out(f"건너뜀: 검색 기록에 없는 (번호, 에피소드) {key}")
                    continue
                raise ValueError(f"검색 기록에 없는 (번호, 에피소드): {key}")
            if it["score"] not in (0, 1, 2) or not str(it.get("note") or "").strip():
                raise ValueError(f"점수(0/1/2)와 이유가 필요함: {it}")
            note = (ASK_TAG if it.get("ask_jinwoo") else "") + it["note"].strip()
            save_judgment(conn, key[0], key[1], it["score"], judge=CLAUDE, note=note)
            n += 1
    return n


def agreement(conn):
    """진우·claude 둘 다 매긴 것: 개수, 점수 일치율, 0점 여부 일치율, 어긋난 목록."""
    rows = conn.execute(
        """select j.question_no, j.episode_id, coalesce(s.title, '(채널 없음)'), e.title, j.score, c.score, c.note
           from mix.judgments j
           join mix.judgments c on c.question_no = j.question_no and c.episode_id = j.episode_id
                                and c.judge = 'claude'
           left join public.episodes e on e.episode_id = j.episode_id
           left join public.shows s on s.trackid = e.show_trackid
           where j.judge = 'jinwoo'
           order by j.question_no, j.episode_id""").fetchall()
    n = len(rows)
    same = sum(1 for r in rows if r[4] == r[5])
    zero_same = sum(1 for r in rows if (r[4] == 0) == (r[5] == 0))
    mismatches = [{"question_no": r[0], "episode_id": r[1], "show": r[2], "title": r[3],
                   "jinwoo": r[4], "claude": r[5], "note": r[6]} for r in rows if r[4] != r[5]]
    return {"n": n, "exact": same / n if n else None, "zero": zero_same / n if n else None,
            "exact_count": same, "zero_count": zero_same, "mismatches": mismatches}


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cards")
    c.add_argument("which", choices=["verify", "qwen", "app", "service", "pending"])
    c.add_argument("out")
    s = sub.add_parser("save")
    s.add_argument("path")
    s.add_argument("--skip-unknown", action="store_true", help="검색 기록에 없는 (번호, 에피소드)는 건너뛰기")
    sub.add_parser("compare")
    args = ap.parse_args(argv)

    with mixdb.connect() as conn:
        mixdb.ensure_schema(conn)
        if args.cmd == "cards":
            targets = {"verify": verify_targets, "qwen": qwen_targets,
                       "app": lambda c: pending_judgments(c, mode=APP),
                       "service": lambda c: pending_judgments(c, mode=SERVICE),
                       "pending": pending_judgments}[args.which](conn)
            cards = make_cards(conn, targets)
            Path(args.out).write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"카드 {len(cards)}개 → {args.out}")
        elif args.cmd == "save":
            items = json.loads(Path(args.path).read_text(encoding="utf-8"))
            print(f"claude 판정 {save_claude(conn, items, args.skip_unknown)}개 저장")
            left = pending_judgments(conn)
            print(f"아무도 안 매긴 것 {len(left)}개" + (" → claude_judge.py cards pending 로 뽑아 Claude 에게" if left else ""))
        else:
            a = agreement(conn)
            if not a["n"]:
                print("둘 다 매긴 것이 없음")
                return 0
            print(f"둘 다 매긴 것 {a['n']}개: 점수 일치 {a['exact_count']}/{a['n']} ({a['exact']:.0%}), "
                  f"0점 여부 일치 {a['zero_count']}/{a['n']} ({a['zero']:.0%})")
            print("| 질문 | 채널 | 제목 | 진우 | claude | claude 이유 |")
            print("|---|---|---|---|---|---|")
            for m in a["mismatches"]:
                show, title = (str(x).replace("|", "\\|") for x in (m["show"], m["title"]))
                print(f"| {CIRCLED[m['question_no'] - 1]} | {show} | {title} | {m['jinwoo']} "
                      f"| {m['claude']} | {m['note']} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
