"""검색·판정·보고의 본체. search.py / judge.py / report.py 는 이것을 부르는 얇은 명령이다.

합격 규칙(질문 하나의 상위 5개): 0점이 없고 2점이 하나 이상. 판정 안 된 것은 0점으로 치지 않고 '미판정'으로 따로 센다.
"""

import re
import uuid
from dataclasses import dataclass
from pathlib import Path

import mixdb

TOP_FOR_REPORT = 5
PASS, FAIL, PENDING = "합격", "불합격", "미정"
RUBRIC_PATH = Path(__file__).resolve().parent / "RUBRIC.md"


# ---------- 채점 기준 (RUBRIC.md) ----------

@dataclass
class Rubric:
    common: str
    questions: list  # [(번호, 질문, 기준 글)] — 번호는 ①②③… 순서

    def criteria(self, question):
        """그 질문의 기준(공통 + 질문별). 기준이 없는 질문이면 None."""
        for _, q, text in self.questions:
            if q == question:
                return f"[공통]\n{self.common}\n[이 질문]\n{text}"
        return None

    def question(self, number):
        for n, q, _ in self.questions:
            if n == number:
                return q
        raise SystemExit(f"RUBRIC.md 에 {number}번 질문이 없음 (있는 번호: {[n for n, _, _ in self.questions]})")


def load_rubric(path=RUBRIC_PATH):
    """'## 공통' 과 '## ① 질문' 같은 절을 읽는다. ①=1, ②=2 …"""
    common, questions, cur = "", [], None
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            head = m.group(1)
            if head == "공통":
                cur = ["common"]
            elif "①" <= head[0] <= "⑳":   # ①~⑳
                cur = [ord(head[0]) - 0x2460 + 1, head[1:].strip(), []]
                questions.append(cur)
            else:
                cur = None
            continue
        if cur is None or not line.strip():
            continue
        if cur[0] == "common":
            common += ("\n" if common else "") + line.strip()
        else:
            cur[2].append(line.strip())
    return Rubric(common, [(n, q, "\n".join(lines)) for n, q, lines in questions])


# ---------- 검색 ----------

def search_with_vector(conn, spec, qvec, question, top=5, mode="ko"):
    """질문 벡터로 가까운 에피소드 top 개를 찾아 mix.eval_runs 에 남긴다. (run_id, 결과 줄들)을 돌려준다."""
    vec = mixdb.vector_literal(qvec)
    rows = conn.execute(
        f"""select e.episode_id, coalesce(s.title, '(채널 없음)'), e.title,
                   1 - (v.embedding <=> %s::mix.vector) as sim
            from mix.{spec.table} v
            join public.episodes e on e.episode_id = v.episode_id
            left join public.shows s on s.trackid = e.show_trackid
            where v.model = %s
            order by v.embedding <=> %s::mix.vector
            limit %s""",
        (vec, spec.hf_name, vec, top)).fetchall()
    run_id = uuid.uuid4()
    snap = mixdb.latest_snapshot_id(conn)
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            """insert into mix.eval_runs (run_id, snapshot_id, model, query_mode, question, rank, episode_id, similarity)
               values (%s, %s, %s, %s, %s, %s, %s, %s)""",
            [(run_id, snap, spec.hf_name, mode, question, rank, eid, sim)
             for rank, (eid, _, _, sim) in enumerate(rows, 1)])
    return run_id, [(rank, *row) for rank, row in enumerate(rows, 1)]


# ---------- 판정 ----------

def pending_judgments(conn):
    """eval_runs 에 나왔지만 판정이 없는 (질문, episode_id). 처음 나온 순서대로, 겹치면 한 번만."""
    return conn.execute(
        """select r.question, r.episode_id from mix.eval_runs r
           where not exists (select 1 from mix.judgments j
                             where j.question = r.question and j.episode_id = r.episode_id)
           group by r.question, r.episode_id
           order by min(r.id)""").fetchall()


def episode_card(conn, episode_id, chars=400):
    row = conn.execute(
        """select coalesce(s.title, '(채널 없음)'), e.title, coalesce(e.description_text, '')
           from public.episodes e left join public.shows s on s.trackid = e.show_trackid
           where e.episode_id = %s""", (episode_id,)).fetchone()
    if row is None:
        return None
    show, title, desc = row
    desc = " ".join(desc.split())
    return show, title, desc[:chars] + ("…" if len(desc) > chars else "")


def save_judgment(conn, question, episode_id, score):
    conn.execute("""insert into mix.judgments (question, episode_id, score) values (%s, %s, %s)
                    on conflict (question, episode_id) do nothing""", (question, episode_id, score))


def change_judgment(conn, question, episode_id, new_score):
    """이미 있는 판정을 바꾼다. 바뀌면 mix.judgment_history 에 이전·새 점수를 남기고 True."""
    with conn.transaction():
        row = conn.execute("select score from mix.judgments where question = %s and episode_id = %s for update",
                           (question, episode_id)).fetchone()
        if row is None:
            raise ValueError(f"판정이 없음: {question!r}, {episode_id}")
        if row[0] == new_score:
            return False
        conn.execute("update mix.judgments set score = %s, judged_at = now() where question = %s and episode_id = %s",
                     (new_score, question, episode_id))
        conn.execute("insert into mix.judgment_history (question, episode_id, old_score, new_score) "
                     "values (%s, %s, %s, %s)", (question, episode_id, row[0], new_score))
        return True


