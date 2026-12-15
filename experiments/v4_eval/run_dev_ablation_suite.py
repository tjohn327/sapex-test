#!/usr/bin/env python3
"""
SAPEX-NG v4.0 Phase B Development, Matched-Baseline & Occam's Razor Ablation Runner.

Runs strictly on the labeled DEV suite (NEVER touches S-HELDOUT!).
Designed for 128-240 parallel workers on 256-core gpuserver using the optimized
C++20 ns-3.49 binary (`ns3.49-sapex_v4_shootout-optimized`).

Modes:
  --mode smoke        Fast 1-seed end-to-end diagnostic across every scenario & baseline
  --mode dev          Full 5-seed DEV suite + matched baselines + single-factor ablations
  --mode sensitivity  +/-25% parameter perturbation sweep on DEV (anti-overfitting check!)
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
import subprocess
import sys
import time

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
DEFAULT_BIN = os.environ.get(
    "SAPEX_V4_BIN",
    os.environ.get(
        "SAPEX_NS3_BIN",
        os.path.join(REPO_ROOT, "ns3", "build", "scratch", "sapex_v4", "ns3.49-sapex_v4_shootout-optimized"),
    ),
)
DEFAULT_LIB = os.environ.get(
    "SAPEX_NS3_LIB",
    os.path.join(REPO_ROOT, "ns3", "build", "lib"),
)


def build_jobs(mode: str, n_seeds: int):
    jobs = []

    def add(scenario, subcase, algos, seeds, extra=None, tag=""):
        for algo in algos:
            for s in range(1, seeds + 1):
                jobs.append((scenario, subcase, algo, s, list(extra or []), tag))

    if mode == "fast-smoke":
        # ~10-second canary suite: all 7 RECONCILE subcases + key DEV failure-mode sentinels!
        for sc in ["n1_clean_45m", "n1_wire3_45m", "n1_policer_25m", "cubic_fifo_45m_iso",
                   "cubic_fqcodel_45m", "bbr_fifo_45m_iso", "mp_2path_shared_20m_iso"]:
            add("RECONCILE", sc, ["sapex_v4"], max(1, min(n_seeds, 3)))
        add("T2-2", "deep_fifo", ["sapex_v4"], max(1, min(n_seeds, 3)))
        add("T2-2", "l4s_codel", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("T2-3", "vs_bbr_codel", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("T2-3", "vs_bbr3_fifo", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("T2-4", "iid_3pct", ["sapex_v4"], max(1, min(n_seeds, 3)))
        add("T2-4", "leo_handover", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("T2-5", "tp_transit", ["sapex_v4"], max(1, min(n_seeds, 3)))
        add("T2-5", "fp_i3a_sync", ["sapex_v4"], max(1, min(n_seeds, 3)))
        add("T2-6", "n500_gem", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("T2-7", "c2_vs_cubic", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("T2-7", "mixed_c1_c3_c4", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("T2-10", "wrx_128_skew10", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("S-SCALE", "m10_cubic", ["sapex_v4"], max(1, min(n_seeds, 2)))
        return jobs

    if mode == "smoke":
        # 1-seed diagnostic sweep across every core regime
        add("T2-1", "clean", ["sapex_v4", "bbrv3_sp", "sp_cubic", "sp_bbr"], 1)
        for sc in ["deep_fifo", "shallow_15p", "codel_ecn", "fq_codel", "pie_ecn", "l4s_codel", "nc4"]:
            add("T2-2", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "mp_balia", "oracle_sbd"], 1)
        for sc in ["vs_bbr_fifo", "vs_bbr_codel", "vs_bbr3_fifo", "mixed_cubic_bbr", "hetero_rtt"]:
            add("T2-3", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "mp_wvegas"], 1)
        for sc in ["wifi_80211ax", "iid_3pct", "ge_fading", "leo_handover", "tbf_policer"]:
            add("T2-4", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "leocc_sp", "bbrv3_sp"], 1)
        for sc in ["tp_transit", "tp_asym_pre", "fp_i3a_sync", "fp_uncong_bridge", "vis_boundary"]:
            add("T2-5", sc, ["sapex_v4", "rfc8382_sbd", "umcc_sbd"], 1)
        for sc in ["n5", "n500_gem"]:
            add("T2-6", sc, ["sapex_v4", "oracle_path", "dpp_v32", "greedy_disjoint", "random_probe"], 1)
        add("T2-10", "wrx_128_skew10", ["sapex_v4", "blest_only", "ecf_sched", "mpquic_olia"], 1)
        for sc in ["m6_cubic", "m10_cubic", "m10_bbr", "m10_mixed"]:
            add("S-SCALE", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "oracle_sbd"], 1)
        for sc in ["comb_wire_rev_leo", "comb_cubic_opaque_m10", "comb_wire_cubic_wrx", "comb_policer_cut_expiry", "comb_l4s_classic_bbr"]:
            add("S-COMB", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia"], 1)
        add("S-SBD-LIFE", "healthy_overlap_opaque", ["sapex_v4", "rfc8382_sbd"], 1)
        add("S-SBD-LIFE", "healthy_overlap_opaque", ["sapex_v4"], 1, ["--ablate=edge_exon"], "ablate=edge_exon")
        return jobs

    if mode == "dev":
        # 1. Core DEV baselines
        add("T2-1", "clean", ["sapex_v4", "bbrv3_sp", "sp_cubic", "sp_bbr"], n_seeds)
        add("T2-1", "wire1", ["sapex_v4", "bbrv3_sp", "sp_cubic"], n_seeds)
        for sc in ["deep_fifo", "shallow_15p", "shallow_qbdp", "codel_ecn", "fq_codel", "pie_ecn", "l4s_codel", "nc4"]:
            add("T2-2", sc, ["sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "mp_balia", "mp_wvegas", "rfc8382_sbd", "oracle_sbd", "prague_mp"], n_seeds)
        for sc in ["vs_bbr_fifo", "vs_bbr_codel", "vs_bbr_fqcodel", "vs_bbr3_fifo", "mixed_cubic_bbr", "hetero_rtt"]:
            add("T2-3", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "mp_balia", "oracle_sbd"], n_seeds)
        for sc in ["wifi_80211ax", "iid_3pct", "ge_fading", "leo_handover", "cap_swing", "tbf_policer"]:
            add("T2-4", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "leocc_sp", "bbrv3_sp", "sp_cubic"], n_seeds)
        for sc in ["tp_src", "tp_transit", "tp_dst", "tp_asym_pre", "fp_i3a_sync", "fp_uncong_bridge", "vis_boundary"]:
            add("T2-5", sc, ["sapex_v4", "rfc8382_sbd", "umcc_sbd"], max(n_seeds, 10))
        for sc in ["n3", "n5", "n500_gem", "n500_collapse"]:
            add("T2-6", sc, ["sapex_v4", "oracle_path", "dpp_v32", "greedy_disjoint", "random_probe", "mpquic_olia"], n_seeds)
        for sc in ["wrx_128_skew10", "wrx_256_skew10"]:
            add("T2-10", sc, ["sapex_v4", "blest_only", "ecf_sched", "mpquic_olia"], n_seeds)
        for sc in ["m6_cubic", "m10_cubic", "m10_bbr", "m10_mixed"]:
            add("S-SCALE", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "oracle_sbd"], n_seeds)
        for sc in ["comb_wire_rev_leo", "comb_cubic_opaque_m10", "comb_wire_cubic_wrx", "comb_policer_cut_expiry", "comb_l4s_classic_bbr"]:
            add("S-COMB", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia"], n_seeds)
        add("S-SBD-LIFE", "healthy_overlap_opaque", ["sapex_v4", "rfc8382_sbd"], max(n_seeds, 6))

        # 2. Unbundled Single-Factor Deletion Ablations (Occam's Razor Test!)
        abl_matrix = [
            ("T2-6", "n500_gem", "curation_ablation"),
            ("T2-6", "n500_gem", "peeling"),
            ("T2-5", "tp_transit", "active_sbd"),
            ("T2-5", "fp_i3a_sync", "active_sbd"),
            ("S-SBD-LIFE", "disjoint_sync_burst_300s", "active_sbd"),
            ("S-SCALE", "m10_cubic", "passive_sbd"),
            ("S-SCALE", "m10_cubic", "null_power"),
            ("S-SBD-LIFE", "healthy_overlap_opaque", "edge_exon"),
            ("T2-2", "deep_fifo", "cluster_cc"),
            ("T2-2", "codel_ecn", "cluster_cc"),
            ("T2-4", "iid_3pct", "p3_wireless"),
            ("T2-4", "ge_fading", "p3_wireless"),
            ("T2-2", "deep_fifo", "p3_wireless"),
            ("T2-4", "leo_handover", "p2_handover"),
            ("T2-10", "wrx_128_skew10", "wrx_gate"),
            ("T2-2", "l4s_codel", "l4s_fallback"),
        ]
        for sc, sub, ab in abl_matrix:
            add(sc, sub, ["sapex_v4"], n_seeds, [f"--ablate={ab}"], f"ablate={ab}")
        return jobs

    if mode == "sensitivity":
        # +/-25% perturbation of every core dimensionless parameter on DEV
        perturbs = [
            ("sbd_alpha=0.005", ["--sbd_alpha=0.005"]),
            ("sbd_alpha=0.02", ["--sbd_alpha=0.02"]),
            ("lockin_eps=0.12", ["--lockin_eps=0.12"]),
            ("lockin_eps=0.20", ["--lockin_eps=0.20"]),
            ("p4_deep_q=0.55", ["--p4_deep_q=0.55"]),
            ("p4_deep_q=0.95", ["--p4_deep_q=0.95"]),
            ("wrx_safety=0.65", ["--wrx_safety=0.65"]),
            ("wrx_safety=0.95", ["--wrx_safety=0.95"]),
            ("b_slew=0.16", ["--b_slew=0.16"]),
            ("b_slew=0.28", ["--b_slew=0.28"]),
        ]
        probe_cases = [
            ("T2-2", "deep_fifo"),
            ("T2-3", "vs_bbr3_fifo"),
            ("T2-4", "iid_3pct"),
            ("T2-5", "tp_transit"),
            ("T2-5", "fp_i3a_sync"),
            ("T2-6", "n500_gem"),
            ("T2-7", "c5_cb55"),
            ("T2-10", "wrx_128_skew10"),
            ("T2-10", "wrx_256_skew10"),
            ("S-SCALE", "m10_cubic"),
        ]
        for sc, sub in probe_cases:
            add(sc, sub, ["sapex_v4"], n_seeds, [], "default")
            for pname, pflags in perturbs:
                add(sc, sub, ["sapex_v4"], n_seeds, pflags, pname)
        return jobs

    raise ValueError(f"Unknown mode: {mode}")


def run_one(bin_path, lib_path, job):
    scenario, subcase, algo, seed, extra, tag = job
    cmd = [
        bin_path,
        f"--scenario={scenario}",
        f"--subcase={subcase}",
        f"--algo={algo}",
        f"--seed={seed}",
    ] + extra
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = lib_path + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=240)
    if proc.returncode != 0:
        raise RuntimeError(f"Failed {job}: rc={proc.returncode}\nstderr={proc.stderr[:400]}")
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            rec = json.loads(line)
            if tag:
                rec["algo"] = f"{algo}[{tag}]"
            return rec
    raise RuntimeError(f"No JSON output for {job}: stdout={proc.stdout[:400]}")


def summarize(records):
    grouped = {}
    for rec in records:
        grouped.setdefault((rec["scenario"], rec["subcase"], rec["algo"]), []).append(rec["metrics"])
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
            sd = math.sqrt(sum((v - mean) ** 2 for v in vals) / max(1, n - 1)) if n > 1 else 0.0
            agg[k] = {"mean": round(mean, 3), "sd": round(sd, 3), "min": round(min(vals), 3), "max": round(max(vals), 3)}
        summary.setdefault(sc, {}).setdefault(sub, {})[algo] = agg
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default=DEFAULT_BIN)
    ap.add_argument("--lib", default=DEFAULT_LIB)
    ap.add_argument("--mode", choices=["fast-smoke", "smoke", "dev", "sensitivity"], default="smoke")
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--workers", type=int, default=160)
    ap.add_argument("--out", default="dev_v4_results.json")
    args = ap.parse_args()

    jobs = build_jobs(args.mode, args.seeds)
    print(f"[SAPEX-NG v4.0 {args.mode.upper()}] Launching {len(jobs)} ns-3.49 jobs across {args.workers} workers...", flush=True)
    t0 = time.time()
    records, errors = [], []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(run_one, args.bin, args.lib, j): j for j in jobs}
        done = 0
        for fut in as_completed(futs):
            done += 1
            j = futs[fut]
            try:
                records.append(fut.result())
            except Exception as exc:
                errors.append({"job": j, "error": str(exc)})
                print(f"[ERROR] {j}: {exc}", file=sys.stderr, flush=True)
            if done % 50 == 0 or done == len(jobs):
                print(f"  progress: {done}/{len(jobs)} ({time.time() - t0:.1f}s, {len(errors)} errors)", flush=True)

    summary = summarize(records)
    payload = {
        "meta": {"mode": args.mode, "total_jobs": len(jobs), "completed": len(records), "errors": len(errors), "elapsed_s": round(time.time() - t0, 2)},
        "summary": summary,
        "errors": errors[:20],
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"[DONE] Saved {args.out} ({len(records)}/{len(jobs)} ok, {len(errors)} errors, {time.time() - t0:.1f}s)", flush=True)
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
