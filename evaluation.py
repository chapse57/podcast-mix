"""검색·판정·보고의 본체. search.py / judge.py / report.py 는 이것을 부르는 얇은 명령이다.

판정 단위는 (질문 번호, 에피소드). 번호는 RUBRIC.md 의 ①②③ 이고, 한국어(ko)로 찾든 영어(en)로 찾든
같은 에피소드면 같은 판정을 쓴다.
합격 규칙(실행 하나의 상위 5개): 0점이 없고 2점이 하나 이상. 판정 안 된 것은 0점으로 치지 않고 '미판정'으로 따로 센다.
"""

import re
import uuid
from dataclasses import dataclass
from pathlib import Path

import migrate_service
import mixdb
import textfilter

TOP_FOR_REPORT = 5
PASS, FAIL, PENDING = "합격", "불합격", "미정"
RUBRIC_PATH = Path(__file__).resolve().parent / "RUBRIC.md"
CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


# ---------- 채점 기준 (RUBRIC.md) ----------

@dataclass(frozen=True)
class Question:
    no: int
    ko: str
    en: str | None
    criteria: str  # 이 질문만의 기준

    def text(self, lang):
        if lang == "en" and not self.en:
            raise SystemExit(f"{self.no}번 질문에 영어 문장이 없음 (RUBRIC.md 에 '영어 질문:' 줄을 적을 것)")
        return self.en if lang == "en" else self.ko

    @property
    def label(self):
        return f"{CIRCLED[self.no - 1]} {self.ko}" + (f" / {self.en}" if self.en else "")


@dataclass
class Rubric:
    common: str
    questions: list

    def find(self, no):
        return next((q for q in self.questions if q.no == no), None)

    def get(self, no):
        q = self.find(no)
        if q is None:
            raise SystemExit(f"RUBRIC.md 에 {no}번 질문이 없음 (있는 번호: {[x.no for x in self.questions]})")
        return q

    def criteria(self, no):
        """공통 + 그 질문의 기준. 기준이 없는 번호면 None."""
        q = self.find(no)
        return None if q is None else f"[공통]\n{self.common}\n[이 질문]\n{q.criteria}"

    def number_of(self, text):
        """문장이 RUBRIC.md 의 한국어·영어 질문과 같으면 그 번호."""
        return next((q.no for q in self.questions if text in (q.ko, q.en)), None)


def load_rubric(path=RUBRIC_PATH):
    """'## 공통', '## ① 질문' 절과 그 아래 '영어 질문: ...' 줄을 읽는다. ①=1, ②=2 …"""
    common, questions, cur = [], [], None
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        m = re.match(r"^##\s+(.+)$", line)
        if m:
            head = m.group(1).strip()
            if head == "공통":
                cur = common
            elif head[0] in CIRCLED:
                cur = {"no": CIRCLED.index(head[0]) + 1, "ko": head[1:].strip(), "en": None, "lines": []}
                questions.append(cur)
            else:
                cur = None
        elif not line or cur is None:
            continue
        elif cur is common:
            common.append(line)
        elif line.startswith("영어 질문:"):
            cur["en"] = line.split(":", 1)[1].strip()
        else:
            cur["lines"].append(line)
    return Rubric("\n".join(common),
                  [Question(q["no"], q["ko"], q["en"], "\n".join(q["lines"])) for q in questions])


# ---------- 검색 ----------

