#!/usr/bin/env python3
"""
SAPEX-NG v3.2 Tier-2 High-Fidelity Multi-Hop Opaque Intra-AS ns-3.49 Shootout Runner.

Fans out all 10 Tier-2 scenarios (T2-1 .. T2-10) across >= 10 seeds/cell (>= 20 seeds for
T2-5 SBD Confusion Matrix) over 128 parallel workers directly invoking the optimized C++20
ns-3.49 binary (`ns3.49-sapex_v3_shootout-optimized`).
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
import subprocess
import sys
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
    "SAPEX_OUT_JSON",
    "ns3_tier2_shootout_results.json",
)

# Student-t critical values for 95% two-sided CI (df = n - 1)
_T_CRIT_95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
    6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
    14: 2.145, 19: 2.093, 29: 2.045,
}


def _t_crit(n):
    df = max(1, n - 1)
    if df in _T_CRIT_95:
        return _T_CRIT_95[df]
    if df >= 30:
        return 1.96
    keys = sorted(_T_CRIT_95.keys())
    for k in keys:
        if k >= df:
            return _T_CRIT_95[k]
    return 1.96


def build_jobs(seeds_main=10, seeds_sbd=20, seeds_heavy=10):
    jobs = []

    def add(scenario, subcase, algos, n_seeds, extra_flags=None):
        for algo in algos:
            for s in range(1, n_seeds + 1):
                jobs.append((scenario, subcase, algo, s, extra_flags or []))

    # T2-1: N=1 Path-Count Agnostic Check (0% probe, <5 us/tick, >=98% SP optimum)
    add("T2-1", "clean", ["p1_bbrv3q", "p2_copasf", "v21_cubic", "bbrv3_sp", "sp_cubic", "sp_bbr"], seeds_main)
    add("T2-1", "wire1", ["p1_bbrv3q", "p2_copasf", "v21_cubic", "bbrv3_sp", "sp_cubic", "sp_bbr"], seeds_main)
    add("T2-1", "cbr55_cb", ["p1_bbrv3q"], seeds_main)

    # T2-2: Multi-Hop Opaque Intra-AS vs Real ns-3 TcpCubic Across ALL 7 Queue Disciplines + src/dst/n_c=4
    q_algos = ["p1_bbrv3q", "p2_copasf", "v3_ext_olia", "v21_cubic", "mpquic_olia", "bbrv3_sp", "sp_cubic"]
    for sc in ["deep_fifo", "shallow_15p", "shallow_qbdp", "codel_ecn", "fq_codel", "pie_ecn", "l4s_codel"]:
        add("T2-2", sc, q_algos, seeds_main)
    for sc in ["src_as", "dst_as", "nc4"]:
        add("T2-2", sc, ["p1_bbrv3q", "v3_ext_olia", "mpquic_olia", "v21_cubic"], seeds_main)

    # T2-3: Multi-Hop Opaque Intra-AS vs Real ns-3 TcpBbr (v1), Draft BBRv3, Mixed CUBIC+BBR, Hetero RTT, 12-Flow
    b_algos = ["p1_bbrv3q", "p2_copasf", "v3_ext_olia", "v21_cubic", "mpquic_olia", "bbrv3_sp"]
    for sc in ["vs_bbr_fifo", "vs_bbr_fqcodel", "vs_bbr_codel", "vs_bbr3_fifo", "mixed_cubic_bbr", "hetero_rtt"]:
        add("T2-3", sc, b_algos, seeds_main)
    for sc in ["multi12_cubic", "multi12_bbr"]:
        add("T2-3", sc, ["p1_bbrv3q", "v3_ext_olia", "v21_cubic", "mpquic_olia"], seeds_heavy)

    # T2-4: Real 802.11ax Wi-Fi, 3% i.i.d., Gilbert-Elliott, LEO ±30ms Handover, Cap Swing, TBF Policer
    w_algos = ["p1_bbrv3q", "p2_copasf", "v21_cubic", "mpquic_olia", "bbrv3_sp", "copa_sp", "sp_cubic", "sp_bbr"]
    for sc in ["wifi_80211ax", "iid_3pct", "ge_fading", "leo_handover", "cap_swing", "tbf_policer"]:
        add("T2-4", sc, w_algos, seeds_main)

    # T2-5: Explicit Adversarial SBD Confusion Matrix (>=20 seeds!) + Visibility Boundary
    for sc in ["tp_src", "tp_transit", "tp_dst", "tp_asym_pre", "fp_i3a_sync", "fp_uncong_bridge", "vis_boundary"]:
        add("T2-5", sc, ["p1_bbrv3q"], seeds_sbd)
    add("T2-5", "vis_boundary", ["v3_ext_olia", "mpquic_olia"], seeds_main)

    # T2-6: Path-Count Scaling N in {3, 5, 500} + Hidden-Gem DAG + Corridor Collapse & Uncork
    for sc in ["n3", "n5", "n500_gem", "n500_collapse"]:
        add("T2-6", sc, ["p1_bbrv3q", "v3_ext_olia", "v21_cubic", "mpquic_olia", "sp_cubic", "sp_bbr"], seeds_heavy)

    # T2-7: Simultaneous 5-Class Mixed Workload (+ paired no-C4 control) + C2 Media vs CUBIC/BBR + C4 Scavenger + C5 CBR
    add("T2-7", "mixed_c1_c3_c4", ["p1_bbrv3q"], seeds_main)
    add("T2-7", "mixed_c1_c3_noc4", ["p1_bbrv3q"], seeds_main)
    add("T2-7", "c4_solo", ["p1_bbrv3q"], seeds_main)
    add("T2-7", "c2_vs_cubic", ["p1_bbrv3q", "v21_cubic"], seeds_main)
    add("T2-7", "c2_vs_bbr", ["p1_bbrv3q", "v21_cubic"], seeds_main)
    for sc in ["c5_eq_cbr", "c5_uneq_cbr", "c5_cb55"]:
        add("T2-7", sc, ["p1_bbrv3q"], seeds_main)

    # T2-8: Paired Full (RxTS+ECN+Coop) vs Unilateral RTT-Only
    for mode in ["clean", "wire1", "revstorm", "vscubic", "i3a"]:
        add("T2-8", f"full_{mode}", ["p1_bbrv3q"], seeds_main)
        add("T2-8", f"rttonly_{mode}", ["p1_bbrv3q"], seeds_main)

    # T2-9: Zero-Trust Failure Suite (0%-SCMP Single/Double Cut, Spoof Flood, Path Expiry)
    for sc in ["single_cut", "double_cut", "spoof_flood", "path_expiry"]:
        add("T2-9", sc, ["p1_bbrv3q", "v3_ext_olia", "mpquic_olia"], seeds_main)

    # T2-10: Scale-Invariance (5M / 50M / 200M / 1G / 1G-wire1) + Tight W_rx (128 / 256) @ 10:1 Skew
    for sc in ["rate_5m", "rate_50m", "rate_200m", "rate_1g", "rate_1g_wire1"]:
        add("T2-10", sc, ["p1_bbrv3q", "p2_copasf", "v21_cubic", "sp_cubic", "sp_bbr"], seeds_heavy)
    for sc in ["wrx_128_skew10", "wrx_256_skew10"]:
        add("T2-10", sc, ["p1_bbrv3q", "v3_ext_olia", "mpquic_olia", "sp_cubic", "sp_bbr"], seeds_main)

    return jobs


def run_one(bin_path, lib_path, job):
    scenario, subcase, algo, seed, extra = job
    cmd = [
        bin_path,
        f"--scenario={scenario}",
        f"--subcase={subcase}",
        f"--algo={algo}",
        f"--seed={seed}",
    ] + list(extra)
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = lib_path + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(f"Failed {job}: rc={proc.returncode}\nstderr={proc.stderr[:400]}")
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise RuntimeError(f"No JSON output for {job}: stdout={proc.stdout[:400]}")


def summarize(raw_records):
    grouped = {}
    for rec in raw_records:
        key = (rec["scenario"], rec["subcase"], rec["algo"])
        grouped.setdefault(key, []).append(rec["metrics"])

    summary = {}
    for (sc, sub, algo), mlist in sorted(grouped.items()):
        keys = sorted({k for m in mlist for k in m.keys()})
        agg = {"n": len(mlist)}
        for k in keys:
            vals = [m[k] for m in mlist if k in m and isinstance(m[k], (int, float)) and math.isfinite(m[k])]
            if not vals:
                continue
            n = len(vals)
            mean = sum(vals) / n
            var = sum((v - mean) ** 2 for v in vals) / max(1, n - 1) if n > 1 else 0.0
            sd = math.sqrt(var)
            ci95 = _t_crit(n) * sd / math.sqrt(n) if n > 1 else 0.0
            sv = sorted(vals)
            med = sv[n // 2] if n % 2 == 1 else 0.5 * (sv[n // 2 - 1] + sv[n // 2])
            agg[k] = {
                "mean": round(mean, 4),
                "ci95": round(ci95, 4),
                "sd": round(sd, 4),
                "median": round(med, 4),
                "min": round(sv[0], 4),
                "max": round(sv[-1], 4),
            }
        summary.setdefault(sc, {}).setdefault(sub, {})[algo] = agg
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default=DEFAULT_BIN)
    ap.add_argument("--lib", default=DEFAULT_LIB)
    ap.add_argument("--workers", type=int, default=128)
    ap.add_argument("--seeds-main", type=int, default=10)
    ap.add_argument("--seeds-sbd", type=int, default=20)
    ap.add_argument("--seeds-heavy", type=int, default=10)
    ap.add_argument("--filter", default="", help="Optional substring filter on scenario/subcase")
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()

    jobs = build_jobs(args.seeds_main, args.seeds_sbd, args.seeds_heavy)
    if args.filter:
        jobs = [j for j in jobs if args.filter in f"{j[0]}:{j[1]}:{j[2]}"]

    print(f"[Tier-2 ns-3.49 Shootout] Launching {len(jobs)} jobs across {args.workers} workers...", flush=True)
    t0 = time.time()
    records = []
    errors = []

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(run_one, args.bin, args.lib, j): j for j in jobs}
        done = 0
        for fut in as_completed(futs):
            j = futs[fut]
            done += 1
            try:
                records.append(fut.result())
            except Exception as exc:
                errors.append({"job": j, "error": str(exc)})
                print(f"[ERROR] {j}: {exc}", file=sys.stderr, flush=True)
            if done % 100 == 0 or done == len(jobs):
                el = time.time() - t0
                print(f"  progress: {done}/{len(jobs)} ({el:.1f}s, {len(errors)} errors)", flush=True)

    summary = summarize(records)
    payload = {
        "meta": {
            "total_jobs": len(jobs),
            "completed": len(records),
            "errors": len(errors),
            "elapsed_s": round(time.time() - t0, 2),
            "seeds_main": args.seeds_main,
            "seeds_sbd": args.seeds_sbd,
        },
        "summary": summary,
        "errors": errors,
    }
    with open(args.out, "w") as f:
        json.dump(payload, f, indent=2)
    print(f"[Tier-2 ns-3.49 Shootout] DONE in {payload['meta']['elapsed_s']}s -> {args.out} (errors={len(errors)})", flush=True)


if __name__ == "__main__":
    main()
