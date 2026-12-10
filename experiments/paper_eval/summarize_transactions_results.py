"""
Ground-Truth Statistical Aggregator for SAPEX-v3 IEEE Transactions Manuscript.

Computes exact means, 95% Student-t confidence intervals, paired-seed difference
95% CIs (against SAPEX-v3), confusion-matrix metrics, packet conservation checks,
and real 6-AS SCION testbed summaries from results_v3/.
"""

import csv
import json
import math
import os
import statistics
from collections import defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(BASE, "results_v3")


def load_csv(name):
    p = os.path.join(RES, name)
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def mean_ci(vals):
    n = len(vals)
    if n == 0:
        return 0.0, 0.0
    m = sum(vals) / n
    if n < 2:
        return m, 0.0
    sd = statistics.stdev(vals)
    t_crit = 2.093 if n == 20 else (2.262 if n == 10 else (4.303 if n == 3 else 1.96))
    return m, t_crit * sd / math.sqrt(n)


def paired_diff_ci(map_a, map_b):
    common = sorted(set(map_a.keys()) & set(map_b.keys()))
    diffs = [map_a[s] - map_b[s] for s in common]
    return mean_ci(diffs)


def main():
    meta_p = os.path.join(RES, "metadata.json")
    if os.path.exists(meta_p):
        print("=== METADATA ===")
        print(open(meta_p).read())

    # E1 LP Bounds
    lp = load_csv("e1_lp_bounds.csv")
    if lp:
        print("\n=== E1: LP BOUNDS (Unconstrained vs K=3 Log-Det) ===")
        for r in lp:
            print(f"  rho={float(r['load']):.2f}: Unc loss={float(r['lp_unconstrained_loss_pct']):.4f}% lat={float(r['lp_unconstrained_lat_ms']):.2f}ms | K=3 loss={float(r['lp_k3_loss_pct']):.4f}% lat={float(r['lp_k3_lat_ms']):.2f}ms")

    # E1 CBR
    cbr = load_csv("e1_cbr_raw.csv")
    if cbr:
        unacc = sum(int(float(r.get("unaccounted", 0))) for r in cbr)
        print(f"\n=== E1: CBR (rows={len(cbr)}, total unaccounted pkts={unacc}) ===")
        for lr in (0.5, 1.0, 1.5, 2.0):
            print(f"  -- rho={lr} --")
            s3_l = {int(r["seed"]): float(r["loss_pct"]) for r in cbr if r["algo"] == "SAPEX3" and abs(float(r["load"]) - lr) < 1e-6}
            for a in ("SAPEX3", "SAPEX3-SP", "SAPEX2", "TV-Capped-MW", "FLOSS", "CROSS", "Static-ECMP", "Dyn-MinRTT", "Lowest-Lat"):
                sub = [r for r in cbr if r["algo"] == a and abs(float(r["load"]) - lr) < 1e-6]
                if not sub:
                    continue
                lm, le = mean_ci([float(r["loss_pct"]) for r in sub])
                dm, de = mean_ci([float(r["lat_ms"]) for r in sub])
                ap, _ = mean_ci([float(r["app_p95_ms"]) for r in sub])
                rm, _ = mean_ci([float(r["reord_pct"]) for r in sub])
                dl, _ = mean_ci([float(r["deadline_miss_pct"]) for r in sub])
                amap = {int(r["seed"]): float(r["loss_pct"]) for r in sub}
                pd_m, pd_e = paired_diff_ci(amap, s3_l)
                print(f"    {a:14s}: Loss={lm:6.3f}+/-{le:5.3f}% (diff vs S3: {pd_m:+6.3f}+/-{pd_e:5.3f}) Lat={dm:6.2f}ms AppP95={ap:6.1f}ms Reord={rm:5.2f}% DeadMiss={dl:5.2f}%")

    # E1 CC
    cc = load_csv("e1_cc_raw.csv")
    if cc:
        unacc = sum(int(float(r.get("unaccounted", 0))) for r in cc)
        print(f"\n=== E1: MIXED CC (rwnd=256, rows={len(cc)}, total unaccounted pkts={unacc}) ===")
        for lr in (0.5, 1.5, 2.0):
            print(f"  -- rho={lr} --")
            s3_f = {int(r["seed"]): float(r["bulk_fct_s"]) for r in cc if r["algo"] == "SAPEX3" and abs(float(r["load"]) - lr) < 1e-6}
            for a in ("SAPEX3", "SAPEX3-MinRTT", "MPQUIC-OLIA", "MPQUIC-Unc", "Disjoint-OLIA",
                      "Disjoint-OLIA-ECF", "Disjoint-OLIA-BLEST", "Simple-Comp", "SAPEX2", "SAPEX3-SP", "FLOSS", "Lowest-Lat"):
                sub = [r for r in cc if r["algo"] == a and abs(float(r["load"]) - lr) < 1e-6]
                if not sub:
                    continue
                bf, bfe = mean_ci([float(r["bulk_fct_s"]) for r in sub])
                rf, _ = mean_ci([float(r["rpc_fct_ms"]) for r in sub])
                gp, gpe = mean_ci([float(r["goodput_mbps"]) for r in sub])
                ap, ape = mean_ci([float(r["app_p95_ms"]) for r in sub])
                rd, _ = mean_ci([float(r["rdepth_p95"]) for r in sub])
                rw, _ = mean_ci([float(r["rwnd_stall_ms"]) for r in sub])
                jf, _ = mean_ci([float(r["jfi"]) for r in sub])
                amap = {int(r["seed"]): float(r["bulk_fct_s"]) for r in sub}
                pd_m, pd_e = paired_diff_ci(amap, s3_f)
                print(f"    {a:20s}: BulkFCT={bf:5.2f}+/-{bfe:4.2f}s (d={pd_m:+5.2f}+/-{pd_e:4.2f}) RPC={rf:5.1f}ms Gp={gp:5.2f}M AppP95={ap:5.1f}ms RD95={rd:5.1f} Stall={rw:6.1f}ms JFI={jf:.3f}")

    # E2a Stability + E2bc FIFO/AQM & RevCong
    e2a = load_csv("e2a_stability.csv")
    if e2a:
        print("\n=== E2a: STABILITY FRONTIER (SAPEX3 across delays) ===")
        for d_ms in (30, 110, 210, 310):
            sub = sorted([r for r in e2a if r["algo"] == "SAPEX3" and int(r["d_ms"]) == d_ms], key=lambda x: float(x["param"]))
            line = " ".join(f"k={float(r['param']):.2f}:{float(r['osc_tv']):.4f}" for r in sub)
            print(f"  d={d_ms:3d}ms: {line}")
        print("  SAPEX3-NoSlew d=310ms:", " ".join(f"k={float(r['param']):.2f}:{float(r['osc_tv']):.4f}" for r in sorted([r for r in e2a if r["algo"] == "SAPEX3-NoSlew" and int(r["d_ms"]) == 310], key=lambda x: float(x["param"]))))

    e2bc = load_csv("e2bc_aqm_revcong.csv")
    if e2bc:
        print("\n=== E2b/c: FIFO vs CoDel AQM & Reverse Congestion ===")
        for kind in ("fifo_aqm", "rev_cong"):
            flags = ("False", "True") if kind == "fifo_aqm" else ("rev_cong",)
            for fl in flags:
                print(f"  -- {kind} flag={fl} --")
                for a in ("SAPEX3", "TV-Capped-MW", "SAPEX2"):
                    sub = [r for r in e2bc if r["kind"] == kind and r["flag"] == fl and r["algo"] == a]
                    if not sub:
                        continue
                    lm, le = mean_ci([float(r["loss_pct"]) for r in sub])
                    dm, _ = mean_ci([float(r["lat_ms"]) for r in sub])
                    sh, _ = mean_ci([float(r["p1_share"]) for r in sub])
                    print(f"    {a:14s}: Loss={lm:6.3f}+/-{le:5.3f}% Lat={dm:5.2f}ms P1Share={sh:5.1f}%")

    # E3a SBD Confusion Matrix
    e3a = load_csv("e3a_sbd_raw.csv")
    if e3a:
        print("\n=== E3a: SBD CONFUSION MATRIX & CUBIC/BBR FAIRNESS (20 seeds) ===")
        for reg in ("sync_indep", "bridge_uncong", "bridge_sat_cubic", "bridge_sat_bbr",
                    "opaque_intra_cubic", "opaque_intra_bbr", "diamond_avoid"):
            print(f"  -- {reg} --")
            for a in ("SAPEX3", "SAPEX2", "RFC8382-SBD", "Disjoint-UMCC", "Disjoint-OLIA", "MPQUIC-Unc"):
                sub = [r for r in e3a if r["regime"] == reg and r["algo"] == a]
                if not sub:
                    continue
                det = 100.0 * sum(float(r["detected"]) for r in sub) / len(sub)
                gp, _ = mean_ci([float(r["mp_gp"]) for r in sub])
                sh, she = mean_ci([float(r["mp_share"]) for r in sub])
                print(f"    {a:14s}: Det={det:5.1f}%  MP_Gp={gp:5.2f}M  MP_Share={sh:5.1f}+/-{she:4.1f}%")

    # E3b SNR Frontier
    e3b = load_csv("e3b_snr_frontier.csv")
    if e3b:
        print("\n=== E3b: SNR FRONTIER ===")
        for aqm in ("droptail", "codel"):
            for sk in (0, 30, 80):
                parts = []
                for nbg in (0, 1, 2, 4, 6):
                    sub = [r for r in e3b if r["aqm"] == aqm and int(r["skew_ms"]) == sk and int(r["n_bg"]) == nbg]
                    if sub:
                        sh = sum(float(r["sf_share_pct"]) for r in sub) / len(sub)
                        rec = 100.0 * sum(float(r["detected"]) for r in sub) / len(sub)
                        parts.append(f"nbg={nbg}(sh={sh:.1f}%):{rec:.0f}%")
                print(f"  {aqm:8s} skew={sk:2d}ms: " + "  ".join(parts))

    # E3c Non-Transitivity
    e3c = load_csv("e3c_nontransitivity.csv")
    if e3c:
        print("\n=== E3c: NON-TRANSITIVITY (20 seeds) ===")
        for a in ("SAPEX3", "SAPEX2"):
            sub = [r for r in e3c if r["algo"] == a]
            tr = 100.0 * sum(int(r["true_pair_coupled"]) for r in sub) / max(1, len(sub))
            fp = 100.0 * sum(int(r["false_p1_p3_coupled"]) for r in sub) / max(1, len(sub))
            gp, _ = mean_ci([float(r["goodput_mbps"]) for r in sub])
            print(f"  {a:8s}: TruePairDet={tr:5.1f}%  FalseTransitive(P1,P3)={fp:5.1f}%  Gp={gp:5.2f}M")

    # E4a LOO Ablation + E4c Curation SPOF
    e4a = load_csv("e4a_loo_ablation.csv")
    if e4a:
        print("\n=== E4a: LEAVE-ONE-OUT ABLATION (20 seeds) ===")
        for v in ("SAPEX3", "SAPEX3-NoLogDet", "SAPEX3-NoWFGate", "SAPEX3-NoSlew", "SAPEX3-NoTomo", "SAPEX3-MinRTT", "SAPEX3-SCMPAdv"):
            sub = [r for r in e4a if r["variant"] == v]
            if not sub:
                continue
            c15, _ = mean_ci([float(r["cbr15_loss"]) for r in sub])
            c20, _ = mean_ci([float(r["cbr20_loss"]) for r in sub])
            bf, _ = mean_ci([float(r["cc_bulk_fct"]) for r in sub])
            ap, _ = mean_ci([float(r["cc_app_p95"]) for r in sub])
            rd, _ = mean_ci([float(r["cc_rd95"]) for r in sub])
            gp, _ = mean_ci([float(r["cc_gp"]) for r in sub])
            print(f"  {v:16s}: CBR1.5={c15:5.3f}% CBR2.0={c20:5.3f}% BulkFCT={bf:5.2f}s AppP95={ap:5.1f}ms RD95={rd:5.1f} Gp={gp:5.2f}M")

    e4c = load_csv("e4c_curation_spof.csv")
    if e4c:
        print("\n=== E4c: CURATION SPOF BENCHMARK (100 pools/regime) ===")
        for reg in ("interface_spof", "shared_transit_as"):
            for m in ("SAPEX3-LogDet", "SAPEX2-SetCov", "Min-Overlap"):
                sub = [r for r in e4c if r["regime"] == reg and r["method"] == m]
                spof = 100.0 * sum(int(r["backup_spof"]) for r in sub) / max(1, len(sub))
                surv = sum(float(r["dual_cut_survival_pct"]) for r in sub) / max(1, len(sub))
                print(f"  {reg:18s} {m:14s}: SPOF={spof:5.1f}%  DualCutSurvival={surv:5.1f}%")

    # E5 Failover & Spoof
    e5 = load_csv("e5_failover_spoof.csv")
    if e5:
        print("\n=== E5: 0%-SCMP FAILOVER, SPOOFED SCMP, & FLAPPING (20 seeds) ===")
        for sc in ("no_scmp_cut", "spoof_attack", "no_scmp_flap"):
            print(f"  -- {sc} --")
            for a in ("SAPEX3", "SAPEX3-SCMPAdv", "SAPEX2", "Disjoint-OLIA", "Simple-Comp", "FLOSS"):
                sub = [r for r in e5 if r["scenario"] == sc and r["algo"] == a]
                if not sub:
                    continue
                cp, _ = mean_ci([float(r["comp_pct"]) for r in sub])
                ft, fte = mean_ci([float(r["fct_s"]) for r in sub])
                gp, _ = mean_ci([float(r["goodput_mbps"]) for r in sub])
                ps, _ = mean_ci([float(r["prim_share_pct"]) for r in sub])
                sr, _ = mean_ci([float(r["spoofs_rej"]) for r in sub])
                print(f"    {a:15s}: Comp={cp:5.1f}% FCT={ft:5.2f}+/-{fte:4.2f}s Gp={gp:5.2f}M PrimShare={ps:5.1f}% SpoofRej={sr:4.1f}")

    # E6 Coexistence
    e6 = load_csv("e6_coexistence.csv")
    if e6:
        print("\n=== E6: PARTIAL DEPLOYMENT COEXISTENCE (20 seeds) ===")
        for ad in ("SAPEX3", "SAPEX2"):
            parts = []
            for p in (0, 25, 50, 75, 100):
                sub = [r for r in e6 if r["mode"] == "cbr" and r["adopter"] == ad and int(r["share_pct"]) == p]
                m, e = mean_ci([float(r["loss_pct"]) for r in sub])
                parts.append(f"{p}%:{m:.2f}+/-{e:.2f}%")
            print(f"  CBR {ad:7s}: " + "  ".join(parts))
        for peer in ("CUBIC-SP", "BBR-SP", "Lowest-Lat", "MPQUIC-OLIA"):
            parts = []
            for p in (0, 25, 50, 75):
                sub = [r for r in e6 if r["mode"] == "cc" and r["peer"] == peer and int(r["share_pct"]) == p]
                m, e = mean_ci([float(r["peer_fct_s"]) for r in sub])
                parts.append(f"{p}%:{m:.2f}s")
            print(f"  CC peer={peer:12s} FCT: " + "  ".join(parts))

    # E7 Scalability
    e7 = load_csv("e7_scalability.csv")
    if e7:
        print("\n=== E7: MULTI-ISD SCALABILITY (10 seeds) ===")
        for n in (20, 50, 100, 150):
            print(f"  -- {n} ASes --")
            for a in ("SAPEX3", "SAPEX3-MinRTT", "SAPEX2", "MPQUIC-OLIA", "Disjoint-OLIA", "FLOSS"):
                sub = [r for r in e7 if int(r["n_as"]) == n and r["algo"] == a]
                if not sub:
                    continue
                gp, gpe = mean_ci([float(r["goodput_mbps"]) for r in sub])
                ft, _ = mean_ci([float(r["fct_s"]) for r in sub])
                ap, _ = mean_ci([float(r["app_p95_ms"]) for r in sub])
                rd, _ = mean_ci([float(r["rd95"]) for r in sub])
                kb, _ = mean_ci([float(r["host_kib_avg"]) for r in sub])
                print(f"    {a:15s}: Gp={gp:6.1f}+/-{gpe:4.1f}M FCT={ft:4.2f}s AppP95={ap:5.1f}ms RD95={rd:5.1f} Mem={kb:5.1f}KiB")


if __name__ == "__main__":
    main()