def search_with_vector(conn, spec, qvec, question, top=5, mode="ko", question_no=None, exclude=None,
                       filter_skip=None):
    """질문 벡터로 가까운 에피소드 top 개를 찾아 mix.eval_runs 에 남긴다. (run_id, 결과 줄들)을 돌려준다.
    question 은 실제 보낸 문장, question_no 는 RUBRIC.md 번호(없으면 판정하지 않는 자유 질문).
    exclude 를 주면(검색 거르기) 그 episode_id 들을 빼고 찾고, eval_runs.filtered 를 true,
    filter_version 을 지금 거르기 판(textfilter.VERSION)으로 남긴다. filter_skip: 끈 규칙(예: 'short')을 남긴다."""
    vec = mixdb.vector_literal(qvec)
    rows = conn.execute(
        f"""select e.episode_id, coalesce(s.title, '(채널 없음)'), e.title,
                   1 - (v.embedding <=> %s::mix.vector) as sim
            from mix.{spec.table} v
            join public.episodes e on e.episode_id = v.episode_id
            left join public.shows s on s.trackid = e.show_trackid
            where v.model = %s and not (v.episode_id = any(%s::bigint[]))
            order by v.embedding <=> %s::mix.vector
            limit %s""",
        (vec, spec.name, list(exclude or ()), vec, top)).fetchall()
    run_id = uuid.uuid4()
    snap = mixdb.latest_snapshot_id(conn)
    if filter_skip and exclude is None:
        raise ValueError("filter_skip 은 거르기(exclude)와 함께")
    # filter_skip 칸은 ensure_schema 가 만든다. 칸이 없는 옛 DB 에서도 보통 검색은 되게
    skip_col, skip_val, skip_arg = (", filter_skip", ", %s", (filter_skip,)) if filter_skip else ("", "", ())
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            f"""insert into mix.eval_runs (run_id, snapshot_id, model, question_no, query_mode, question, rank,
                                          episode_id, similarity, filtered, filter_version{skip_col})
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s{skip_val})""",
            [(run_id, snap, spec.name, question_no, mode, question, rank, eid, sim, exclude is not None,
              textfilter.VERSION if exclude is not None else None, *skip_arg)
             for rank, (eid, _, _, sim) in enumerate(rows, 1)])
    return run_id, [(rank, *row) for rank, row in enumerate(rows, 1)]


APP = "app"


def record_app_run(conn, spec, question_no, question, picks, filter_version=None, ran_at=None, measured=False):
    """Claude 앱(MCP)이 고른 답을 실행 하나로 남긴다. picks: [(앱이 보여 준 순위, episode_id)].
    못 찾은 답은 빼고 넘기므로 순위에 빈자리가 있을 수 있다. similarity 는 비운다.
    앱의 검색 도구는 늘 거르기를 쓰므로 filtered = true, filter_version = 지금 판(또는 준 값).
    measured 면 측정용으로 넣고, 같은 질문의 이전 앱 답은 측정용 아님으로 표시한다(지우지 않음).
    migrate_app_mode.py 를 먼저 돌려야 한다. run_id 를 돌려준다."""
    if not mixdb.has_app_mode(conn):
        raise SystemExit("mix.eval_runs 가 아직 앱 답을 받지 못함. 진우가 먼저: "
                         ".venv\\Scripts\\python migrate_app_mode.py")
    if not picks:
        raise ValueError("기록할 답이 없음")
    run_id = uuid.uuid4()
    snap = mixdb.latest_snapshot_id(conn)
    fv = filter_version or textfilter.VERSION
    with conn.transaction(), conn.cursor() as cur:
        if measured:
            cur.execute("""update mix.eval_runs set measured = false
                           where query_mode = %s and question_no = %s and measured is distinct from false""",
                        (APP, question_no))
        cur.executemany(
            """insert into mix.eval_runs (run_id, ran_at, snapshot_id, model, question_no, query_mode, question,
                                          rank, episode_id, similarity, filtered, filter_version, measured)
               values (%s, coalesce(%s, now()), %s, %s, %s, %s, %s, %s, %s, null, true, %s, %s)""",
            [(run_id, ran_at, snap, spec.name, question_no, APP, question, rank, eid, fv, bool(measured))
             for rank, eid in picks])
    return run_id


SERVICE = "service"


