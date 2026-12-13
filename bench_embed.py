"""임베딩 속도 재기. 모델마다 따로 프로세스를 띄워 메모리를 따로 잰다.

1) 받기: 빈 캐시(.hf-cache)에 모델을 받고 올리는 시간 (이미 있으면 '이미 있음')
2) 재기: 새 프로세스에서 모델 올리기 → 최신 snapshot 에피소드 200개(seed 고정) 임베딩 → mix 에 저장

사용: .venv\\Scripts\\python bench_embed.py [--n 200] [--seed 42] [--db podcast]
"""

import argparse
import ctypes
import ctypes.wintypes
import json
import subprocess
import sys
import time

from embedding import HF_CACHE, MODELS

QUESTION = "불안할 때 마음을 가라앉히는 방법"  # 질문 1개 임베딩 시간용


def peak_and_current_mb():
    """Windows 작업 집합(실제 차지한 RAM): (최고치, 현재) MB."""
    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.wintypes.DWORD), ("PageFaultCount", ctypes.wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
    pmc = PMC()
    pmc.cb = ctypes.sizeof(PMC)
    k32, psapi = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")
    k32.GetCurrentProcess.restype = ctypes.wintypes.HANDLE  # 기본(int)이면 64비트 핸들이 잘려 실패한다
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.wintypes.HANDLE, ctypes.POINTER(PMC), ctypes.wintypes.DWORD]
    if not psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        raise OSError("GetProcessMemoryInfo 실패")
    return pmc.PeakWorkingSetSize / 2**20, pmc.WorkingSetSize / 2**20


def is_cached(spec):
    return (HF_CACHE / ("models--" + spec.hf_name.replace("/", "--"))).exists()


DOWNLOAD_LOG = HF_CACHE / "download_times.json"  # 첫 실행 시간은 한 번만 잴 수 있어서 남겨 둔다


def phase_download(spec):
    from embedding import load_model
    log = json.loads(DOWNLOAD_LOG.read_text(encoding="utf-8")) if DOWNLOAD_LOG.exists() else {}
    if is_cached(spec):
        return {"download_s": log.get(spec.key)}
    t = time.perf_counter()
    load_model(spec)
    log[spec.key] = time.perf_counter() - t
    DOWNLOAD_LOG.write_text(json.dumps(log), encoding="utf-8")
    return {"download_s": log[spec.key]}


def phase_run(spec, n, seed, db):
    import torch

    import mixdb
    from embedding import encode_docs, encode_queries, load_model

    t = time.perf_counter()
    model = load_model(spec)
    load_s = time.perf_counter() - t
    _, after_load_mb = peak_and_current_mb()

    with mixdb.connect(db) as conn:
        mixdb.ensure_schema(conn)
        snap = mixdb.latest_snapshot_id(conn)
        total = conn.execute("select count(*) from public.episodes").fetchone()[0]
        ids = mixdb.sample_episode_ids(conn, n, seed)
        texts = [t for _, t in mixdb.episode_texts(conn, ids)]

        encode_docs(model, spec, texts[:2])  # 예열(첫 호출 준비 시간은 빼고 잰다)
        timed = {}

        def encode(batch):
            t0 = time.perf_counter()
            out = encode_docs(model, spec, batch)
            timed["s"] = time.perf_counter() - t0
            return out

        stored = mixdb.embed_episodes(conn, spec, encode, ids, snap)
        missing = mixdb.count_missing(conn, spec)

    q_times = []
    for _ in range(5):
        t0 = time.perf_counter()
        encode_queries(model, spec, [QUESTION])
        q_times.append(time.perf_counter() - t0)

    peak_mb, _ = peak_and_current_mb()
    per_doc = timed["s"] / stored
    return {
        "load_s": load_s, "n": stored, "embed_s": timed["s"], "per_doc_s": per_doc,
        "total_episodes": total, "full_estimate_min": per_doc * total / 60,
        "query_s": sorted(q_times)[2], "mem_after_load_mb": after_load_mb, "mem_peak_mb": peak_mb,
        "threads": torch.get_num_threads(), "snapshot_id": snap, "missing_after": missing,
        "avg_chars": sum(map(len, texts)) / len(texts),
    }


def child(args):
    spec = MODELS[args.model]
    out = phase_download(spec) if args.phase == "download" else phase_run(spec, args.n, args.seed, args.db)
    print("RESULT " + json.dumps(out))


def run_child(*argv):
    r = subprocess.run([sys.executable, __file__, *argv], capture_output=True, text=True, encoding="utf-8")
    lines = [l for l in r.stdout.splitlines() if l.startswith("RESULT ")]
    if r.returncode != 0 or not lines:
        sys.stderr.write(r.stdout + r.stderr)
        raise SystemExit(f"실패: {' '.join(argv)}")
    return json.loads(lines[-1][7:])


def fmt(x, nd=1):
    return "이미 있음" if x is None else f"{x:.{nd}f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--db", default="podcast")
    ap.add_argument("--model", choices=list(MODELS))
    ap.add_argument("--phase", choices=["download", "run"])
    args = ap.parse_args()
    if args.phase:
        return child(args)

    results = {}
    for key in MODELS:
        print(f"[{key}] 받기…", flush=True)
        d = run_child("--model", key, "--phase", "download")
        print(f"[{key}] {args.n}개 임베딩…", flush=True)
        r = run_child("--model", key, "--phase", "run", "--n", str(args.n), "--seed", str(args.seed),
                      "--db", args.db)
        results[key] = {**d, **r}
        print(f"[{key}] {json.dumps(results[key], ensure_ascii=False)}", flush=True)

    print()
    print(f"| 모델 | 받기+첫 올리기(초) | 올리기(초) | {args.n}개(초) | 1개당(초) | 전체 {r['total_episodes']}개 예상(분) "
          "| 질문 1개(초) | 메모리 올린 뒤(MB) | 메모리 최고(MB) |")
    print("|---|---|---|---|---|---|---|---|---|")
    for key, x in results.items():
        print(f"| {MODELS[key].hf_name} | {fmt(x['download_s'])} | {fmt(x['load_s'])} | {fmt(x['embed_s'])} "
              f"| {fmt(x['per_doc_s'], 3)} | {fmt(x['full_estimate_min'])} | {fmt(x['query_s'], 3)} "
              f"| {x['mem_after_load_mb']:.0f} | {x['mem_peak_mb']:.0f} |")


if __name__ == "__main__":
    main()
