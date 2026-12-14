"""서비스 답의 근거 검사. API 를 부르지 않는다.

서비스(service/ ask)가 고른 에피소드(mix.service_runs.picks)마다:
  1) 결과 밖 (코드): 고른 episode_id 가 그 실행의 검색 결과(candidates) 안에 있는가
  2) 근거 문장 (코드): picks 의 evidence 문장이 그 에피소드 제목·쇼노트에 원문 그대로 있는가
     (공백·따옴표 모양·대소문자·끝의 … 차이는 무시)
  3) 지어낸 소개 (claude 판정): 한국어 소개(intro_ko)가 쇼노트에 없는 말을 지어냈는가.
     claude_judge.py 처럼 Claude Code 가 카드를 읽고 매긴다. 판정마다 근거 문장(basis)과 이유(note)를 남긴다.
     판정 표는 mix.grounding_judgments (migrate_grounding.py, 진우가 실행)

대상: 기본은 채점에 넣은 서비스 실행(eval_runs 방식 service, service_answers.py). --all 이면 service_runs 전부.
실패한 실행(error 앞머리 llm:·db:·search: 무엇이든)은 picks 가 비어 있어 고른 것 0개로 센다.

순서:
  .venv\\Scripts\\python grounding.py check [--all]            표: 결과 밖·근거 문장·지어낸 소개 판정
  .venv\\Scripts\\python grounding.py cards 파일.json [--all]   지어낸 소개 판정이 없는 것의 카드(쇼노트 전문)
  (Claude Code 가 카드를 읽고 [{run_id, episode_id, made_up, basis, note}] JSON 을 쓴다.
   made_up: 쇼노트에 없는 말이 있으면 true. basis: true 면 지어낸 소개 구절, false 면 소개를 뒷받침하는 쇼노트 문장)
  .venv\\Scripts\\python grounding.py save 파일.json           judge = 'claude' 로 저장 (같은 것이 있으면 그대로 둠)
report.py 는 서비스 칸의 최근 실행에 대해 "결과 밖 n개, 지어낸 소개 n개" 를 보여 준다.
"""

import argparse
import json
import re
import sys
import unicodedata
import uuid
from pathlib import Path

import mixdb
from evaluation import CIRCLED, CLAUDE, JINWOO, SERVICE

JUDGES = (JINWOO, CLAUDE)


def has_service_runs(conn):
    return conn.execute("select to_regclass('mix.service_runs')").fetchone()[0] is not None


def has_grounding(conn):
    return conn.execute("select to_regclass('mix.grounding_judgments')").fetchone()[0] is not None


def norm(text):
    """근거 문장 맞추기용: NFKC, 따옴표 모양, 공백, 대소문자, 앞뒤 말줄임표 차이를 없앤다."""
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"[‘’´`]", "'", text)
    text = re.sub(r"[“”]", '"', text)
    text = " ".join(text.split()).casefold()
    return re.sub(r"^(?:…|\.\.\.)\s*|\s*(?:…|\.\.\.)$", "", text).strip()


def evidence_missing(evidence, title, shownote):
    """제목·쇼노트에 원문 그대로 없는 근거 문장들. 빈 문장은 없는 것으로 친다."""
    hay = norm(title) + "\n" + norm(shownote)
    return [e for e in evidence if not norm(e) or norm(e) not in hay]


def scope_run_ids(conn, all_runs=False):
    """검사할 서비스 실행 run_id 들 (오래된 것부터)."""
    if not has_service_runs(conn):
        return []
    if all_runs:
        return [r[0] for r in conn.execute("select run_id from mix.service_runs order by asked_at, id")]
    return [r[0] for r in conn.execute(
        """select s.run_id from mix.service_runs s
           where exists (select 1 from mix.eval_runs r where r.run_id = s.run_id and r.query_mode = %s)
           order by s.asked_at, s.id""", (SERVICE,))]