def record_service_run(conn, spec, question_no, question, run_id, episode_ids, filter_version=None,
                       snapshot_id=None):
    """RAG 서비스(service/ ask)가 고른 답을 실행 하나로 남긴다. run_id 는 ask 의 run_id(= mix.service_runs.run_id).
    순위 = picks 순서, similarity 는 비운다. 서비스 검색은 늘 거르기를 쓰므로 filtered = true.
    snapshot_id 를 안 주면 최신 사본. migrate_service.py 를 먼저 돌려야 한다.
    같은 run_id 가 이미 있으면 넣지 않고 False, 넣었으면 True."""
    if not migrate_service.has_service_mode(conn):
        raise SystemExit("mix.eval_runs 가 아직 서비스 답을 받지 못함. 진우가 먼저: "
                         ".venv\\Scripts\\python migrate_service.py")
    if not episode_ids:
        raise ValueError("기록할 답이 없음")
    if conn.execute("select exists (select 1 from mix.eval_runs where run_id = %s)", (run_id,)).fetchone()[0]:
        return False
    snap = snapshot_id or mixdb.latest_snapshot_id(conn)
    fv = filter_version or textfilter.VERSION
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            """insert into mix.eval_runs (run_id, snapshot_id, model, question_no, query_mode, question,
                                          rank, episode_id, similarity, filtered, filter_version)
               values (%s, %s, %s, %s, %s, %s, %s, %s, null, true, %s)""",
            [(run_id, snap, spec.name, question_no, SERVICE, question, rank, eid, fv)
             for rank, eid in enumerate(episode_ids, 1)])
    return True


# ---------- 판정 ----------

LATEST_FILTERED_RUNS_SQL = """
select distinct on (question_no, query_mode) run_id
from (select run_id, question_no, query_mode, min(ran_at) as started
      from mix.eval_runs
      where model = %(model)s and filter_version = %(cur)s and question_no is not null
      group by run_id, question_no, query_mode) x
order by question_no, query_mode, started desc
"""


def latest_filtered_runs(conn, model):
    """model 의 지금 판 거르기 검색 중 (질문 번호, 방식)마다 가장 최근 실행의 run_id 들."""
    return [r[0] for r in conn.execute(LATEST_FILTERED_RUNS_SQL, {"model": model, "cur": textfilter.VERSION})]


def skip_col(conn):
    """eval_runs.filter_skip 을 SQL 에 쓰는 글 (칸이 없는 옛 DB 면 null)."""
    return "r.filter_skip" if mixdb.has_column(conn, "eval_runs", "filter_skip") else "null::text"


def measured_col(conn):
    """eval_runs.measured 를 SQL 에 쓰는 글. 앱 이전 전 DB 에는 칸이 없다(그때는 앱 답도 없다)."""
    return "r.measured" if mixdb.has_column(conn, "eval_runs", "measured") else "null::boolean"


JINWOO, CLAUDE = "jinwoo", "claude"

# 실행 줄 r 에 붙는 '쓰는 판정': 먼저 쓸 판정자(기본 진우)의 판정이 있으면 그것, 없으면 다른 판정자 것.
# %(first)s 자리에 판정자 이름이 들어간다
EFFECTIVE_JUDGMENT_JOIN = """
left join lateral (select jj.score, jj.judge from mix.judgments jj
                   where jj.question_no = r.question_no and jj.episode_id = r.episode_id
                   order by (jj.judge = %(first)s) desc limit 1) j on true
"""


