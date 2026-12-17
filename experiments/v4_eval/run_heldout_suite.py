#!/usr/bin/env python3
"""
SAPEX-NG v4.1 — Post-Freeze Strictly Unseen Held-Out, Multi-Flow Scale (M=1..100),
Simultaneous Combined-Impairment, Lifetime SBD FWER, and Publication T2-1..T2-10 Suite.

Enforces Hard Invariant #4:
  - Reads `heldout_seed` from `experiments/HELDOUT_MANIFEST.json`.
  - Refuses to execute unless `status == "CLEAN"`.
  - Computes 95% t-CIs and exact one-sided 95% Clopper-Pearson upper bounds on zero-event counts.
"""

import argparse
import concurrent.futures
import json
import math
import os
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
NS3_BIN = os.environ.get(
    "SAPEX_NS3_BIN",
    os.environ.get(
        "SAPEX_V4_BIN",
        os.path.join(REPO_ROOT, "ns3", "build", "scratch", "sapex_v4", "ns3.49-sapex_v4_shootout-optimized"),
    ),
)
NS3_LIB = os.environ.get(
    "SAPEX_NS3_LIB",
    os.path.join(REPO_ROOT, "ns3", "build", "lib"),
)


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
    # Exact two-sided Student-t_{0.975, df} critical values (df = n - 1), conservative Cornish-Fisher fallback for df > 30
    _t975 = {
        1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
        6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
        11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314,
        16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930, 20: 2.0860,
        21: 2.0796, 22: 2.0739, 23: 2.0687, 24: 2.0639, 25: 2.0595,
        26: 2.0555, 27: 2.0518, 28: 2.0484, 29: 2.0452, 30: 2.0423,
    }
    df = n - 1
    if df in _t975:
        t_crit = _t975[df]
    else:
        z = 1.959964
        t_crit = z + (z**3 + z) / (4.0 * df) + (5.0 * z**5 + 16.0 * z**3 + 3.0 * z) / (96.0 * df * df)
    return m, sd, t_crit * sd / math.sqrt(n)