def pick_rows(conn, run_ids):
    """실행들의 picks 를 한 줄씩. 판정은 진우 것이 먼저, 없으면 claude 것.
    [{run_id, question, question_no, rank, episode_id, channel, title, intro_ko, evidence, inside,
      shownote, db_title, exists, made_up, judge, basis, note}]"""
    if not run_ids or not has_service_runs(conn):
        return []
    judged = ("""left join lateral (select g.made_up, g.judge, g.basis, g.note from mix.grounding_judgments g
                                    where g.run_id = s.run_id and g.episode_id = (p.v->>'episode_id')::bigint
                                    order by (g.judge = 'jinwoo') desc limit 1) g on true"""
              if has_grounding(conn) else
              "left join lateral (select null::boolean as made_up, null::text as judge, null::text as basis, "
              "null::text as note) g on true")
    rows = conn.execute(
        f"""select s.run_id, s.question,
                   (select min(r.question_no) from mix.eval_runs r where r.run_id = s.run_id),
                   p.n, (p.v->>'episode_id')::bigint, p.v->>'channel', p.v->>'title', coalesce(p.v->>'intro_ko', ''),
                   coalesce(p.v->'evidence', '[]'::jsonb),
                   (p.v->>'episode_id')::bigint = any(s.candidates),
                   coalesce(e.description_text, ''), coalesce(e.title, ''), e.episode_id is not null,
                   g.made_up, g.judge, g.basis, g.note
            from mix.service_runs s
            cross join lateral jsonb_array_elements(s.picks) with ordinality as p(v, n)
            left join public.episodes e on e.episode_id = (p.v->>'episode_id')::bigint
            {judged}
            where s.run_id = any(%s::uuid[])
            order by s.asked_at, s.id, p.n""", ([str(x) for x in run_ids],)).fetchall()
    out = []
    for (run_id, question, no, rank, eid, channel, title, intro, evidence, inside, shownote, db_title, exists,
         made_up, judge, basis, note) in rows:
        evidence = [str(x) for x in evidence] if isinstance(evidence, list) else []
        out.append({"run_id": run_id, "question": question, "question_no": no, "rank": rank, "episode_id": eid,
                    "channel": channel, "title": title, "intro_ko": intro, "evidence": evidence,
                    "inside": bool(inside), "shownote": " ".join(shownote.split()), "db_title": db_title,
                    "exists": exists,
                    "evidence_missing": evidence_missing(evidence, db_title, shownote) if exists else evidence,
                    "made_up": made_up, "judge": judge, "basis": basis, "note": note})
    return out


def summarize(conn, run_ids):
    """{'runs', 'picks', 'outside', 'evidence_bad', 'made_up', 'unjudged', 'no_record', 'table'}.
    no_record: run_ids 중 service_runs 에 없는 실행 수. table: 판정 표가 있는가(없으면 made_up 은 셀 수 없음)."""
    rows = pick_rows(conn, run_ids)
    recorded = {r["run_id"] for r in rows}
    if has_service_runs(conn) and run_ids:
        recorded |= {r[0] for r in conn.execute("select run_id from mix.service_runs where run_id = any(%s::uuid[])",
                                                ([str(x) for x in run_ids],))}
    return {"runs": len(run_ids), "picks": len(rows),
            "outside": sum(not r["inside"] for r in rows),
            "evidence_bad": sum(bool(r["evidence_missing"]) or not r["evidence"] for r in rows),
            "made_up": sum(r["made_up"] is True for r in rows),
            "unjudged": sum(r["made_up"] is None for r in rows),
            "no_record": sum(1 for x in run_ids if x not in recorded),
            "table": has_grounding(conn)}


def summary_line(s):
    made_up = (f"지어낸 소개 {s['made_up']}개" + (f" (판정 안 함 {s['unjudged']}개)" if s["unjudged"] else "")
               if s["table"] else "지어낸 소개 ?개 (판정 표 없음: 진우가 migrate_grounding.py)")
    line = (f"결과 밖 {s['outside']}개, {made_up}, 근거 문장이 쇼노트에 없음 {s['evidence_bad']}개 "
            f"(실행 {s['runs']}개, 고른 것 {s['picks']}개)")
    if s["no_record"]:
        line += f", service_runs 기록 없는 실행 {s['no_record']}개"
    return line


def cell(text):
    return " ".join(str(text if text is not None else "").split()).replace("|", "\\|")