def pending_judgments(conn, latest_model=None, judge=None, model=None, plain_or_current=False, mode=None):
    """eval_runs 에 나왔지만 판정이 없는 (질문 번호, episode_id). 처음 나온 순서대로, 겹치면 한 번만.
    ko 로 나왔든 en 으로 나왔든 같은 번호·에피소드는 하나로 친다.
    옛 판 거르기(filter_version < 지금 판) 실행은 뺀다.
    latest_model 을 주면 그 모델의 최근 거르기 실행(질문×방식마다 하나)에 나온 것만.
    judge 를 주면 그 판정자의 판정이 없는 것, 안 주면 누구의 판정도 없는 것.
    model 을 주면 그 모델 실행만, plain_or_current 면 거르기 없음·지금 판 거르기 실행만.
    mode 를 주면 그 방식(ko/en/app) 실행에 나온 것만.
    app 실행은 어느 경우든 측정용(measured)의 상위 TOP_FOR_REPORT 개만 (측정용 아님·6위 밑은 채점 안 함)."""
    return conn.execute(
        f"""select r.question_no, r.episode_id from mix.eval_runs r
           where r.question_no is not null
             and (r.filter_version is null or r.filter_version >= %(cur)s)
             and (%(latest)s::text is null or r.run_id in ({LATEST_FILTERED_RUNS_SQL.replace('%(model)s', '%(latest)s')}))
             and (%(model)s::text is null or r.model = %(model)s)
             and (%(mode)s::text is null or r.query_mode = %(mode)s)
             and (r.query_mode <> 'app' or ({measured_col(conn)} and r.rank <= %(top)s))
             and (not %(poc)s or (r.filter_version is null and not r.filtered) or r.filter_version = %(cur)s)
             and not exists (select 1 from mix.judgments j
                             where j.question_no = r.question_no and j.episode_id = r.episode_id
                               and (%(judge)s::text is null or j.judge = %(judge)s))
           group by r.question_no, r.episode_id
           order by min(r.id)""",
        {"cur": textfilter.VERSION, "latest": latest_model, "judge": judge, "model": model,
         "poc": plain_or_current, "mode": mode, "top": TOP_FOR_REPORT}).fetchall()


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


def save_judgment(conn, question_no, episode_id, score, judge=JINWOO, note=None):
    """판정을 새로 넣는다. 같은 판정자의 판정이 이미 있으면 그대로 둔다(덮어쓰지 않음)."""
    conn.execute("""insert into mix.judgments (question_no, episode_id, judge, score, note) values (%s, %s, %s, %s, %s)
                    on conflict (question_no, episode_id, judge) do nothing""",
                 (question_no, episode_id, judge, score, note))


def change_judgment(conn, question_no, episode_id, new_score, judge=JINWOO):
    """그 판정자의 판정을 바꾼다. 바뀌면 mix.judgment_history 에 이전·새 점수를 남기고 True."""
    with conn.transaction():
        row = conn.execute("select score from mix.judgments where question_no = %s and episode_id = %s "
                           "and judge = %s for update", (question_no, episode_id, judge)).fetchone()
        if row is None:
            raise ValueError(f"판정이 없음: {question_no}번, {episode_id}, {judge}")
        if row[0] == new_score:
            return False
        conn.execute("update mix.judgments set score = %s, judged_at = now() "
                     "where question_no = %s and episode_id = %s and judge = %s",
                     (new_score, question_no, episode_id, judge))
        conn.execute("insert into mix.judgment_history (question_no, episode_id, judge, old_score, new_score) "
                     "values (%s, %s, %s, %s, %s)", (question_no, episode_id, judge, row[0], new_score))
        return True


def _show_item(out, i, n, q, card, criteria, current=None):
    show, title, desc = card
    out("")
    out(f"[{i}/{n}] 질문 {q.label}")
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