def build_jobs(heldout_seed: int, parts: set[str]):
    jobs = []

    def add(scen, sub, algo, seeds, extra=None):
        extra = extra or {}
        for sd in seeds:
            jobs.append((scen, sub, algo, sd, dict(extra)))

    if "heldout" in parts:
        s20 = list(range(1, 21))
        for sub in ("unseen_rand_opaque", "unseen_rand_hetero_aqm"):
            for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "mp_balia", "mp_wvegas", "rfc8382_sbd", "oracle_sbd"):
                add("S-HELDOUT", sub, algo, s20, {"heldout_seed": heldout_seed})
        for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "rfc8382_sbd", "umcc_sbd"):
            add("S-HELDOUT", "unseen_rand_disjoint", algo, s20, {"heldout_seed": heldout_seed})
        for algo in ("sapex_v4", "dpp_v32", "greedy_disjoint", "random_probe", "oracle_path", "mp_bbrv3_uncoupled", "mpquic_olia"):
            add("S-HELDOUT", "unseen_rand_n500", algo, s20, {"heldout_seed": heldout_seed})
        for sub in ("unseen_rand_mobile_disjoint", "unseen_rand_mobile_dst_bn"):
            for algo in ("sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "rfc8382_sbd", "oracle_sbd"):
                add("S-HELDOUT", sub, algo, s20, {"heldout_seed": heldout_seed})
            add("S-HELDOUT", sub, "sapex_v4", s20, {"heldout_seed": heldout_seed, "ablate": "iface_aware"})

    if "scale" in parts:
        # Strictly non-overlapping held-out seeds (101..105 / 101..103; zero overlap with DEV seeds 1..5!)
        s5 = [101, 102, 103, 104, 105]
        s3 = [101, 102, 103]
        for sub in ("m1_cubic", "m6_cubic", "m10_cubic", "m6_bbr", "m10_bbr", "m10_mixed"):
            for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "mp_balia", "rfc8382_sbd", "oracle_sbd"):
                add("S-SCALE", sub, algo, s5)
        for sub in ("m50_cubic", "m100_cubic", "m50_mixed"):
            for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "oracle_sbd"):
                add("S-SCALE", sub, algo, s3)

    if "comb" in parts:
        # Strictly non-overlapping held-out seeds (101..110; zero overlap with DEV seeds 1..5!)
        s10 = list(range(101, 111))
        for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "leocc_sp"):
            add("S-COMB", "comb_wire_rev_leo", algo, s10)
        for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "rfc8382_sbd"):
            add("S-COMB", "comb_cubic_opaque_m10", algo, s10)
        for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "blest_only", "ecf_sched"):
            add("S-COMB", "comb_wire_cubic_wrx", algo, s10)
        for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia"):
            add("S-COMB", "comb_policer_cut_expiry", algo, s10)
        for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "prague_mp"):
            add("S-COMB", "comb_l4s_classic_bbr", algo, s10)

    if "sbdlife" in parts:
        # Strictly non-overlapping held-out seeds (101..130; zero overlap with DEV seeds 1..10!)
        s30 = list(range(101, 131))
        s20 = list(range(101, 121))
        s10 = list(range(101, 111))
        for sub in ("disjoint_300s", "disjoint_sync_burst_300s", "disjoint_sync_burst_300ep"):
            for algo in ("sapex_v4", "rfc8382_sbd", "umcc_sbd"):
                add("S-SBD-LIFE", sub, algo, s30)
        for algo in ("sapex_v4", "rfc8382_sbd", "umcc_sbd", "oracle_sbd"):
            add("S-SBD-LIFE", "shared_opaque_120s", algo, s20)
        add("S-SBD-LIFE", "healthy_overlap_opaque", "sapex_v4", s10)
        add("S-SBD-LIFE", "healthy_overlap_opaque", "sapex_v4", s10, {"ablate": "edge_exon"})
        add("S-SBD-LIFE", "healthy_overlap_opaque", "rfc8382_sbd", s10)

    if "t2" in parts:
        # Strictly non-overlapping held-out seeds (101..110; zero overlap with DEV seeds 1..10!)
        s10 = list(range(101, 111))
        s5 = [101, 102, 103, 104, 105]
        # T2-1: N=1
        for sub in ("clean", "wire1", "cbr55_cb"):
            for algo in ("sapex_v4", "sapex_v4_ext_olia", "bbrv3_sp", "sp_bbr", "sp_cubic"):
                add("T2-1", sub, algo, s10)
        # T2-2: CUBIC coexistence across all 10 subcases
        for sub in ("deep_fifo", "shallow_15p", "shallow_qbdp", "codel_ecn", "fq_codel", "pie_ecn", "l4s_codel", "src_as", "dst_as", "nc4"):
            for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "mp_balia", "mp_wvegas", "prague_mp", "oracle_sbd"):
                if algo == "prague_mp" and sub != "l4s_codel":
                    continue
                add("T2-2", sub, algo, s10)
        # T2-3: BBR/BBRv3/Mixed/Hetero-RTT
        for sub in ("vs_bbr_fifo", "vs_bbr_fqcodel", "vs_bbr_codel", "vs_bbr3_fifo", "mixed_cubic_bbr", "hetero_rtt", "multi12_cubic", "multi12_bbr"):
            for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "mp_balia", "oracle_sbd"):
                add("T2-3", sub, algo, s10)
        # T2-4: Wireless / LEO / Policer / WiFi 802.11ax
        for sub in ("iid_3pct", "ge_fading", "leo_handover", "tbf_policer", "cap_swing", "wifi_80211ax"):
            for algo in ("sapex_v4", "sapex_v4_ext_olia", "mp_bbrv3_uncoupled", "mpquic_olia", "mp_balia", "bbrv3_sp", "leocc_sp"):
                if algo == "leocc_sp" and sub not in ("leo_handover", "iid_3pct"):
                    continue
                add("T2-4", sub, algo, s10)
        for sub in ("wifi_5g_disjoint", "wifi_5g_dst_bn"):
            for algo in ("sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia", "rfc8382_sbd", "oracle_sbd"):
                add("T2-4", sub, algo, s10)
            add("T2-4", sub, "sapex_v4", s10, {"ablate": "iface_aware"})
        # T2-5: SBD TP & FP
        for sub in ("tp_src", "tp_transit", "tp_dst", "tp_asym_pre", "fp_i3a_sync", "fp_uncong_bridge"):
            for algo in ("sapex_v4", "rfc8382_sbd", "umcc_sbd", "oracle_sbd"):
                add("T2-5", sub, algo, s10)
        # T2-6: Path-count scaling N=3, 5, 500 + collapse
        for sub in ("n3", "n5", "n500_gem", "n500_collapse"):
            for algo in ("sapex_v4", "dpp_v32", "greedy_disjoint", "random_probe", "oracle_path", "mp_bbrv3_uncoupled", "mpquic_olia"):
                add("T2-6", sub, algo, s10)
        # T2-7: Traffic Classes C1-C5
        for sub in ("mixed_c1_c3_c4", "mixed_c1_c3_noc4", "c4_solo", "c2_vs_cubic", "c2_vs_bbr", "c5_feasible", "c5_cb55"):
            for algo in ("sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia"):
                add("T2-7", sub, algo, s5)
        # T2-8: Progressive Enhancement Tiers
        for tier, extra in (
            ("tier3_full", {"rx_ts": 1, "ecn": 1, "coop": 1}),
            ("tier2_no_ecn", {"rx_ts": 1, "ecn": 0, "coop": 1}),
            ("tier1_rtt_only", {"rx_ts": 0, "ecn": 0, "coop": 1}),
            ("tier0_noncoop", {"rx_ts": 0, "ecn": 0, "coop": 0}),
        ):
            add("T2-8", tier, "sapex_v4", s5, extra)
        # T2-9: Zero-Trust Failover & Spoofed SCMP
        for sub in ("single_cut", "double_cut", "path_expiry", "spoof_flood"):
            for algo in ("sapex_v4", "mp_bbrv3_uncoupled", "mpquic_olia"):
                add("T2-9", sub, algo, s10)
        # T2-10: Tight W_rx + Rate Scaling 5M..1G
        for sub in ("wrx_128_skew10", "wrx_256_skew10"):
            for algo in ("sapex_v4", "blest_only", "ecf_sched", "mp_bbrv3_uncoupled", "mpquic_olia", "bbrv3_sp"):
                add("T2-10", sub, algo, s10)
        for sub in ("rate_5m", "rate_50m", "rate_200m", "rate_1g", "rate_1g_wire1"):
            for algo in ("sapex_v4", "mp_bbrv3_uncoupled"):
                add("T2-10", sub, algo, s5)
        # T2-SNR: SBD SNR degradation curve (competing RTT ratio & background UDP fraction)
        for rr in (1.0, 2.0, 4.0, 8.0):
            for algo in ("sapex_v4", "rfc8382_sbd"):
                add("T2-SNR", "shared_tcp_rtt", algo, s5, {"snr_rtt_ratio": rr})
        for bg in (0.0, 0.25, 0.50, 0.70):
            for algo in ("sapex_v4", "rfc8382_sbd"):
                add("T2-SNR", "shared_bg_frac", algo, s5, {"snr_bg_frac": bg})

    return jobs