def print_check(conn, run_ids, out=print):
    rows = pick_rows(conn, run_ids)
    out("## 서비스 근거 검사")
    if not rows:
        out("검사할 서비스 답이 없음 (service_answers.py 부터)")
        return summarize(conn, run_ids)
    out("| 시각·질문 | 순위 | 채널 | 제목 | 결과 | 근거 문장 | 지어낸 소개 | 판정 근거 |")
    out("|---|---|---|---|---|---|---|---|")
    for r in rows:
        q = CIRCLED[r["question_no"] - 1] if r["question_no"] else cell(r["question"])[:20]
        ev = ("없음" if not r["evidence"] else
              f"{len(r['evidence']) - len(r['evidence_missing'])}/{len(r['evidence'])} 있음")
        if r["made_up"] is None:
            mu = "?"
        else:
            mu = ("**지어냄**" if r["made_up"] else "아님") + ("" if r["judge"] == JINWOO else "*")
        basis = f"{cell(r['basis'])} — {cell(r['note'])}" if r["basis"] else ""
        out(f"| {q} {str(r['run_id'])[:8]} | {r['rank']} | {cell(r['channel'])} | {cell(r['title'])} "
            f"| {'안' if r['inside'] else '**밖**'} | {ev} | {mu} | {basis} |")
    s = summarize(conn, run_ids)
    out("")
    out("* = claude 판정. " + summary_line(s))
    return s


def make_cards(conn, run_ids):
    """지어낸 소개 판정이 없는 pick 의 카드. 쇼노트는 전문(공백만 정리)."""
    return [{"run_id": str(r["run_id"]), "episode_id": r["episode_id"], "question": r["question"],
             "show": r["channel"], "title": r["db_title"] or r["title"], "shownote": r["shownote"],
             "intro_ko": r["intro_ko"], "evidence": r["evidence"], "inside_candidates": r["inside"]}
            for r in pick_rows(conn, run_ids) if r["made_up"] is None and r["exists"]]


def save(conn, items, judge=CLAUDE):
    """[{run_id, episode_id, made_up, basis, note}] 저장. 같은 (실행, 에피소드, 판정자)가 있으면 그대로 둔다.
    그 실행의 picks 에 없는 것, made_up 이 참/거짓이 아닌 것, basis·note 가 빈 것은 오류(하나도 저장 안 함).
    저장한 수."""
    if not has_grounding(conn):
        raise SystemExit("mix.grounding_judgments 가 없음. 진우가 먼저: .venv\\Scripts\\python migrate_grounding.py")
    if judge not in JUDGES:
        raise ValueError(f"판정자: {JUDGES}")
    n = 0
    with conn.transaction():
        for it in items:
            run_id, eid = uuid.UUID(str(it["run_id"])), int(it["episode_id"])
            row = conn.execute(
                """select p.v->>'intro_ko' from mix.service_runs s
                   cross join lateral jsonb_array_elements(s.picks) p(v)
                   where s.run_id = %s and (p.v->>'episode_id')::bigint = %s limit 1""", (run_id, eid)).fetchone()
            if row is None:
                raise ValueError(f"그 실행의 picks 에 없음: {run_id} {eid}")
            if not isinstance(it.get("made_up"), bool):
                raise ValueError(f"made_up 은 true/false: {it}")
            basis, note = (str(it.get(k) or "").strip() for k in ("basis", "note"))
            if not basis or not note:
                raise ValueError(f"판정 근거 문장(basis)과 이유(note)가 필요함: {it}")
            cur = conn.execute(
                """insert into mix.grounding_judgments (run_id, episode_id, judge, made_up, basis, note, intro_ko)
                   values (%s, %s, %s, %s, %s, %s, %s) on conflict do nothing""",
                (run_id, eid, judge, it["made_up"], basis, note, row[0] or ""))
            n += cur.rowcount
    return n


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--all", action="store_true", help="채점에 안 넣은 서비스 실행까지 전부")
    k = sub.add_parser("cards")
    k.add_argument("out")
    k.add_argument("--all", action="store_true")
    s = sub.add_parser("save")
    s.add_argument("path")
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        if not has_service_runs(conn):
            print("mix.service_runs 가 없음. 진우가 먼저: .venv\\Scripts\\python migrate_service.py")
            return 1
        if args.cmd == "check":
            print_check(conn, scope_run_ids(conn, args.all))
        elif args.cmd == "cards":
            cards = make_cards(conn, scope_run_ids(conn, args.all))
            Path(args.out).write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"카드 {len(cards)}개 → {args.out}")
        else:
            items = json.loads(Path(args.path).read_text(encoding="utf-8"))
            print(f"근거 판정 {save(conn, items)}개 저장")
            print(summary_line(summarize(conn, scope_run_ids(conn))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