def judge_loop(conn, ask=input, out=print, rubric=None, latest_model=None, mode=None):
    """하나씩 기준과 함께 보여 주고 0/1/2 를 받아 바로 저장한다(autocommit). 저장한 수를 돌려준다.
    RUBRIC.md 에 기준이 없는 번호와 번호 없는 자유 질문은 묻지 않는다(기준부터 적는다).
    latest_model 을 주면 그 모델의 최근 거르기 실행에 나온 것만 묻는다.
    mode 를 주면(예: 'app') 그 방식 실행에 나온 것만 묻는다. 이미 판정한 것은 어느 경우든 다시 묻지 않는다."""
    rubric = rubric or load_rubric()
    free = conn.execute("select count(distinct run_id) from mix.eval_runs where question_no is null").fetchone()[0]
    if free:
        out(f"기준 없는 자유 질문 검색 {free}개는 판정하지 않음 (RUBRIC.md 에 기준부터 적을 것)")
    todo = pending_judgments(conn, latest_model, mode=mode)
    for no in sorted({no for no, _ in todo if rubric.find(no) is None}):
        out(f"기준 없음 — RUBRIC.md 에 {no}번이 없어 건너뜀")
    todo = [(no, e) for no, e in todo if rubric.find(no) is not None]
    if not todo:
        out("판정할 것이 없습니다.")
        return 0
    scope = f"{latest_model.split('/')[-1]} 최근 거르기 실행" if latest_model else "전체"
    if mode:
        scope += " · 앱 답" if mode == APP else f" · {mode}"
    counts = {no: sum(1 for n, _ in todo if n == no) for no in sorted({n for n, _ in todo})}
    out(f"판정할 것 ({scope}) {len(todo)}개: " + ", ".join(f"{CIRCLED[no - 1]} {n}개" for no, n in counts.items()))
    out("0/1/2 = 점수(기준 참고), s = 건너뛰기, q = 그만")
    saved = 0
    for i, (no, eid) in enumerate(todo, 1):
        card = episode_card(conn, eid)
        if card is None:  # 동기화로 서버에서 사라진 에피소드
            out(f"[{i}/{len(todo)}] episode {eid} 가 지금 DB에 없어 건너뜀")
            continue
        _show_item(out, i, len(todo), rubric.get(no), card, rubric.criteria(no))
        ans = _ask(ask, out, "  점수 (0/1/2, s, q)> ", ("0", "1", "2", "s", "q"))
        if ans == "q":
            break
        if ans != "s":
            save_judgment(conn, no, eid, int(ans))
            saved += 1
    out(f"이번에 저장 {saved}개, 남은 것 {len(pending_judgments(conn, latest_model, mode=mode))}개")
    return saved


def redo_loop(conn, number, ask=input, out=print, rubric=None):
    """number 번 질문에서 이미 판정한 것을 지금 점수와 함께 보여 주고 다시 매긴다.
    Enter = 그대로, 0/1/2 = 바꿈(바뀌면 history 에 남음), q = 그만. 바꾼 수를 돌려준다."""
    rubric = rubric or load_rubric()
    q = rubric.get(number)
    items = conn.execute("select episode_id, score from mix.judgments where question_no = %s and judge = 'jinwoo' "
                         "order by judged_at, episode_id", (number,)).fetchall()
    if not items:
        out(f"{number}번 질문에 판정한 것이 없습니다: {q.ko}")
        return 0
    out(f"{number}번 질문 다시 매기기 {len(items)}개. Enter = 그대로, 0/1/2 = 바꿈, q = 그만")
    changed = 0
    for i, (eid, score) in enumerate(items, 1):
        card = episode_card(conn, eid)
        if card is None:
            out(f"[{i}/{len(items)}] episode {eid} 가 지금 DB에 없어 건너뜀")
            continue
        _show_item(out, i, len(items), q, card, rubric.criteria(number), current=score)
        ans = _ask(ask, out, "  새 점수 (Enter=그대로, 0/1/2, q)> ", ("", "0", "1", "2", "q"))
        if ans == "q":
            break
        if ans and change_judgment(conn, number, eid, int(ans)):
            changed += 1
            out(f"  {score} → {ans}")
    out(f"바꾼 것 {changed}개")
    return changed


def disagreements(conn):
    """0점인지 아닌지가 진우와 claude 사이에 갈린 것. 쇼노트 전문까지.
    [{question_no, episode_id, show, title, shownote, jinwoo, claude, note}]"""
    rows = conn.execute(
        """select j.question_no, j.episode_id, coalesce(s.title, '(채널 없음)'), e.title,
                  coalesce(e.description_text, ''), j.score, c.score, c.note
           from mix.judgments j
           join mix.judgments c on c.question_no = j.question_no and c.episode_id = j.episode_id
                                and c.judge = 'claude'
           left join public.episodes e on e.episode_id = j.episode_id
           left join public.shows s on s.trackid = e.show_trackid
           where j.judge = 'jinwoo' and (j.score = 0) <> (c.score = 0)
           order by j.question_no, j.episode_id""").fetchall()
    return [{"question_no": no, "episode_id": eid, "show": show, "title": title,
             "shownote": " ".join(desc.split()), "jinwoo": js, "claude": cs, "note": note}
            for no, eid, show, title, desc, js, cs, note in rows]