def run_job(job):
    scen, sub, algo, sd, extra = job
    cmd = [
        NS3_BIN,
        f"--scenario={scen}",
        f"--subcase={sub}",
        f"--algo={algo}",
        f"--seed={sd}",
    ]
    for k, v in sorted(extra.items()):
        cmd.append(f"--{k}={v}")
    env = os.environ.copy()
    if NS3_LIB:
        env["LD_LIBRARY_PATH"] = NS3_LIB + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=1800)
    except subprocess.TimeoutExpired:
        return {"error": "timeout after 1800s", "job": list(job)}
    if p.returncode != 0:
        return {"error": f"rc={p.returncode}: {p.stderr[-300:]}", "job": list(job)}
    for ln in reversed(p.stdout.strip().splitlines()):
        if ln.startswith("{"):
            rec = json.loads(ln)
            if extra:
                rec["extra"] = extra
            return rec
    return {"error": "no json line", "job": list(job)}


def summarize(records):
    groups = defaultdict(list)
    for r in records:
        if "error" in r:
            continue
        ex = r.get("extra") or {}
        ex_tag = ",".join(f"{k}={v}" for k, v in sorted(ex.items()) if k != "heldout_seed")
        key = f"{r['scenario']}|{r['subcase']}|{r['algo']}" + (f"|{ex_tag}" if ex_tag else "")
        groups[key].append(r["metrics"])

    summary = {}
    for key, mlist in sorted(groups.items()):
        keys = sorted({k for m in mlist for k in m.keys()})
        entry = {"n": len(mlist)}
        for mk in keys:
            vals = [m[mk] for m in mlist if mk in m]
            if mk in ("lifetime_fp", "false_pos", "sbd_confirmed", "sbd_active_confirmed", "sbd_passive_confirmed", "sbd_exonerated", "lifetime_tp"):
                # Hard Invariant #8: compute binary indicator rates, CIs & Clopper-Pearson bounds strictly over eligible opportunities!
                elig_list = [
                    mv for mv in mlist
                    if mk in mv
                    and (mv.get("sbd_eligible", 1.0) > 0.5)
                    and (mv.get("eligible_disjoint_opp", 1.0) > 0.5)
                    and not (mk in ("sbd_confirmed", "sbd_active_confirmed", "sbd_passive_confirmed", "lifetime_tp") and mv.get("is_fq_codel", 0.0) > 0.5)
                ]
                bin_vals = [1.0 if mv[mk] > 0.5 else 0.0 for mv in elig_list]
                raw_vals = [float(mv[mk]) for mv in elig_list]
                k_cnt = sum(1 for v in bin_vals if v > 0.5)
                n_elig = len(elig_list)
                m_e, sd_e, ci_e = mean_ci95(bin_vals)
                raw_mean = (sum(raw_vals) / n_elig) if n_elig > 0 else 0.0
                entry[mk] = {
                    "mean": round(m_e, 4),
                    "sd": round(sd_e, 4),
                    "ci95": round(ci_e, 4),
                    "eligible_rate": round(k_cnt / n_elig, 5) if n_elig > 0 else 0.0,
                    "raw_count_mean": round(raw_mean, 4),
                    "count": k_cnt,
                    "eligible_n": n_elig,
                    "cp_ub95": round(exact_cp_ub95(k_cnt, n_elig), 5) if n_elig > 0 else 1.0,
                }
                if mk in ("lifetime_fp", "false_pos") and n_elig > 0:
                    tot_ep = int(round(sum(float(mv.get("sbd_epochs", 0.0)) for mv in elig_list)))
                    tot_pe = int(round(sum(float(mv.get("sbd_passive_evals", 0.0)) for mv in elig_list)))
                    tot_fp_events = int(round(sum(raw_vals)))
                    entry[mk]["total_sbd_epochs"] = tot_ep
                    entry[mk]["total_passive_evals"] = tot_pe
                    if tot_ep > 0:
                        k_ep = min(tot_fp_events, tot_ep)
                        entry[mk]["per_epoch_fp_rate"] = round(k_ep / tot_ep, 6)
                        entry[mk]["per_epoch_cp_ub95"] = round(exact_cp_ub95(k_ep, tot_ep), 6)
            else:
                m, sd, ci = mean_ci95(vals)
                entry[mk] = {"mean": round(m, 4), "sd": round(sd, 4), "ci95": round(ci, 4)}
        summary[key] = entry
    return summary


