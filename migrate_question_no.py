"""판정 단위를 '질문 문장'에서 '질문 번호(RUBRIC.md ①②③)'로 옮긴다. 한 번만 돌리면 된다.

한 트랜잭션 안에서: 옮기기 전 판정·기록·보고를 떠 두고 → 표 구조를 바꾸고 → 옮긴 뒤 값과 비교한다.
하나라도 다르면 전부 되돌린다(커밋 안 함).

사용: .venv\\Scripts\\python migrate_question_no.py [--db podcast]
"""

import argparse
import sys

import mixdb
from evaluation import load_rubric, report_rows, verdict

# 옛 구조(문장 단위)의 보고 계산. 옮긴 뒤 report_rows 와 결과가 같아야 한다
OLD_REPORT_SQL = """
select r.run_id, r.model, r.query_mode, r.question, array_agg(j.score order by r.rank)
from mix.eval_runs r
left join mix.judgments j on j.question = r.question and j.episode_id = r.episode_id
where r.rank <= 5
group by r.run_id, r.model, r.query_mode, r.question
"""


class MigrationError(Exception):
    pass


def _pk_name(conn, table):
    return conn.execute("select conname from pg_constraint where conrelid = %s::regclass and contype = 'p'",
                        (table,)).fetchone()[0]


def migrate(conn, rubric, log=print):
    """옮기고 검증한다. 이미 옮겼으면 None. 검증 결과 요약(dict)을 돌려준다."""
    if not mixdb.is_old_judgment_schema(conn):
        log("이미 질문 번호 구조라 할 일 없음")
        return None
    with conn.transaction():
        # ---- 옮기기 전 ----
        before_j = dict(((q, e), s) for q, e, s in
                        conn.execute("select question, episode_id, score from mix.judgments"))
        before_h = conn.execute("select id, question, episode_id, old_score, new_score, changed_at "
                                "from mix.judgment_history order by id").fetchall()
        before_r = {run: (model, mode, q, scores) for run, model, mode, q, scores in conn.execute(OLD_REPORT_SQL)}
        texts = {r[0] for r in conn.execute("select question from mix.eval_runs union select question from "
                                            "mix.judgments union select question from mix.judgment_history")}
        qmap = {t: rubric.number_of(t) for t in texts}
        unknown = sorted(t for t, n in qmap.items() if n is None)
        if unknown:
            raise MigrationError(f"RUBRIC.md 에 없는 질문 문장: {unknown}")
        dup = {}
        for (q, e), s in before_j.items():
            dup.setdefault((qmap[q], e), set()).add(s)
        if any(len(v) > 1 for v in dup.values()) or len(dup) != len(before_j):
            raise MigrationError("같은 번호·에피소드에 판정이 둘 이상 생김")

        # ---- 구조 바꾸기 ----
        conn.execute("create temp table qmap (question text primary key, question_no smallint not null) "
                     "on commit drop")
        with conn.cursor() as cur:
            cur.executemany("insert into qmap values (%s, %s)", list(qmap.items()))
        conn.execute(f"""
            alter table mix.eval_runs add column if not exists filtered boolean not null default false;
            alter table mix.eval_runs add column if not exists filter_version smallint;
            alter table mix.eval_runs add column question_no smallint check (question_no >= 1);
            update mix.eval_runs r set question_no = m.question_no from qmap m where m.question = r.question;

            alter table mix.judgments add column question_no smallint;
            update mix.judgments j set question_no = m.question_no from qmap m where m.question = j.question;
            alter table mix.judgments drop constraint {_pk_name(conn, 'mix.judgments')};
            alter table mix.judgments drop column question;
            alter table mix.judgments alter column question_no set not null;
            alter table mix.judgments add check (question_no >= 1);
            alter table mix.judgments add primary key (question_no, episode_id);

            alter table mix.judgment_history add column question_no smallint;
            update mix.judgment_history h set question_no = m.question_no from qmap m where m.question = h.question;
            alter table mix.judgment_history drop column question;
            alter table mix.judgment_history alter column question_no set not null;
            alter table mix.judgment_history add check (question_no >= 1);
        """)

        # 지금 보고 코드(report_rows)가 쓰는 판정자 칸도 붙인다(기존 판정은 전부 진우)
        mixdb._add_judge_column(conn)

        # ---- 옮긴 뒤 비교 ----
        after_j = dict(((n, e), s) for n, e, s in
                       conn.execute("select question_no, episode_id, score from mix.judgments"))
        expect_j = {(qmap[q], e): s for (q, e), s in before_j.items()}
        if after_j != expect_j:
            raise MigrationError(f"판정 점수가 달라짐: 전 {expect_j}, 후 {after_j}")

        after_h = conn.execute("select id, question_no, episode_id, old_score, new_score, changed_at "
                               "from mix.judgment_history order by id").fetchall()
        expect_h = [(i, qmap[q], e, o, n, t) for i, q, e, o, n, t in before_h]
        if after_h != expect_h:
            raise MigrationError("판정 기록(history)이 달라짐")

        if conn.execute("select count(*) from mix.eval_runs where question_no is null").fetchone()[0]:
            raise MigrationError("번호가 안 붙은 eval_runs 줄이 있음")
        after_r = {r["run_id"]: (r["model"], r["mode"], r["question"], r["scores"]) for r in report_rows(conn)}
        if after_r != before_r:
            raise MigrationError(f"보고 결과가 달라짐: 전 {before_r}, 후 {after_r}")

        summary = {
            "judgments": len(after_j), "history": len(after_h), "runs": len(after_r),
            "mapping": {t: qmap[t] for t in sorted(qmap, key=qmap.get)},
            "scores_by_no": {n: "".join(str(s) for (_, _), s in sorted((k, v) for k, v in after_j.items() if k[0] == n))
                             for n in sorted({n for n, _ in after_j})},
            "report": [(before_r[r][2], before_r[r][3], verdict(before_r[r][3]), after_r[r][3], verdict(after_r[r][3]))
                       for r in sorted(before_r, key=lambda r: before_r[r][2])],
        }
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        try:
            s = migrate(conn, load_rubric())
        except MigrationError as e:
            print(f"== 실패(되돌림): {e} ==")
            return 1
    if s is None:
        return 0
    print("문장 → 번호:")
    for t, n in s["mapping"].items():
        print(f"  {n}  {t}")
    print(f"판정 {s['judgments']}개 점수 그대로 (번호별, episode_id 순): {s['scores_by_no']}")
    print(f"판정 기록 {s['history']}개 그대로")
    print("보고 (옮기기 전 → 후):")
    for q, sb, vb, sa, va in s["report"]:
        print(f"  {q}: {sb} {vb} → {sa} {va}")
    print("== 옮기기 합격 ==")
    return 0


if __name__ == "__main__":
    sys.exit(main())