def disagree_loop(conn, ask=input, out=print, rubric=None):
    """갈린 것만 쇼노트 전문, 진우 점수, claude 점수·이유와 함께 보여 주고 진우가 다시 매긴다.
    Enter = 진우 점수 그대로, 0/1/2 = 바꿈(바뀌면 history 에 남음), q = 그만. 바꾼 수를 돌려준다."""
    rubric = rubric or load_rubric()
    items = disagreements(conn)
    if not items:
        out("0점 여부가 갈린 것이 없습니다.")
        return 0
    counts = {}
    for it in items:
        counts[it["question_no"]] = counts.get(it["question_no"], 0) + 1
    out(f"0점 여부가 갈린 것 {len(items)}개: " + ", ".join(f"{CIRCLED[n - 1]} {c}개" for n, c in sorted(counts.items())))
    out("Enter = 진우 점수 그대로, 0/1/2 = 바꿈, q = 그만")
    changed = 0
    for i, it in enumerate(items, 1):
        no = it["question_no"]
        out("")
        out(f"[{i}/{len(items)}] 질문 {rubric.get(no).label}")
        for line in rubric.criteria(no).splitlines():
            out(f"  | {line}")
        out(f"  채널: {it['show']}")
        out(f"  제목: {it['title']}")
        out(f"  쇼노트 전문: {it['shownote'] or '(비어 있음)'}")
        out(f"  진우 점수: {it['jinwoo']}   claude 점수: {it['claude']}   claude 이유: {it['note']}")
        ans = _ask(ask, out, "  진우 새 점수 (Enter=그대로, 0/1/2, q)> ", ("", "0", "1", "2", "q"))
        if ans == "q":
            break
        if ans and change_judgment(conn, no, it["episode_id"], int(ans)):
            changed += 1
            out(f"  {it['jinwoo']} → {ans}")
    out(f"바꾼 것 {changed}개")
    return changed


# claude 가 먼저 매기고, 0점이냐 2점이냐 갈릴 만한 것은 이유 앞에 이 표를 붙여 진우에게 넘긴다
ASK_TAG = "[진우 확인] "


def ask_targets(conn):
    """claude 가 '진우 확인'으로 넘겼고 진우 판정은 아직 없는 것. 측정용 앱 답 상위 5에 나온 것만.
    [{question_no, episode_id, show, title, shownote, claude, note}]"""
    rows = conn.execute(
        f"""select r.question_no, r.episode_id, coalesce(s.title, '(채널 없음)'), e.title,
                  coalesce(e.description_text, ''), c.score, c.note
           from mix.eval_runs r
           join mix.judgments c on c.question_no = r.question_no and c.episode_id = r.episode_id
                                and c.judge = 'claude' and c.note like %(tag)s
           left join public.episodes e on e.episode_id = r.episode_id
           left join public.shows s on s.trackid = e.show_trackid
           where r.query_mode = 'app' and {measured_col(conn)} and r.rank <= %(top)s
             and not exists (select 1 from mix.judgments j where j.judge = 'jinwoo'
                             and j.question_no = r.question_no and j.episode_id = r.episode_id)
           group by 1, 2, 3, 4, 5, 6, 7
           order by min(r.id)""", {"tag": ASK_TAG + "%", "top": TOP_FOR_REPORT}).fetchall()
    return [{"question_no": no, "episode_id": eid, "show": show, "title": title,
             "shownote": " ".join(desc.split()), "claude": score, "note": note[len(ASK_TAG):]}
            for no, eid, show, title, desc, score, note in rows]