def _show_item(out, i, n, question, card, criteria, current=None):
    show, title, desc = card
    out("")
    out(f"[{i}/{n}] 질문: {question}")
    for line in criteria.splitlines():
        out(f"  | {line}")
    out(f"  채널: {show}")
    out(f"  제목: {title}")
    out(f"  쇼노트: {desc}")
    if current is not None:
        out(f"  지금 점수: {current}")


def _ask(ask, out, prompt, allowed):
    while True:
        try:
            ans = ask(prompt).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return "q"
        if ans in allowed:
            return ans
        out(f"  {', '.join(a if a else 'Enter' for a in allowed)} 중 하나")


def judge_loop(conn, ask=input, out=print, rubric=None):
    """하나씩 기준과 함께 보여 주고 0/1/2 를 받아 바로 저장한다(autocommit). 저장한 수를 돌려준다.
    RUBRIC.md 에 기준이 없는 질문은 묻지 않는다(기준부터 적는다)."""
    rubric = rubric or load_rubric()
    todo = pending_judgments(conn)
    no_rubric = sorted({q for q, _ in todo if rubric.criteria(q) is None})
    for q in no_rubric:
        out(f"기준 없음 — RUBRIC.md 에 먼저 적을 것, 건너뜀: {q}")
    todo = [(q, e) for q, e in todo if q not in no_rubric]
    if not todo:
        out("판정할 것이 없습니다.")
        return 0
    out(f"판정할 것 {len(todo)}개. 0/1/2 = 점수(기준 참고), s = 건너뛰기, q = 그만")
    saved = 0
    for i, (question, eid) in enumerate(todo, 1):
        card = episode_card(conn, eid)
        if card is None:  # 동기화로 서버에서 사라진 에피소드
            out(f"[{i}/{len(todo)}] episode {eid} 가 지금 DB에 없어 건너뜀")
            continue
        _show_item(out, i, len(todo), question, card, rubric.criteria(question))
        ans = _ask(ask, out, "  점수 (0/1/2, s, q)> ", ("0", "1", "2", "s", "q"))
        if ans == "q":
            break
        if ans != "s":
            save_judgment(conn, question, eid, int(ans))
            saved += 1
    out(f"이번에 저장 {saved}개, 남은 것 {len(pending_judgments(conn))}개")
    return saved


def redo_loop(conn, number, ask=input, out=print, rubric=None):
    """RUBRIC.md 의 number 번 질문에서 이미 판정한 것을 지금 점수와 함께 보여 주고 다시 매긴다.
    Enter = 그대로, 0/1/2 = 바꿈(바뀌면 history 에 남음), q = 그만. 바꾼 수를 돌려준다."""
    rubric = rubric or load_rubric()
    question = rubric.question(number)
    items = conn.execute("select episode_id, score from mix.judgments where question = %s "
                         "order by judged_at, episode_id", (question,)).fetchall()
    if not items:
        out(f"{number}번 질문에 판정한 것이 없습니다: {question}")
        return 0
    out(f"{number}번 질문 다시 매기기 {len(items)}개. Enter = 그대로, 0/1/2 = 바꿈, q = 그만")
    changed = 0
    for i, (eid, score) in enumerate(items, 1):
        card = episode_card(conn, eid)
        if card is None:
            out(f"[{i}/{len(items)}] episode {eid} 가 지금 DB에 없어 건너뜀")
            continue
        _show_item(out, i, len(items), question, card, rubric.criteria(question), current=score)
        ans = _ask(ask, out, "  새 점수 (Enter=그대로, 0/1/2, q)> ", ("", "0", "1", "2", "q"))
        if ans == "q":
            break
        if ans and change_judgment(conn, question, eid, int(ans)):
            changed += 1
            out(f"  {score} → {ans}")
    out(f"바꾼 것 {changed}개")
    return changed


# ---------- 보고 ----------

def verdict(scores):
    """상위 5개 점수(None = 미판정) → 합격/불합격/미정."""
    judged = [x for x in scores if x is not None]
    if 0 in judged:
        return FAIL           # 0점이 하나라도 있으면 남은 판정과 상관없이 불합격
    if len(judged) < len(scores):
        return PENDING        # 남은 것이 0점일 수 있어 아직 모른다
    return PASS if 2 in judged else FAIL


def report_rows(conn, top=TOP_FOR_REPORT):
    """실행(run_id)마다: 시각, 모델, 질문 방식, 질문, 상위 점수 목록(None = 미판정), 판정, 미판정 수."""
    rows = conn.execute(
        """select r.run_id, min(r.ran_at), r.model, r.query_mode, r.question,
                  array_agg(j.score order by r.rank)
           from mix.eval_runs r
           left join mix.judgments j on j.question = r.question and j.episode_id = r.episode_id
           where r.rank <= %s
           group by r.run_id, r.model, r.query_mode, r.question
           order by min(r.ran_at), r.run_id""", (top,)).fetchall()
    return [{"run_id": run_id, "ran_at": ran_at, "model": model, "mode": mode, "question": q,
             "scores": scores, "verdict": verdict(scores), "unjudged": sum(x is None for x in scores)}
            for run_id, ran_at, model, mode, q, scores in rows]
