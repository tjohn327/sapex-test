#!/usr/bin/env python3
"""
SAPEX-NG v4.1 Phase B Development, Matched-Baseline & Occam's Razor Ablation Runner.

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
        add("T2-4", "wifi_5g_disjoint", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("T2-4", "wifi_5g_disjoint", ["sapex_v4"], max(1, min(n_seeds, 2)), ["--ablate=iface_aware"], "ablate=iface_aware")
        add("T2-4", "wifi_5g_dst_bn", ["sapex_v4"], max(1, min(n_seeds, 2)))
        add("T2-4", "wifi_5g_dst_bn", ["sapex_v4"], max(1, min(n_seeds, 2)), ["--ablate=iface_aware"], "ablate=iface_aware")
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
        for sc in ["wifi_5g_disjoint", "wifi_5g_dst_bn"]:
            add("T2-4", sc, ["sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "rfc8382_sbd", "oracle_sbd"], n_seeds)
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
        add("S-SBD-LIFE", "disjoint_sync_burst_300s", ["sapex_v4", "rfc8382_sbd"], n_seeds)
        add("S-SBD-LIFE", "disjoint_sync_burst_300ep", ["sapex_v4"], n_seeds)
        for bg in (0.50, 0.70):
            add("T2-SNR", "shared_bg_frac", ["sapex_v4", "rfc8382_sbd"], n_seeds, [f"--snr_bg_frac={bg}"], f"bg={bg}")
            add("T2-SNR", "shared_bg_frac", ["sapex_v4"], n_seeds, [f"--snr_bg_frac={bg}", "--ablate=null_power"], f"bg={bg},ablate=null_power")

        # 2. Unbundled Single-Factor Deletion Ablations (Occam's Razor Test! Symmetric seeds with base!)
        s_t25 = max(n_seeds, 10)
        s_ho = max(n_seeds, 6)
        abl_matrix = [
            ("T2-6", "n500_gem", "curation_ablation", n_seeds),
            ("T2-6", "n500_gem", "peeling", n_seeds),
            ("T2-5", "tp_transit", "active_sbd", s_t25),
            ("T2-5", "fp_i3a_sync", "active_sbd", s_t25),
            ("S-SBD-LIFE", "disjoint_sync_burst_300s", "active_sbd", n_seeds),
            ("S-SCALE", "m10_cubic", "null_power", n_seeds),
            ("S-SBD-LIFE", "healthy_overlap_opaque", "edge_exon", s_ho),
            ("T2-2", "deep_fifo", "cluster_cc", n_seeds),
            ("T2-2", "codel_ecn", "cluster_cc", n_seeds),
            ("T2-4", "iid_3pct", "p3_wireless", n_seeds),
            ("T2-4", "ge_fading", "p3_wireless", n_seeds),
            ("T2-2", "deep_fifo", "p3_wireless", n_seeds),
            ("T2-4", "leo_handover", "p2_handover", n_seeds),
            ("T2-10", "wrx_128_skew10", "wrx_gate", n_seeds),
            ("T2-2", "l4s_codel", "l4s_fallback", n_seeds),
            ("T2-4", "wifi_5g_disjoint", "iface_aware", n_seeds),
            ("T2-4", "wifi_5g_dst_bn", "iface_aware", n_seeds),
        ]
        for sc, sub, ab, ab_seeds in abl_matrix:
            add(sc, sub, ["sapex_v4"], ab_seeds, [f"--ablate={ab}"], f"ablate={ab}")
        return jobs

    if mode == "sensitivity":
        # +/-25% perturbation of every core dimensionless parameter on DEV
        perturbs = [
            ("sbd_alpha=0.005", ["--sbd_alpha=0.005"]),
            ("sbd_alpha=0.02", ["--sbd_alpha=0.02"]),
            ("lockin_eps=0.12", ["--lockin_eps=0.12"]),
            ("lockin_eps=0.20", ["--lockin_eps=0.20"]),
            ("p4_deep_q=0.75", ["--p4_deep_q=0.75"]),
            ("p4_deep_q=1.25", ["--p4_deep_q=1.25"]),
            ("wrx_safety=0.65", ["--wrx_safety=0.65"]),
            ("wrx_safety=0.95", ["--wrx_safety=0.95"]),
            ("b_slew=0.16", ["--b_slew=0.16"]),
            ("b_slew=0.28", ["--b_slew=0.28"]),
            ("slow_veto_thresh=0.27", ["--slow_veto_thresh=0.27"]),
            ("slow_veto_thresh=0.45", ["--slow_veto_thresh=0.45"]),
        ]
        probe_cases = [
            ("T2-2", "deep_fifo"),
            ("T2-3", "vs_bbr3_fifo"),
            ("T2-4", "iid_3pct"),
            ("T2-4", "wifi_5g_disjoint"),
            ("T2-4", "wifi_5g_dst_bn"),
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


def exact_cp_ub95(k: int, n: int, alpha: float = 0.05) -> float:
    if n <= 0 or k >= n:
        return 1.0
    if k <= 0:
        return 1.0 - (alpha ** (1.0 / n))

    def binom_cdf(p: float) -> float:
        if p <= 0.0:
            return 1.0
        if p >= 1.0:
            return 0.0
        lp = math.log(p)
        lq = math.log1p(-p)
        log_nf = math.lgamma(n + 1)
        tot = 0.0
        for i in range(k + 1):
            tot += math.exp(log_nf - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq)
        return tot

    lo, hi = k / n, 1.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if binom_cdf(mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def mean_ci95(vals):
    n = len(vals)
    if n == 0:
        return 0.0, 0.0, 0.0
    m = sum(vals) / n
    if n < 2:
        return m, 0.0, 0.0
    sd = math.sqrt(sum((x - m) ** 2 for x in vals) / (n - 1))
    _t975 = {
        1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
        6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
        11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314,
        16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930, 20: 2.0860,
    }
    df = n - 1
    if df in _t975:
        t_crit = _t975[df]
    else:
        z = 1.959964
        t_crit = z + (z**3 + z) / (4.0 * df) + (5.0 * z**5 + 16.0 * z**3 + 3.0 * z) / (96.0 * df * df)
    return m, sd, t_crit * sd / math.sqrt(n)


def git_head_commit() -> str:
    try:
        return subprocess.check_output(["git", "-C", REPO_ROOT, "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return "unknown"


def summarize(records):
    grouped = {}
    for rec in records:
        grouped.setdefault((rec["scenario"], rec["subcase"], rec["algo"]), []).append(rec["metrics"])
    summary = {}
    bin_keys = {"lifetime_fp", "false_pos", "sbd_confirmed", "sbd_active_confirmed", "sbd_passive_confirmed", "sbd_exonerated", "lifetime_tp"}
    for (sc, sub, algo), mlist in sorted(grouped.items()):
        keys = sorted({k for m in mlist for k in m.keys()})
        agg = {"n": len(mlist)}
        for k in keys:
            vals = [m[k] for m in mlist if k in m and isinstance(m[k], (int, float)) and math.isfinite(m[k])]
            if not vals:
                continue
            if k in bin_keys:
                elig_list = [
                    mv for mv in mlist
                    if k in mv and isinstance(mv[k], (int, float)) and math.isfinite(mv[k])
                    and (mv.get("sbd_eligible", 1.0) > 0.5)
                    and (mv.get("eligible_disjoint_opp", 1.0) > 0.5)
                    and not (k in ("sbd_confirmed", "sbd_active_confirmed", "sbd_passive_confirmed", "lifetime_tp") and mv.get("is_fq_codel", 0.0) > 0.5)
                ]
                bvals = [1.0 if mv[k] > 0.5 else 0.0 for mv in elig_list]
                k_cnt = sum(1 for v in bvals if v > 0.5)
                n_elig = len(elig_list)
                mean, sd, ci = mean_ci95(bvals)
                agg[k] = {
                    "mean": round(mean, 4),
                    "sd": round(sd, 4),
                    "ci95": round(ci, 4),
                    "min": round(min(bvals), 3) if bvals else 0.0,
                    "max": round(max(bvals), 3) if bvals else 0.0,
                    "count": k_cnt,
                    "eligible_n": n_elig,
                    "cp_ub95": round(exact_cp_ub95(k_cnt, n_elig), 5) if n_elig > 0 else 1.0,
                }
            else:
                mean, sd, ci = mean_ci95(vals)
                agg[k] = {"mean": round(mean, 3), "sd": round(sd, 3), "ci95": round(ci, 3), "min": round(min(vals), 3), "max": round(max(vals), 3)}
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
    print(f"[SAPEX-NG v4.1 {args.mode.upper()}] Launching {len(jobs)} ns-3.49 jobs across {args.workers} workers...", flush=True)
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
        "meta": {
            "mode": args.mode,
            "git_commit": git_head_commit(),
            "total_jobs": len(jobs),
            "completed": len(records),
            "errors": len(errors),
            "elapsed_s": round(time.time() - t0, 2),
        },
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