def ask_loop(conn, ask=input, out=print, rubric=None):
    """claude 가 넘긴 것만 쇼노트 전문, claude 점수·이유와 함께 보여 주고 진우가 매긴다.
    0/1/2 = 진우 판정으로 저장, s = 건너뛰기, q = 그만. 저장한 수를 돌려준다."""
    rubric = rubric or load_rubric()
    items = ask_targets(conn)
    if not items:
        out("진우 확인으로 넘어온 것이 없습니다.")
        return 0
    out(f"claude 가 0점·2점이 갈릴 만하다고 넘긴 것 {len(items)}개. 0/1/2 = 진우 점수, s = 건너뛰기, q = 그만")
    saved = 0
    for i, it in enumerate(items, 1):
        no = it["question_no"]
        out("")
        out(f"[{i}/{len(items)}] 질문 {rubric.get(no).label}")
        for line in rubric.criteria(no).splitlines():
            out(f"  | {line}")
        out(f"  채널: {it['show']}")
        out(f"  제목: {it['title']}")
        out(f"  쇼노트 전문: {it['shownote'] or '(비어 있음)'}")
        out(f"  claude 점수: {it['claude']}   claude 이유: {it['note']}")
        ans = _ask(ask, out, "  진우 점수 (0/1/2, s, q)> ", ("0", "1", "2", "s", "q"))
        if ans == "q":
            break
        if ans != "s":
            save_judgment(conn, no, it["episode_id"], int(ans))
            saved += 1
    out(f"이번에 저장 {saved}개, 남은 것 {len(ask_targets(conn))}개")
    return saved


# ---------- 보고 ----------

def verdict(scores):
    """상위 5개 점수(None = 미판정) → 합격/불합격/미정."""
    judged = [x for x in scores if x is not None]
    if 0 in judged:
        return FAIL           # 0점이 하나라도 있으면 남은 판정과 상관없이 불합격
    if len(judged) < len(scores):
        return PENDING        # 남은 것이 0점일 수 있어 아직 모른다
    return PASS if 2 in judged else FAIL


def report_rows(conn, top=TOP_FOR_REPORT, first=JINWOO):
    """실행(run_id)마다: 시각, 모델, 질문 번호, 방식, 거르기, 문장, 상위 점수 목록(None = 미판정),
    점수마다 판정자(judges: 'jinwoo'/'claude'/None), 판정, 미판정 수, claude 로 채운 수.
    점수는 first 판정자(기본 진우) 판정이 있으면 그것, 없으면 다른 판정자 것."""
    rows = conn.execute(
        f"""select r.run_id, min(r.ran_at), r.model, r.question_no, r.query_mode, bool_or(r.filtered),
                  max(r.filter_version), r.question, array_agg(j.score order by r.rank),
                  array_agg(j.judge order by r.rank), bool_and({measured_col(conn)}), max({skip_col(conn)}),
                  array_agg(r.episode_id order by r.rank), array_agg(e.show_trackid order by r.rank)
           from mix.eval_runs r
           left join public.episodes e on e.episode_id = r.episode_id
           {EFFECTIVE_JUDGMENT_JOIN}
           where r.rank <= %(top)s
           group by r.run_id, r.model, r.question_no, r.query_mode, r.question
           order by min(r.ran_at), r.run_id""", {"top": top, "first": first}).fetchall()
    return [{"run_id": run_id, "ran_at": ran_at, "model": model, "question_no": no, "mode": mode,
             "filtered": filtered, "filter_version": fv, "question": q, "scores": scores, "judges": judges,
             "verdict": verdict(scores), "unjudged": sum(x is None for x in scores),
             "by_claude": sum(x == CLAUDE for x in judges), "measured": measured, "filter_skip": skip,
             "episode_ids": eids, "shows": shows, "channel_max": channel_max(shows)}
            for run_id, ran_at, model, no, mode, filtered, fv, q, scores, judges, measured, skip, eids, shows
            in rows]


