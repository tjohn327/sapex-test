#!/usr/bin/env python3
"""
SAPEX-NG v3.2 ns-3.49 LOO Mechanism Ablation, +/-25%/+/-50% Parameter Sensitivity,
and Lock-In Matched-Filter SNR Frontier Runner.

Generates a single reproducible JSON archive (`ns3_v32_ablations_sensitivity.json`)
containing:
  1. Full 9x9 Leave-One-Out (LOO) mechanism ablation matrix (n=10 seeds/cell)
  2. +/-25% and +/-50% parameter sensitivity sweeps across 6 key parameters (n=10 seeds/cell)
  3. Lock-In SNR & competing-RTT dominance frontier (Recall & FPR vs SNR, n=10 seeds/cell)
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
    "SAPEX_ABL_OUT_JSON",
    "ns3_v32_ablations_sensitivity.json",
)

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
    for k in sorted(_T_CRIT_95.keys()):
        if k >= df:
            return _T_CRIT_95[k]
    return 1.96


def build_jobs(seeds=10):
    jobs = []

    def add(group, label, scenario, subcase, extra_flags):
        for s in range(1, seeds + 1):
            jobs.append((group, label, scenario, subcase, s, list(extra_flags)))

    # ------------------------------------------------------------------
    # 1. Symmetric 9x9 Leave-One-Out (LOO) Mechanism Ablation Matrix
    # ------------------------------------------------------------------
    loo_variants = [
        ("full_v32", "none"),
        ("minus_lockin", "lockin"),
        ("minus_causal_wireless", "causal_wireless"),
        ("minus_ny_ratchet", "ny_ratchet"),
        ("minus_unit_prop", "unit_prop"),
        ("minus_l4s_fallback", "l4s_fallback"),
        ("minus_leocc", "leocc"),
        ("minus_policer", "policer"),
        ("minus_wrx_gate", "wrx_gate"),
    ]
    loo_scenarios = [
        ("T2-2", "deep_fifo"),
        ("T2-2", "l4s_codel"),
        ("T2-3", "vs_bbr_codel"),
        ("T2-4", "iid_3pct"),
        ("T2-4", "leo_handover"),
        ("T2-4", "tbf_policer"),
        ("T2-5", "vis_boundary"),
        ("T2-6", "n500_gem"),
        ("T2-10", "wrx_128_skew10"),
    ]
    for v_name, ab_flag in loo_variants:
        for sc, sub in loo_scenarios:
            add("loo_ablation", v_name, sc, sub, [f"--ablate={ab_flag}"])

    # ------------------------------------------------------------------
    # 2. +/-25% and +/-50% Parameter Sensitivity Sweeps
    # ------------------------------------------------------------------
    scales = [0.50, 0.75, 1.00, 1.25, 1.50]

    for sc_val in scales:
        lbl = f"eps_scale={sc_val:.2f}"
        for sc, sub in [("T2-5", "tp_transit"), ("T2-5", "fp_i3a_sync"), ("T2-2", "deep_fifo")]:
            add("sens_eps", lbl, sc, sub, [f"--eps_scale={sc_val}"])

    for sc_val in scales:
        lbl = f"z_scale={sc_val:.2f}"
        for sc, sub in [("T2-5", "tp_transit"), ("T2-5", "tp_asym_pre"), ("T2-5", "fp_i3a_sync")]:
            add("sens_z_th", lbl, sc, sub, [f"--z_scale={sc_val}"])

    for sc_val in scales:
        ny_v = round(0.55 * sc_val, 4)
        lbl = f"ny_bloat={ny_v:.4f}"
        for sc, sub in [("T2-2", "deep_fifo"), ("T2-3", "vs_bbr_codel"), ("T2-3", "vs_bbr_fifo")]:
            add("sens_ny_bloat", lbl, sc, sub, [f"--ny_bloat={ny_v}"])

    for sc_val in scales:
        lbl = f"q_scale={sc_val:.2f}"
        for sc, sub in [("T2-4", "iid_3pct"), ("T2-2", "shallow_qbdp"), ("T2-4", "tbf_policer")]:
            add("sens_q_empty", lbl, sc, sub, [f"--q_scale={sc_val}"])

    for sc_val in scales:
        tc_v = round(1500.0 * sc_val, 1)
        lbl = f"t_curate={tc_v:.0f}"
        for sc, sub in [("T2-6", "n500_gem"), ("T2-6", "n500_collapse")]:
            add("sens_t_curate", lbl, sc, sub, [f"--t_curate={tc_v}"])

    for sc_val in scales:
        bs_v = round(0.22 * sc_val, 4)
        lbl = f"b_slew={bs_v:.4f}"
        for sc, sub in [("T2-7", "c5_uneq_cbr"), ("T2-6", "n500_gem")]:
            add("sens_b_slew", lbl, sc, sub, [f"--b_slew={bs_v}"])

    # ------------------------------------------------------------------
    # 3. Lock-In Matched-Filter SNR & Competing-RTT Dominance Frontier
    # ------------------------------------------------------------------
    for r_ratio in [1.0, 1.5, 2.0, 2.5, 3.0, 4.0]:
        add(
            "snr_tcp_rtt",
            f"rtt_ratio={r_ratio:.1f}",
            "T2-SNR",
            "shared_tcp_rtt",
            [f"--snr_rtt_ratio={r_ratio}"],
        )

    for bg_f in [0.00, 0.20, 0.40, 0.55, 0.70, 0.80, 0.88]:
        add(
            "snr_bg_shared",
            f"bg_frac={bg_f:.2f}",
            "T2-SNR",
            "shared_bg_frac",
            [f"--snr_bg_frac={bg_f}"],
        )
        add(
            "snr_bg_disjoint",
            f"bg_frac={bg_f:.2f}",
            "T2-SNR",
            "disjoint_bg_frac",
            [f"--snr_bg_frac={bg_f}"],
        )

    return jobs


def run_one(bin_path, lib_path, job):
    group, label, scenario, subcase, seed, extra = job
    cmd = [
        bin_path,
        f"--scenario={scenario}",
        f"--subcase={subcase}",
        "--algo=p1_bbrv3q",
        f"--seed={seed}",
    ] + list(extra)
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = lib_path + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(f"rc={proc.returncode} cmd={' '.join(cmd)} err={proc.stderr.strip()[:400]}")
    for line in reversed(proc.stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            rec = json.loads(line)
            rec["group"] = group
            rec["label"] = label
            return rec
    raise RuntimeError(f"No JSON output for {job}: stdout={proc.stdout[:200]} stderr={proc.stderr[:200]}")


def summarize(records):
    buckets = {}
    for rec in records:
        key = (rec["group"], rec["label"], rec["scenario"], rec["subcase"])
        buckets.setdefault(key, []).append(rec)

    out = {}
    for (group, label, sc, sub), rows in sorted(buckets.items()):
        g_map = out.setdefault(group, {})
        l_map = g_map.setdefault(label, {})
        cell_key = f"{sc}:{sub}"
        metric_keys = sorted(
            {k for r in rows for k, v in (r.get("metrics") or {}).items() if isinstance(v, (int, float))}
        )
        stats = {"n": len(rows)}
        for mk in metric_keys:
            vals = [
                float(r["metrics"][mk])
                for r in rows
                if isinstance((r.get("metrics") or {}).get(mk), (int, float))
            ]
            # Filter out unconfirmed sentinel (-1.0) when computing conditional confirmation latency
            if mk == "confirm_ms":
                vals = [v for v in vals if v > 0.0]
                if not vals:
                    stats[mk] = {"mean": -1.0, "ci95": 0.0, "min": -1.0, "max": -1.0, "n_valid": 0}
                    continue
            if not vals:
                continue
            mean = sum(vals) / len(vals)
            if len(vals) > 1:
                var = sum((x - mean) ** 2 for x in vals) / (len(vals) - 1)
                sd = math.sqrt(var)
                ci95 = _t_crit(len(vals)) * sd / math.sqrt(len(vals))
            else:
                sd = 0.0
                ci95 = 0.0
            entry = {
                "mean": round(mean, 4),
                "ci95": round(ci95, 4),
                "min": round(min(vals), 4),
                "max": round(max(vals), 4),
            }
            if mk == "confirm_ms":
                entry["n_valid"] = len(vals)
            stats[mk] = entry
        l_map[cell_key] = stats
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default=DEFAULT_BIN)
    ap.add_argument("--lib", default=DEFAULT_LIB)
    ap.add_argument("--workers", type=int, default=128)
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--filter", default="")
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()

    jobs = build_jobs(args.seeds)
    if args.filter:
        jobs = [j for j in jobs if args.filter in f"{j[0]}:{j[1]}:{j[2]}:{j[3]}"]

    print(f"[v3.2 ns-3.49 Ablations/Sensitivity/SNR] Launching {len(jobs)} jobs across {args.workers} workers...", flush=True)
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
            "seeds": args.seeds,
        },
        "summary": summary,
        "errors": errors,
    }
    with open(args.out, "w") as f:
        json.dump(payload, f, indent=2)
    print(f"[v3.2 ns-3.49 Ablations/Sensitivity/SNR] DONE in {payload['meta']['elapsed_s']}s -> {args.out} (errors={len(errors)})", flush=True)


if __name__ == "__main__":
    main()
