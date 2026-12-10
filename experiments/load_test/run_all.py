"""Run the herd sweep (run from the repo root, after make_inputs.py).

  python experiments/load_test/run_all.py            # full sweep
  python experiments/load_test/run_all.py --smoke    # 1 seed, 1 load_ratio, all algorithms

Writes results to experiments/load_test/out/ (one folder per run) and a summary CSV.
Existing run folders with a stats.json are skipped, so an interrupted sweep can be resumed.
"""
import argparse
import csv
import glob
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
cfg = json.load(open(os.path.join(HERE, "settings.json"), encoding="utf-8"))
OUT = os.path.join(HERE, "out")
GEANT = {"71-20965-br-fra-2", "71-11537-br-i2-2"}


def run_dir(algo, load_ratio, seed):
    return os.path.join(OUT, f"{algo}_load{load_ratio}_seed{seed}")


def run_one(job):
    algo, load_ratio, seed = job
    d = run_dir(algo, load_ratio, seed)
    if glob.glob(os.path.join(d, "**", "stats.json"), recursive=True):
        return job, "skipped"
    os.makedirs(d, exist_ok=True)
    conf = {
        "topology": os.path.join(HERE, "topologies", f"sciera_load{load_ratio}.json"),
        "traffic": os.path.join(HERE, "thundering_herd_long.json"),
        "algorithm": algo,
        "scenario": "thundering_herd_long",
        "output_dir": d,
        "experiment_name": "run",
        "parameters": {"seed": seed, "load_ratio": load_ratio},
    }
    conf_path = os.path.join(d, "config_in.json")
    json.dump(conf, open(conf_path, "w"), indent=1)
    with open(os.path.join(d, "stdout.log"), "w") as log:
        rc = subprocess.call([sys.executable, "main.py", "--config", conf_path], cwd=REPO,
                             stdout=log, stderr=subprocess.STDOUT)
    return job, f"exit {rc}"


def summarise(jobs):
    rows = []
    for algo, load_ratio, seed in jobs:
        found = glob.glob(os.path.join(run_dir(algo, load_ratio, seed), "**", "stats.json"), recursive=True)
        if not found:
            continue
        with open(found[0], encoding="utf-8") as f:
            m = json.load(f)["metrics"]
        g = m["global"]
        fair = m.get("fairness", {})
        total = geant = 0
        csv_path = os.path.join(os.path.dirname(found[0]), "per_path_stats.csv")
        with open(csv_path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                hops = r["path"].split(" -> ")
                n = int(r["packets_forwarded"])
                total += n
                if any({a, b} == GEANT for a, b in zip(hops, hops[1:])):
                    geant += n
        rows.append({
            "algorithm": algo, "load_ratio": load_ratio,
            "core_capacity_mbps": round(cfg["peak_offered_mbps"] / load_ratio), "seed": seed,
            "sent": g["total_packets_sent"], "received": g["total_packets_received"],
            "lost": g["total_packets_lost"], "unaccounted": g["total_packets_unaccounted"],
            "loss_pct": g["packet_loss_rate_percent"],
            "goodput_mbps": g.get("aggregate_goodput_mbps", 0),
            "reordering_pct": g.get("reordering_rate_percent", 0),
            "latency_avg_ms": g["latency_avg_ms"], "latency_p99_ms": g["latency_p99_ms"],
            "path_switches": g["total_path_switches"],
            "goodput_jfi": fair.get("global_jfi", ""),
            "core_load_jfi": fair.get("core_link_load_jfi", ""),
            "peak_core_share": fair.get("peak_core_link_share", ""),
            "geant_i2_share": round(geant / total, 4) if total else None,
        })
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true")
    args = ap.parse_args()
    load_ratios = [1.25] if args.smoke else cfg["load_ratios"]
    seeds = [1] if args.smoke else cfg["seeds"]
    jobs = [(a, r, s) for r in load_ratios for a in cfg["algorithms"] for s in seeds]
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    os.makedirs(OUT, exist_ok=True)
    json.dump({"git_commit": commit, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "config": cfg, "jobs": len(jobs)},
              open(os.path.join(OUT, "sweep_meta.json"), "w"), indent=1)
    print(f"{len(jobs)} runs, {cfg['workers']} workers, commit {commit[:8]}")
    with ThreadPoolExecutor(cfg["workers"]) as ex:
        for i, (job, status) in enumerate(ex.map(run_one, jobs), 1):
            print(f"[{i}/{len(jobs)}] {job} {status}", flush=True)
    rows = summarise(jobs)
    name = "summary_smoke.csv" if args.smoke else "summary.csv"
    if rows:
        with open(os.path.join(OUT, name), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    print("summary ->", os.path.join(OUT, name), f"({len(rows)} rows)")