def channel_max(shows):
    """상위 결과 중 한 채널이 차지한 최대 개수 (채널을 모르는 것은 각각 따로 친다)."""
    known = [s for s in shows if s is not None]
    return max([known.count(s) for s in set(known)] + [1 if shows else 0])


def column_mode(mode, filter_skip):
    """비교 칸 이름에 쓰는 방식. 거르기 규칙을 끈 실행은 따로 칸: 'en (short 끔)'."""
    return f"{mode} ({filter_skip} 끔)" if filter_skip else mode


def compare_table(rows):
    """(모델, 방식, 거르기 판)별·질문 번호별로 가장 최근 실행의 점수·판정·0점 수·2점 수·한 채널 최대 개수.
    거르기 규칙을 끈 실행은 방식 자리에 column_mode 를 써 따로 칸이 된다.
    돌려주는 값: {(model, mode, filter_version): {question_no: {...}}}. filter_version 은 거르기 없으면 None.
    실제로 실행한 조합만 생긴다. 번호 없는 자유 질문과 측정용 아닌 앱 답은 뺀다."""
    table = {}
    for r in rows:  # report_rows 는 시각순이라 나중 실행이 덮어쓴다
        if r["question_no"] is None or (r["mode"] == APP and not r.get("measured")):
            continue
        s = r["scores"]
        key = (r["model"], column_mode(r["mode"], r.get("filter_skip")), r["filter_version"])
        table.setdefault(key, {})[r["question_no"]] = {
            "scores": s, "judges": r["judges"], "verdict": r["verdict"], "unjudged": r["unjudged"],
            "by_claude": r["by_claude"], "zeros": sum(x == 0 for x in s), "twos": sum(x == 2 for x in s),
            "run_id": r["run_id"], "channel_max": r.get("channel_max"), "episode_ids": r.get("episode_ids"),
            "filter_skip": r.get("filter_skip")}
    return table


def dropped_by_filter(conn, model, top=TOP_FOR_REPORT):
    """model 에서 같은 질문·방식일 때, 거르기 없는 최근 실행 상위 top 에는 있었는데 지금 판 거르기 최근 실행
    상위 top 에는 없는 에피소드. [{question_no, mode, rank, episode_id, show, title, score, reason}]"""
    def latest(where, params):
        return {(no, mode): run for run, no, mode in conn.execute(
            f"""select distinct on (question_no, query_mode) run_id, question_no, query_mode
                from (select run_id, question_no, query_mode, min(ran_at) as started from mix.eval_runs
                      where model = %s and question_no is not null and {where}
                      group by run_id, question_no, query_mode) x
                order by question_no, query_mode, started desc""", (model, *params))}

    plain = latest("filter_version is null and not filtered", ())
    filtered = latest("filter_version = %s", (textfilter.VERSION,))
    reasons = None
    out = []
    for key in sorted(set(plain) & set(filtered)):
        kept = {r[0] for r in conn.execute("select episode_id from mix.eval_runs where run_id = %s and rank <= %s",
                                           (filtered[key], top))}
        for rank, eid, show, title, score in conn.execute(
                f"""select r.rank, r.episode_id, coalesce(s.title, '(채널 없음)'), e.title, j.score
                   from mix.eval_runs r
                   left join public.episodes e on e.episode_id = r.episode_id
                   left join public.shows s on s.trackid = e.show_trackid
                   {EFFECTIVE_JUDGMENT_JOIN}
                   where r.run_id = %(run)s and r.rank <= %(top)s order by r.rank""",
                {"run": plain[key], "top": top, "first": JINWOO}):
            if eid in kept:
                continue
            if reasons is None:
                reasons = textfilter.excluded_episodes(conn)
            out.append({"question_no": key[0], "mode": key[1], "rank": rank, "episode_id": eid, "show": show,
                        "title": title, "score": score, "reason": reasons.get(eid)})
    return out
