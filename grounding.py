"""서비스 답의 근거 검사. API 를 부르지 않는다.

서비스(service/ ask)가 고른 에피소드(mix.service_runs.picks)마다:
  1) 결과 밖 (코드): 고른 episode_id 가 그 실행의 검색 결과(candidates) 안에 있는가
  2) 근거 문장 (코드): picks 의 evidence 문장이 그 에피소드 제목·쇼노트에 원문 그대로 있는가
     (공백·따옴표 모양·대소문자·끝의 … 차이는 무시)
  3) 지어낸 소개 (claude 판정): 한국어 소개(intro_ko)가 쇼노트에 없는 말을 지어냈는가.
     claude_judge.py 처럼 Claude Code 가 카드를 읽고 매긴다. 판정마다 근거 문장(basis)과 이유(note)를 남긴다.
     판정 표는 mix.grounding_judgments (migrate_grounding.py, 진우가 실행)

지어냄 기준 (진우 확정 12/15, RUBRIC.md "지어낸 소개" 와 같음):
  - 에피소드의 내용이나 분위기(차분하다, 편안하다, 웃기다 등)에 대한 주장 중 쇼노트에 근거가 없는 것은 "지어냄"
  - 번역이 쇼노트의 뜻을 바꾼 것도 "지어냄"
  - 에피소드의 성질을 말하지 않는 추천 문구("~할 때 들어 볼 만하다")는 세지 않음
  지어냄이면 basis 는 지어낸 소개 문장(소개 안에 그대로 있어야 함), note 는 왜 지어냄인지(쇼노트와 무엇이 다른지).

대상: 기본은 채점에 넣은 서비스 실행(eval_runs 방식 service, service_answers.py). --all 이면 service_runs 전부.
실패한 실행(error 앞머리 llm:·db:·search: 무엇이든)은 picks 가 비어 있어 고른 것 0개로 센다.

순서:
  .venv\\Scripts\\python grounding.py check [--all]            표: 결과 밖·근거 문장·지어낸 소개 판정
  .venv\\Scripts\\python grounding.py cards 파일.json [--all]   지어낸 소개 판정이 없는 것의 카드(쇼노트 전문)
  (Claude Code 가 카드를 읽고 [{run_id, episode_id, made_up, basis, note}] JSON 을 쓴다.
   made_up: 위 기준으로 지어냄이면 true. basis: true 면 지어낸 소개 문장, false 면 소개를 뒷받침하는 쇼노트 문장)
  .venv\\Scripts\\python grounding.py save 파일.json           judge = 'claude' 로 저장 (같은 것이 있으면 그대로 둠)
실행 고르기 (check·cards·review·agree 공통, select_runs 하나로): 없으면 채점 실행 전부, --all 전부,
  --latest 질문마다 가장 최근 채점 실행 하나, --run RUN_ID앞자리 ... 그 실행들.
  판정 묶음(bundle_rows) = 고른 실행들의 소개 전부. review 표와 cards 는 같은 옵션이면 같은 묶음이다
  (cards 는 그 중 claude 판정이 아직 없는 것만).
진우 확인 (판정 대상: 질문마다 최근 실행 → --latest):
  .venv\\Scripts\\python grounding.py cards out\\cards.json --latest  → Claude 판정 → save
  .venv\\Scripts\\python grounding.py review [out\\grounding_review.md] [--latest | --all | --run RUN_ID앞자리 ...]
      진우용 표(번호·질문·채널·제목·한국어 소개·근거 쇼노트 문장·쇼노트 원문·진우 판정 빈칸). claude 판정·이유는 넣지 않는다.
      번호 → (run_id, episode_id) 는 옆 파일 grounding_review.keys.json 에
  .venv\\Scripts\\python grounding.py agree [out\\grounding_review.md] [--latest]  진우가 채운 표를 claude 판정과 비교해
      일치 수. 실행 고르기 옵션을 주면 표의 묶음이 그 묶음과 같은지 먼저 보고, 다르면 멈춘다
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


def latest_run_ids(conn):
    """채점에 넣은 서비스 실행 중 질문(번호)마다 가장 최근 것 하나. 질문 번호 순."""
    if not has_service_runs(conn):
        return []
    return [r[0] for r in conn.execute(
        """select run_id from (
               select distinct on (q.no) q.no, s.run_id from mix.service_runs s
               cross join lateral (select min(r.question_no) as no from mix.eval_runs r
                                   where r.run_id = s.run_id and r.query_mode = %s) q
               where q.no is not null
               order by q.no, s.asked_at desc, s.id desc) t
           order by no""", (SERVICE,))]


def select_runs(conn, all_runs=False, latest=False, runs=()):
    """review·cards·agree·check 가 함께 쓰는 실행 고르기. runs(run_id 앞자리) > latest > all_runs > 채점 실행 전부."""
    if runs:
        return pick_run_ids(conn, runs)
    if latest:
        return latest_run_ids(conn)
    return scope_run_ids(conn, all_runs)


def bundle_rows(conn, run_ids):
    """판정 묶음: 그 실행들의 picks 중 DB 에 있는 에피소드 전부. review 표와 cards 가 이것을 쓴다."""
    return [r for r in pick_rows(conn, run_ids) if r["exists"]]


def bundle_keys(conn, run_ids):
    return [(str(r["run_id"]), r["episode_id"]) for r in bundle_rows(conn, run_ids)]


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
            for r in bundle_rows(conn, run_ids) if r["made_up"] is None]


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
            if it["made_up"] and norm(basis) not in norm(row[0]):
                raise ValueError(f"지어냄이면 basis 는 그 소개 안의 문장이어야 함: {it}")
            cur = conn.execute(
                """insert into mix.grounding_judgments (run_id, episode_id, judge, made_up, basis, note, intro_ko)
                   values (%s, %s, %s, %s, %s, %s, %s) on conflict do nothing""",
                (run_id, eid, judge, it["made_up"], basis, note, row[0] or ""))
            n += cur.rowcount
    return n


# ---- 진우 확인용 표 ------------------------------------------------------------

REVIEW_PATH = Path("out") / "grounding_review.md"
REVIEW_HEAD = ("번호", "질문", "채널", "제목", "한국어 소개", "근거 쇼노트 문장", "쇼노트 원문", "진우 판정")
MADE_UP, NOT_MADE_UP = "지어냄", "아님"


def keys_path(md_path):
    md_path = Path(md_path)
    return md_path.with_name(md_path.stem + ".keys.json")


def pick_run_ids(conn, prefixes):
    """run_id 앞자리들 → run_id (하나에 꼭 하나만 맞아야 함)."""
    out = []
    for pre in prefixes:
        found = [r[0] for r in conn.execute("select run_id from mix.service_runs where run_id::text like %s "
                                            "order by asked_at, id", (pre.lower() + "%",))]
        if len(found) != 1:
            raise SystemExit(f"run_id {pre}: 맞는 실행 {len(found)}개 (하나여야 함)")
        out.append(found[0])
    return out


def write_review(conn, run_ids, md_path=REVIEW_PATH):
    """진우가 채울 표와 번호 열쇠 파일을 쓴다. claude 판정·이유는 넣지 않는다. 쓴 줄 수."""
    rows = bundle_rows(conn, run_ids)
    md_path = Path(md_path)
    lines = ["# 지어낸 소개 확인 (진우)", "",
             "기준: 에피소드의 내용이나 분위기(차분하다, 편안하다, 웃기다 등)에 대한 주장 중 쇼노트에 근거가 없는 것은 "
             "지어냄. 번역이 쇼노트의 뜻을 바꾼 것도 지어냄. 에피소드의 성질을 말하지 않는 추천 문구"
             "(\"~할 때 들어 볼 만하다\")는 세지 않음.", "",
             f"'진우 판정' 칸에 `{MADE_UP}` 또는 `{NOT_MADE_UP}` 을 적는다. 비워 두면 비교에서 뺀다. "
             f"번호는 옆 파일 {keys_path(md_path).name} 와 짝이니 줄을 지우거나 번호를 바꾸지 않는다.", "",
             "| " + " | ".join(REVIEW_HEAD) + " |", "|" + "---|" * len(REVIEW_HEAD)]
    keys = []
    for n, r in enumerate(rows, 1):
        q = (CIRCLED[r["question_no"] - 1] + " " if r["question_no"] else "") + r["question"]
        lines.append("| " + " | ".join(cell(x) for x in (
            n, q, r["channel"], r["db_title"] or r["title"], r["intro_ko"],
            " / ".join(r["evidence"]) or "(없음)", r["shownote"])) + " |  |")
        keys.append({"no": n, "run_id": str(r["run_id"]), "episode_id": r["episode_id"]})
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    keys_path(md_path).write_text(json.dumps(keys, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(rows)


def read_review(md_path=REVIEW_PATH):
    """진우가 채운 표 → {번호: 진우 판정 칸 글}. 열쇠 파일과 번호가 안 맞거나 칸 수가 틀리면 ValueError."""
    got = {}
    for line in Path(md_path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line[1:-1] if line.endswith("|") else line[1:])]
        if not cells or not cells[0].isdigit():
            continue
        if len(cells) != len(REVIEW_HEAD):
            raise ValueError(f"{cells[0]}번 줄의 칸 수가 {len(cells)}개 ({len(REVIEW_HEAD)}개여야 함)")
        got[int(cells[0])] = cells[-1].strip("`* ")
    keys = {k["no"] for k in json.loads(keys_path(md_path).read_text(encoding="utf-8"))}
    if set(got) != keys:
        raise ValueError(f"표 번호와 열쇠 파일이 안 맞음: 표에만 {sorted(set(got) - keys)}, "
                         f"열쇠에만 {sorted(keys - set(got))}")
    return got


def agreement(conn, md_path=REVIEW_PATH, run_ids=None):
    """진우 판정과 claude 판정 비교. run_ids 를 주면 표의 묶음이 그 실행들의 묶음과 같은지 먼저 본다(다르면 ValueError).
    {'rows', 'jinwoo', 'blank', 'unknown': [번호], 'no_claude', 'both', 'agree',
     'diff': [(번호, 진우, claude, basis, note)]}"""
    marks = read_review(md_path)
    keys = {k["no"]: k for k in json.loads(keys_path(md_path).read_text(encoding="utf-8"))}
    if run_ids is not None:
        have = {(k["run_id"], k["episode_id"]) for k in keys.values()}
        want = set(bundle_keys(conn, run_ids))
        if have != want:
            raise ValueError(f"표 묶음이 고른 실행들의 묶음과 다름: 표에만 {len(have - want)}개, "
                             f"실행에만 {len(want - have)}개 (review 를 같은 옵션으로 다시 만든다)")
    s = {"rows": len(marks), "jinwoo": 0, "blank": 0, "unknown": [], "no_claude": 0, "both": 0, "agree": 0,
         "diff": []}
    table = has_grounding(conn)
    for no in sorted(marks):
        mark = marks[no]
        if not mark:
            s["blank"] += 1
            continue
        if mark not in (MADE_UP, NOT_MADE_UP):
            s["unknown"].append(no)
            continue
        s["jinwoo"] += 1
        k = keys[no]
        row = conn.execute("""select made_up, basis, note from mix.grounding_judgments
                              where run_id = %s and episode_id = %s and judge = %s""",
                           (uuid.UUID(k["run_id"]), k["episode_id"], CLAUDE)).fetchone() if table else None
        if row is None:
            s["no_claude"] += 1
            continue
        s["both"] += 1
        if (mark == MADE_UP) == row[0]:
            s["agree"] += 1
        else:
            s["diff"].append((no, mark, MADE_UP if row[0] else NOT_MADE_UP, row[1], row[2]))
    return s


def print_agreement(s, out=print):
    out(f"진우 판정 {s['jinwoo']}개 중 claude 판정도 있는 것 {s['both']}개: 일치 {s['agree']}개, "
        f"불일치 {len(s['diff'])}개")
    extra = [f"표 {s['rows']}줄", f"빈칸 {s['blank']}개", f"claude 판정 없음 {s['no_claude']}개"]
    if s["unknown"]:
        extra.append(f"'{MADE_UP}'/'{NOT_MADE_UP}' 아닌 칸 {len(s['unknown'])}개 (번호 {s['unknown']})")
    out("(" + ", ".join(extra) + ")")
    for no, jw, cl, basis, note in s["diff"]:
        out(f"- {no}번: 진우 {jw}, claude {cl} — {cell(basis)} — {cell(note)}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    def scope(p):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--all", action="store_true", help="채점에 안 넣은 서비스 실행까지 전부")
        g.add_argument("--latest", action="store_true", help="질문마다 가장 최근 채점 실행 하나")
        g.add_argument("--run", nargs="+", default=[], help="이 실행들만 (run_id 앞자리)")

    scope(sub.add_parser("check"))
    k = sub.add_parser("cards")
    k.add_argument("out")
    scope(k)
    s = sub.add_parser("save")
    s.add_argument("path")
    r = sub.add_parser("review")
    r.add_argument("out", nargs="?", default=str(REVIEW_PATH))
    scope(r)
    a = sub.add_parser("agree")
    a.add_argument("path", nargs="?", default=str(REVIEW_PATH))
    scope(a)
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        if not has_service_runs(conn):
            print("mix.service_runs 가 없음. 진우가 먼저: .venv\\Scripts\\python migrate_service.py")
            return 1
        if args.cmd != "save":
            runs = select_runs(conn, args.all, args.latest, args.run)
        if args.cmd == "check":
            print_check(conn, runs)
        elif args.cmd == "cards":
            cards = make_cards(conn, runs)
            Path(args.out).write_text(json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"카드 {len(cards)}개 → {args.out}")
        elif args.cmd == "review":
            n = write_review(conn, runs, args.out)
            print(f"진우 확인표 {n}줄 → {args.out} (번호 열쇠 {keys_path(args.out)})")
        elif args.cmd == "agree":
            checked = args.all or args.latest or args.run
            print_agreement(agreement(conn, args.path, runs if checked else None))
        else:
            items = json.loads(Path(args.path).read_text(encoding="utf-8"))
            print(f"근거 판정 {save(conn, items)}개 저장")
            print(summary_line(summarize(conn, scope_run_ids(conn))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