def main():
    global NS3_BIN, NS3_LIB
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default="experiments/HELDOUT_MANIFEST.json")
    ap.add_argument("--parts", default="heldout,scale,comb,sbdlife,t2")
    ap.add_argument("--workers", type=int, default=128)
    ap.add_argument("--out", default="experiments/v4_eval/heldout_v4.json")
    ap.add_argument("--ns3-bin", default=NS3_BIN)
    ap.add_argument("--lib", default=NS3_LIB)
    args = ap.parse_args()
    NS3_BIN = args.ns3_bin
    NS3_LIB = args.lib

    mpath = Path(args.manifest)
    if not mpath.is_file():
        sys.stderr.write(f"ERROR: Manifest {mpath} not found. Freeze core before running held-out suite!\n")
        sys.exit(2)
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    if str(manifest.get("status", "")).upper() != "CLEAN":
        sys.stderr.write(f"ERROR: Manifest status is {manifest.get('status')} (must be CLEAN)!\n")
        sys.exit(2)
    heldout_seed = int(manifest["heldout_seed"])
    parts = {p.strip() for p in args.parts.split(",") if p.strip()}

    jobs = build_jobs(heldout_seed, parts)
    # Longest-Processing-Time-First dispatch so m100/m50/300s jobs start early with zero tail straggler drag!
    def _job_prio(j):
        scen, sub = j[0], j[1]
        if sub.startswith("m100_"):
            return 0
        if sub.startswith("m50_") or "300ep" in sub:
            return 1
        if "300s" in sub or sub == "rate_1g" or sub == "rate_1g_wire1":
            return 2
        if "120s" in sub or sub == "unseen_rand_n500" or sub == "n500_gem":
            return 3
        return 4
    jobs.sort(key=_job_prio)
    print(f"Loaded CLEAN manifest (git={manifest.get('git_commit', '')[:10]}, heldout_seed={heldout_seed}).")
    print(f"Dispatching {len(jobs)} ns-3.49 jobs across {args.workers} workers (parts={sorted(parts)})...")
    t0 = time.time()
    records = []
    errors = []
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for res in ex.map(run_job, jobs):
            done += 1
            if "error" in res:
                errors.append(res)
            else:
                records.append(res)
            if done % 250 == 0 or done == len(jobs):
                print(f"  Progress: {done}/{len(jobs)} ({len(errors)} errors, {time.time() - t0:.1f}s)")

    summary = summarize(records)
    payload = {
        "manifest_git_commit": manifest.get("git_commit"),
        "heldout_seed": heldout_seed,
        "parts": sorted(parts),
        "total_jobs": len(jobs),
        "completed": len(records),
        "errors": len(errors),
        "elapsed_s": round(time.time() - t0, 2),
        "summary": summary,
        "raw_errors": errors[:20],
        "records": records,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {args.out} ({len(records)}/{len(jobs)} ok, {len(errors)} errors in {time.time() - t0:.1f}s).")
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
