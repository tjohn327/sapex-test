#!/usr/bin/env python3
"""
SAPEX-NG v3.2 Isolated Single-Process ns-3.49 CPU & Memory Benchmark (35 runs).

Runs 7 canonical scaling cells x 5 seeds strictly sequentially (workers=1) to measure
uncontended per-tick CPU latency and per-ACK nanosecond cost across N=1, 3, 5, and 500.
"""

import argparse
import json
import math
import os
import subprocess
import time

DEFAULT_BIN = os.environ.get(
    "SAPEX_NS3_BIN",
    "/home/tony/sapex-scratch/ns3/ns-3.49/build/scratch/sapex_v3/ns3.49-sapex_v3_shootout-optimized",
)
DEFAULT_LIB = os.environ.get(
    "SAPEX_NS3_LIB",
    "/home/tony/sapex-scratch/ns3/ns-3.49/build/lib",
)
DEFAULT_OUT = os.environ.get(
    "SAPEX_CPU_OUT_JSON",
    "ns3_tier2_cpu_isolated.json",
)

_T_CRIT_95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
    6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
}


def _t_crit(n):
    df = max(1, n - 1)
    if df in _T_CRIT_95:
        return _T_CRIT_95[df]
    return 1.96


CELLS = [
    ("T2-1", "clean", "p1_bbrv3q"),
    ("T2-6", "n3", "p1_bbrv3q"),
    ("T2-6", "n5", "p1_bbrv3q"),
    ("T2-6", "n500_gem", "p1_bbrv3q"),
    ("T2-6", "n500_collapse", "p1_bbrv3q"),
    ("T2-6", "n500_gem", "v3_ext_olia"),
    ("T2-6", "n500_gem", "mpquic_olia"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default=DEFAULT_BIN)
    ap.add_argument("--lib", default=DEFAULT_LIB)
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()

    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = args.lib + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")

    runs = []
    t0 = time.time()
    for sc, sub, algo in CELLS:
        for seed in range(1, args.seeds + 1):
            cmd = [args.bin, f"--scenario={sc}", f"--subcase={sub}", f"--algo={algo}", f"--seed={seed}"]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, timeout=180)
            if proc.returncode != 0:
                raise RuntimeError(f"rc={proc.returncode} {cmd}: {proc.stderr[:300]}")
            rec = None
            for line in reversed(proc.stdout.strip().splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    rec = json.loads(line)
                    break
            if rec is None:
                raise RuntimeError(f"No JSON output for {cmd}")
            runs.append(rec)

    summary = {}
    for sc, sub, algo in CELLS:
        rows = [r["metrics"] for r in runs if r["scenario"] == sc and r["subcase"] == sub and r["algo"] == algo]
        key = f"{sc}:{sub}:{algo}"
        cell = {"n": len(rows)}
        for mk in ["tick_us_mean", "tick_us_p95", "ack_ns_mean", "ack_ns_p95", "mem_kb", "goodput_mbps"]:
            vals = [float(r[mk]) for r in rows if mk in r]
            if vals:
                m = sum(vals) / len(vals)
                sd = math.sqrt(sum((x - m) ** 2 for x in vals) / max(1, len(vals) - 1)) if len(vals) > 1 else 0.0
                cell[mk] = {"mean": round(m, 4), "ci95": round(_t_crit(len(vals)) * sd / math.sqrt(len(vals)), 4)}
        summary[key] = cell

    payload = {
        "meta": {"mode": "isolated_single_process", "seeds": args.seeds, "elapsed_s": round(time.time() - t0, 2)},
        "summary": summary,
        "runs": runs,
    }
    with open(args.out, "w") as f:
        json.dump(payload, f, indent=2)
    print(f"[Isolated CPU Bench] {len(runs)} runs DONE in {payload['meta']['elapsed_s']}s -> {args.out}")


if __name__ == "__main__":
    main()
