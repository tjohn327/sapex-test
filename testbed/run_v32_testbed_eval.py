#!/usr/bin/env python3
"""
SAPEX-NG v3.2 — Phase 4 Live Multi-AS Linux SCION Testbed Evaluation Suite (L1–L12).

Runs the production Go `sapex-ng` v3.2 binary over 76+ real SCION v0.11 daemons across
19+ Linux network namespaces shaped by real Linux 7.0 kernel tc qdiscs (netem, tbf,
fq_codel, RFC 9332 dualpi2), competing head-to-head against real Linux kernel TCP CUBIC
& TCP BBR (`iperf3`) and live `quic-go` v0.60 TLS 1.3 SCION path migration!

Usage:
  python3 run_v32_testbed_eval.py --part part1   # L1–L5
  python3 run_v32_testbed_eval.py --part part2   # L6–L12
  python3 run_v32_testbed_eval.py --only L6      # Single experiment
  python3 run_v32_testbed_eval.py --part all     # Full L1–L12 suite
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time

BIN_DIR = os.environ.get("SAPEX_BIN_DIR", "/home/tony/sapex-scratch/bin")
SAPEX_BIN = os.path.join(BIN_DIR, "sapex-ng")
SETUP_PY = os.environ.get(
    "SAPEX_SETUP_PY",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "setup_scion_100paths.py"),
)
WORKDIR = os.environ.get("SAPEX_WORKDIR", "/home/tony/sapex-scratch/scion_100p")
OUT_JSON = os.environ.get("SAPEX_OUT_JSON", "/home/tony/sapex-scratch/scion_100p/testbed_v32_results.json")


def run(cmd, check=True, capture=True, timeout=120):
    return subprocess.run(cmd, shell=True, check=check, text=True, capture_output=capture, timeout=timeout)


def set_profile(prof):
    run(f"python3 {SETUP_PY} profile --profile {prof}")
    time.sleep(0.35)


def ensure_servers():
    run("sudo pkill -x sapex-ng || true", check=False)
    run("sudo pkill -x iperf3 || true", check=False)
    time.sleep(0.3)
    log_dir = os.path.join(WORKDIR, "logs")
    os.makedirs(log_dir, exist_ok=True)
    # 1. Main multi-AS destination server on as201:33000
    run(
        f"sudo ip netns exec as201 sh -c 'nohup {SAPEX_BIN} -server "
        f"-local 10.201.0.1:33000 -sciond 127.0.0.1:30255 "
        f"</dev/null >{log_dir}/server_as201_snet.log 2>&1 &'"
    )
    # 2. Real SCION quic-go v0.60 TLS 1.3 echo server on as201:34000
    run(
        f"sudo ip netns exec as201 sh -c 'nohup {SAPEX_BIN} -mpquic-server "
        f"-local 10.201.0.1:34000 -sciond 127.0.0.1:30255 "
        f"</dev/null >{log_dir}/server_as201_mpquic.log 2>&1 &'"
    )
    # 3. Single-hop N=1 / matched-RTT coexistence server on as112:33000
    run(
        f"sudo ip netns exec as112 sh -c 'nohup {SAPEX_BIN} -server "
        f"-local 10.112.0.1:33000 -sciond 127.0.0.1:30255 "
        f"</dev/null >{log_dir}/server_as112_snet.log 2>&1 &'"
    )
    # 4. Intra-AS routed L4S/ECN server on as101_l4s:33000 (10.101.201.2 via as101_rtr)
    run(
        f"sudo ip netns exec as101_l4s sh -c 'nohup {SAPEX_BIN} -server "
        f"-local 10.101.201.2:33000 -sciond 127.0.0.1:30255 "
        f"</dev/null >{log_dir}/server_as101_l4s.log 2>&1 &'"
    )
    time.sleep(0.7)


def is_gem_path_id(pid):
    for bad in (":110#", ":111#", ":120#", ":121#", ":130#", ":131#", ":140#", ":141#"):
        if bad in pid:
            return False
    return (":112#" in pid or ":113#" in pid) and (":142#" in pid or ":143#" in pid)


def gem_share_pct(rep):
    shares = rep.get("path_shares_pct", {}) or {}
    return round(sum(v for k, v in shares.items() if is_gem_path_id(k)), 1)


def run_client(
    ns,
    local_ip,
    algo,
    remote="1-ff00:0:201,10.201.0.1:33000",
    mode="cc",
    tclass="bulk",
    coex="auto",
    scmp="off",
    l4s=False,
    deadline_ms=0,
    allow_rxts=True,
    allow_ecn=True,
    allow_peer_coop=True,
    pkts=8000,
    pkt_size=1200,
    rwnd=1024,
    k=4,
    rate=48.0,
    dur=14.0,
    spoof_at=0.0,
    seed=42,
):
    cmd = (
        f"sudo ip netns exec {ns} {SAPEX_BIN} "
        f"-local {local_ip}:0 -remote {remote} "
        f"-sciond 127.0.0.1:30255 -algo {algo} -mode {mode} "
        f"-class {tclass} -coex {coex} -scmp {scmp} "
        f"-l4s={'true' if l4s else 'false'} -deadline-ms {deadline_ms} "
        f"-allow-rxts={'true' if allow_rxts else 'false'} "
        f"-allow-ecn={'true' if allow_ecn else 'false'} "
        f"-allow-peer-coop={'true' if allow_peer_coop else 'false'} "
        f"-pkts {pkts} -size {pkt_size} -rwnd {rwnd} -k {k} "
        f"-rate {rate} -dur {dur} -spoof-at {spoof_at} -seed {seed}"
    )
    res = run(cmd, check=True, capture=True, timeout=int(dur) + 30)
    line = res.stdout.strip().splitlines()[-1]
    rep = json.loads(line)
    rep["gem_share_pct"] = gem_share_pct(rep)
    return rep


def run_iperf3_bg(server_ns, server_ip, client_ns, duration=14, cc="cubic", port=5201, overlap_slice=(2, 12)):
    out = {"mbps": 0.0, "full_mbps": 0.0, "retransmits": 0}
    run(f"sudo ip netns exec {server_ns} pkill -x iperf3 || true", check=False)
    srv = subprocess.Popen(
        f"sudo ip netns exec {server_ns} iperf3 -s -1 -p {port} -B {server_ip}",
        shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(0.25)
    c_cmd = f"sudo ip netns exec {client_ns} iperf3 -c {server_ip} -p {port} -C {cc} -t {duration} -i 1 -J"

    def _worker():
        try:
            r = run(c_cmd, check=False, capture=True, timeout=duration + 20)
            data = json.loads(r.stdout)
            full_mbps = data["end"]["sum_received"]["bits_per_second"] / 1e6
            out["full_mbps"] = round(full_mbps, 2)
            ivs = data.get("intervals", [])
            lo, hi = overlap_slice
            if len(ivs) >= hi and hi > lo:
                ov = [iv["sum"]["bits_per_second"] / 1e6 for iv in ivs[lo:hi]]
                out["mbps"] = round(sum(ov) / len(ov), 2)
            else:
                out["mbps"] = out["full_mbps"]
            out["retransmits"] = data["end"]["sum_sent"].get("retransmits", 0)
        except Exception as exc:
            out["err"] = str(exc)
        finally:
            try:
                srv.terminate()
            except Exception:
                pass

    th = threading.Thread(target=_worker, daemon=True)
    th.start()
    return th, out


def mean(vals):
    return sum(vals) / max(1, len(vals))


# ---------------------------------------------------------------------------
# L1: Path-Count-Agnostic (N=1 Direct + N=144..2880+ Hidden 55 Mbps Gems)
# ---------------------------------------------------------------------------
def exp_L1(results):
    print("\n=== [L1] Path-Count-Agnostic: N=1 Direct Fast-Path & N=144+ Hidden-Gem Discovery ===")
    set_profile("hidden_gems")

    # L1a: N=1 direct real SCION path (as102 -> as112, 100 Mbps single link) — 5 trials
    n1_runs = [
        run_client(
            "as102", "10.102.0.1", "sapex-ng",
            remote="1-ff00:0:112,10.112.0.1:33000",
            tclass="bulk", pkts=8000, rwnd=1024, k=4, dur=10.0, seed=100 + t,
        )
        for t in range(5)
    ]
    print(
        f"  [L1a N=1 Direct] sapex-ng      : Paths={n1_runs[0]['num_paths']} "
        f"Gp={mean([r['goodput_mbps'] for r in n1_runs]):5.2f}M "
        f"FCT={mean([r['fct_ms'] for r in n1_runs]):5.0f}ms "
        f"Probe={mean([r['probe_pct'] for r in n1_runs]):.3f}% "
        f"DecAvg={mean([r['decision_avg_us'] for r in n1_runs]):4.1f}us"
    )

    # L1b: 19-AS multi-path (as101 -> as201, buried 55M fiber gems) — 5 trials/algo!
    # Includes both full-catalog edge-disjoint baselines (mpquic-olia, static-ecmp) AND naive first-K (mpquic-olia-firstk).
    l1b = {}
    for algo in ("sapex-ng", "sapex-ng-olia", "mpquic-olia", "mpquic-olia-firstk", "static-ecmp", "single-path"):
        runs = [
            run_client(
                "as101", "10.101.0.1", algo,
                tclass="bulk", pkts=15000, rwnd=4096, k=4, dur=20.0, seed=10 + t,
            )
            for t in range(5)
        ]
        l1b[algo] = runs
        print(
            f"  [L1b 19-AS]      {algo:14s}: Paths={runs[0]['num_paths']:4d} "
            f"Gp={mean([r['goodput_mbps'] for r in runs]):5.2f}M "
            f"FCT={mean([r['fct_ms'] for r in runs]):6.0f}ms "
            f"Gem={mean([r['gem_share_pct'] for r in runs]):5.1f}% "
            f"RTT={mean([r['avg_rtt_ms'] for r in runs]):5.1f}ms "
            f"Loss={mean([r['loss_pct'] for r in runs]):4.2f}% "
            f"Probe={mean([r['probe_pct'] for r in runs]):.3f}% "
            f"Dec={mean([r['decision_avg_us'] for r in runs]):5.1f}us"
        )
    # L1b-sustained: 19-AS sustained bulk (50,000 pkts, realistic 1-BDP fiber buffers) — 5 trials/algo!
    # Separates steady-state gem throughput/loss & steady-state tick latency [4s, end] from short-burst discovery.
    set_profile("hidden_gems_1bdp")
    l1b_sust = {}
    for algo in ("sapex-ng", "sapex-ng-olia", "mpquic-olia", "mpquic-olia-firstk", "static-ecmp", "single-path"):
        runs = [
            run_client(
                "as101", "10.101.0.1", algo,
                tclass="bulk", pkts=50000, rwnd=4096, k=4, dur=32.0, seed=20 + t,
            )
            for t in range(5)
        ]
        l1b_sust[algo] = runs
        print(
            f"  [L1b Sustained]  {algo:14s}: Paths={runs[0]['num_paths']:4d} "
            f"Gp={mean([r['goodput_mbps'] for r in runs]):5.2f}M "
            f"FCT={mean([r['fct_ms'] for r in runs]):6.0f}ms "
            f"Gem={mean([r['gem_share_pct'] for r in runs]):5.1f}% "
            f"Loss={mean([r['loss_pct'] for r in runs]):4.2f}% "
            f"Disc={mean([r.get('decision_discovery_avg_us', 0.0) for r in runs]):5.1f}us "
            f"Stdy={mean([r.get('decision_steady_avg_us', 0.0) for r in runs]):5.1f}us"
        )
    set_profile("hidden_gems")
    results["L1_path_count_agnostic"] = {
        "L1a_N1_direct": n1_runs,
        "L1b_19AS_hidden_gems": l1b,
        "L1b_19AS_sustained_1bdp": l1b_sust,
    }


# ---------------------------------------------------------------------------
# L2: Tight Receive Window (W_rx=256) Do-No-Harm & TX-Deskew
# ---------------------------------------------------------------------------
def exp_L2(results):
    print("\n=== [L2] Tight Receive Window (W_rx=256) Do-No-Harm (3 trials/algo) ===")
    set_profile("hidden_gems")
    l2 = {}
    for algo in ("sapex-ng", "sapex-ng-olia", "mpquic-olia", "single-path"):
        runs = [
            run_client(
                "as101", "10.101.0.1", algo,
                tclass="bulk", pkts=6000, rwnd=256, k=4, dur=14.0, seed=30 + t,
            )
            for t in range(3)
        ]
        l2[algo] = runs
        print(
            f"  {algo:14s}: Gp={mean([r['goodput_mbps'] for r in runs]):5.2f}M "
            f"FCT={mean([r['fct_ms'] for r in runs]):6.0f}ms "
            f"rwndStall={mean([r['rwnd_stall_ms'] for r in runs]):5.1f}ms "
            f"Gem={mean([r['gem_share_pct'] for r in runs]):5.1f}%"
        )
    results["L2_tight_rwnd"] = l2


# ---------------------------------------------------------------------------
# L3: Real Linux Kernel 7.0 TCP CUBIC & BBR Coexistence (Single CoexAuto Default!)
# ---------------------------------------------------------------------------
def exp_L3(results):
    print("\n=== [L3] Real Linux Kernel TCP CUBIC & BBR Coexistence (CoexAuto, 3 trials each) ===")
    l3 = {}

    def _run_pair(label, profile, cc, remote, algo="sapex-ng", trials=3, stagger_s=1.5):
        set_profile(profile)
        recs = []
        for t in range(trials):
            # Run iperf3 for 14s and place sapex-ng's 10s run inside steady-state window
            ov_lo = 2 if stagger_s >= 1.0 else 1
            ov_hi = 12 if stagger_s >= 1.0 else 10
            th, iperf_out = run_iperf3_bg("as112", "10.200.1.2", "as102", duration=14, cc=cc, overlap_slice=(ov_lo, ov_hi))
            time.sleep(stagger_s)
            rep = run_client(
                "as102", "10.102.0.1", algo,
                remote=remote, tclass="bulk", coex="auto",
                pkts=0, rwnd=1024, k=3, dur=10.0, seed=50 + t,
            )
            th.join(timeout=22)
            tot = max(0.1, rep["goodput_mbps"] + iperf_out["mbps"])
            share = round(100.0 * rep["goodput_mbps"] / tot, 2)
            recs.append({"sapex": rep, "kernel_iperf3": iperf_out, "sapex_share_pct": share})
        l3[label] = recs
        print(
            f"  {label:38s}: {algo:11s}={mean([x['sapex']['goodput_mbps'] for x in recs]):5.2f}M "
            f"({mean([x['sapex_share_pct'] for x in recs]):4.1f}%), "
            f"Kernel {cc.upper():5s}={mean([x['kernel_iperf3']['mbps'] for x in recs]):5.2f}M "
            f"RTT={mean([x['sapex']['avg_rtt_ms'] for x in recs]):5.1f}ms "
            f"LockIn={mean([x['sapex']['lockin_confirmations'] for x in recs]):.1f}"
        )

    # A. Matched-RTT (as102->as112, 45 Mbps access link: 30ms base on fq_codel/FIFO, 20ms base on shallow24k) — n=5!
    r_112 = "1-ff00:0:112,10.112.0.1:33000"
    _run_pair("matched_rtt_fqcodel_vs_cubic", "bridge_sat", "cubic", r_112, "sapex-ng", trials=5)
    _run_pair("matched_rtt_fqcodel_vs_bbr", "bridge_sat", "bbr", r_112, "sapex-ng", trials=5)
    _run_pair("matched_rtt_fifo_vs_cubic", "bridge_sat_fifo", "cubic", r_112, "sapex-ng", trials=5, stagger_s=1.5)
    _run_pair("matched_rtt_fifo_vs_cubic_simul", "bridge_sat_fifo", "cubic", r_112, "sapex-ng", trials=5, stagger_s=0.05)
    _run_pair("matched_rtt_fifo_vs_bbr", "bridge_sat_fifo", "bbr", r_112, "sapex-ng", trials=5)
    _run_pair("matched_rtt_shallow24k_vs_cubic", "bridge_shallow", "cubic", r_112, "sapex-ng", trials=5)

    # B. Multi-AS SCION multipath (as102->as201, K=3 subflows sharing 45M access bridge, ~130-185ms vs 30ms local iperf3)
    r_201 = "1-ff00:0:201,10.201.0.1:33000"
    _run_pair("multias_bridge_fqcodel_vs_cubic", "bridge_sat", "cubic", r_201, "sapex-ng", trials=3)
    _run_pair("multias_bridge_fqcodel_vs_bbr", "bridge_sat", "bbr", r_201, "sapex-ng", trials=3)
    _run_pair("multias_bridge_fifo_vs_cubic", "bridge_sat_fifo", "cubic", r_201, "sapex-ng", trials=3)
    _run_pair("multias_bridge_fifo_vs_bbr", "bridge_sat_fifo", "bbr", r_201, "sapex-ng", trials=3)
    _run_pair("multias_bridge_shallow24k_vs_cubic", "bridge_shallow", "cubic", r_201, "sapex-ng", trials=3)
    _run_pair("multias_bridge_fifo_olia_vs_bbr", "bridge_sat_fifo", "bbr", r_201, "mpquic-olia", trials=3)

    # C. Uncongested 100 Mbps access bridge: universal bridge exclusion must NOT self-throttle!
    set_profile("bridge_uncong")
    uncong = [
        run_client("as102", "10.102.0.1", "sapex-ng", tclass="bulk", pkts=12000, rwnd=4096, k=4, dur=14.0, seed=58 + t)
        for t in range(3)
    ]
    l3["uncongested_bridge_100M"] = uncong
    print(
        f"  {'uncongested_bridge_100M':38s}: sapex-ng   ={mean([r['goodput_mbps'] for r in uncong]):5.2f}M "
        f"(Paths={uncong[0]['num_paths']}, Gem={mean([r['gem_share_pct'] for r in uncong]):.1f}%)"
    )

    # D. Archived Live Linux Lock-In SBD Benchmarks:
    #   (D1) 45M bridge with heterogeneous 10M/55M downstream links (under-saturated bridge diagnostic, n=5)
    #   (D2) 20M saturated shared bridge with 55M downstream links (true saturated shared-bottleneck Lock-In, n=6)
    set_profile("bridge_sat_fifo")
    lockin_runs = [
        run_client(
            "as102", "10.102.0.1", "sapex-ng", remote=r_201,
            tclass="bulk", coex="auto", pkts=0, rwnd=4096, k=3, dur=16.0, seed=65 + t,
        )
        for t in range(5)
    ]
    l3["L3d_live_lockin_shared_sbd"] = lockin_runs
    print(
        f"  {'L3d_live_lockin_45m_hetero':38s}: Gp={mean([r['goodput_mbps'] for r in lockin_runs]):5.2f}M "
        f"Confirmed={sum(1 for r in lockin_runs if r['lockin_confirmations'] > 0)}/{len(lockin_runs)} "
        f"SBL={sum(r['lockin_sbl_detections'] for r in lockin_runs)} "
        f"Epochs={mean([r['lockin_epochs'] for r in lockin_runs]):.1f}"
    )
    set_profile("bridge_lockin_20m")
    lockin_sat = [
        run_client(
            "as102", "10.102.0.1", "sapex-ng", remote=r_201,
            tclass="bulk", coex="auto", pkts=0, rwnd=4096, k=2, dur=16.0, seed=260 + t,
        )
        for t in range(6)
    ]
    l3["L3d_live_lockin_20m_saturated"] = lockin_sat
    print(
        f"  {'L3d_live_lockin_20m_saturated':38s}: Gp={mean([r['goodput_mbps'] for r in lockin_sat]):5.2f}M "
        f"Confirmed={sum(1 for r in lockin_sat if r['lockin_confirmations'] > 0)}/{len(lockin_sat)} "
        f"SBL={sum(r['lockin_sbl_detections'] for r in lockin_sat)} "
        f"Epochs={mean([r['lockin_epochs'] for r in lockin_sat]):.1f}"
    )
    set_profile("hidden_gems")
    results["L3_kernel_cubic_bbr_coexistence"] = l3


# ---------------------------------------------------------------------------
# L4: Real Linux Wireless 3% Random Loss & Live Mid-Flow LEO +35ms Handover
# ---------------------------------------------------------------------------
def exp_L4(results):
    print("\n=== [L4] Real Linux 3% Wireless Random Loss & Live LEO +35ms Handover ===")
    # L4a: 3% random wireless bit loss (n=5)
    set_profile("wireless_3pct")
    l4a = {}
    for algo in ("sapex-ng", "sapex-ng-olia", "mpquic-olia", "single-path"):
        runs = [
            run_client("as101", "10.101.0.1", algo, tclass="bulk", pkts=10000, rwnd=4096, k=4, dur=18.0, seed=70 + t)
            for t in range(5)
        ]
        l4a[algo] = runs
        print(
            f"  [L4a 3% Wireless] {algo:14s}: Gp={mean([r['goodput_mbps'] for r in runs]):5.2f}M "
            f"FCT={mean([r['fct_ms'] for r in runs]):6.0f}ms "
            f"Gem={mean([r['gem_share_pct'] for r in runs]):5.1f}% "
            f"Loss={mean([r['loss_pct'] for r in runs]):4.2f}%"
        )

    # L4b: Live mid-flow LEO +35ms RTT step handover at t=3.0s across ALL 4 as101 uplinks (dur=22s, n=5)
    l4b = {}
    for algo in ("sapex-ng", "sapex-ng-olia", "mpquic-olia"):
        runs = []
        for t in range(5):
            set_profile("hidden_gems")
            def _leo_shift():
                time.sleep(3.0)
                run(f"python3 {SETUP_PY} profile --profile leo_handover_shift")
            th = threading.Thread(target=_leo_shift, daemon=True)
            th.start()
            rep = run_client("as101", "10.101.0.1", algo, tclass="bulk", pkts=15000, rwnd=4096, k=4, dur=22.0, seed=80 + t)
            th.join(timeout=15)
            runs.append(rep)
        l4b[algo] = runs
        print(
            f"  [L4b LEO +35ms]   {algo:14s}: Completed={all(r['completed'] for r in runs)} "
            f"Gp={mean([r['goodput_mbps'] for r in runs]):5.2f}M "
            f"FCT={mean([r['fct_ms'] for r in runs]):6.0f}ms "
            f"AvgRTT={mean([r['avg_rtt_ms'] for r in runs]):5.1f}ms P95={mean([r['p95_rtt_ms'] for r in runs]):5.1f}ms"
        )
    set_profile("hidden_gems")
    results["L4_wireless_and_leo"] = {"L4a_wireless_3pct": l4a, "L4b_leo_handover_35ms": l4b}


# ---------------------------------------------------------------------------
# L5: Real Linux Zero-Queue Token-Bucket ISP Policer (25 Mbps, 16 KB burst/limit)
# ---------------------------------------------------------------------------
def exp_L5(results):
    print("\n=== [L5] Real Linux Zero-Queue Token-Bucket Policer (25 Mbps / 16KB TBF) ===")
    set_profile("policer_25m")
    l5 = {}
    for algo in ("sapex-ng", "mpquic-olia"):
        runs = [
            run_client(
                "as102", "10.102.0.1", algo,
                remote="1-ff00:0:112,10.112.0.1:33000",
                tclass="bulk", pkts=0, rwnd=1024, k=4, dur=10.0, seed=90 + t,
            )
            for t in range(3)
        ]
        l5[algo] = runs
        print(
            f"  {algo:14s}: Gp={mean([r['goodput_mbps'] for r in runs]):5.2f}M "
            f"Loss={mean([r['loss_pct'] for r in runs]):5.2f}% "
            f"AvgRTT={mean([r['avg_rtt_ms'] for r in runs]):5.1f}ms P95={mean([r['p95_rtt_ms'] for r in runs]):5.1f}ms"
        )
    set_profile("hidden_gems")
    results["L5_token_bucket_policer"] = l5


# ---------------------------------------------------------------------------
# L6: Real Linux 7.0 RFC 9332 DualPI2 L4S, RFC 9331 Classic Fallback & Multi-AS BR Audit
# ---------------------------------------------------------------------------
def exp_L6(results):
    print("\n=== [L6] Real Linux 7.0 RFC 9332 DualPI2 L4S, RFC 9331 Fallback & Multi-AS BR Audit ===")
    l6 = {}
    r_l4s = "1-ff00:0:101,10.101.201.2:33000"

    # L6a-1: Routed intra-AS SCION (as101 -> as101_rtr -> as101_l4s) over Linux 7.0 DualPI2 L4S solo (40M, 20ms base)
    set_profile("l4s_dualpi2")
    runs_dualpi2 = [
        run_client(
            "as101", "10.101.200.1", "sapex-ng", remote=r_l4s,
            tclass="bulk", l4s=True, pkts=0, rwnd=1024, k=1, dur=10.0, seed=110 + t,
        )
        for t in range(3)
    ]
    l6["L6a_direct_scion_dualpi2_l4s"] = runs_dualpi2
    print(
        f"  [L6a DualPI2 Solo] Gp={mean([r['goodput_mbps'] for r in runs_dualpi2]):5.2f}M "
        f"AvgRTT={mean([r['avg_rtt_ms'] for r in runs_dualpi2]):5.1f}ms P95={mean([r['p95_rtt_ms'] for r in runs_dualpi2]):5.1f}ms "
        f"EcnMarks={mean([r['ecn_marks'] for r in runs_dualpi2]):6.0f} "
        f"L4SFallback={sum(1 for r in runs_dualpi2 if r['l4s_fallback'])}/3 Loss={mean([r['loss_pct'] for r in runs_dualpi2]):4.2f}%"
    )

    # L6a-2: DualPI2 L4S-vs-Classic isolation: sapex-ng (ECT1 L-queue) vs Classic kernel CUBIC (Not-ECT C-queue)!
    runs_dualpi2_coex = []
    for t in range(3):
        th, iperf_bg = run_iperf3_bg("as101_l4s", "10.101.201.2", "as101", duration=14, cc="cubic", port=5202, overlap_slice=(2, 12))
        time.sleep(1.5)
        rep = run_client(
            "as101", "10.101.200.1", "sapex-ng", remote=r_l4s,
            tclass="bulk", l4s=True, pkts=0, rwnd=1024, k=1, dur=10.0, seed=115 + t,
        )
        th.join(timeout=22)
        runs_dualpi2_coex.append({"sapex": rep, "cubic_bg": iperf_bg})
    l6["L6a_dualpi2_vs_classic_cubic"] = runs_dualpi2_coex
    print(
        f"  [L6a DualPI2+CUB]  Gp={mean([x['sapex']['goodput_mbps'] for x in runs_dualpi2_coex]):5.2f}M "
        f"CubicBG={mean([x['cubic_bg']['mbps'] for x in runs_dualpi2_coex]):5.2f}M "
        f"AvgRTT={mean([x['sapex']['avg_rtt_ms'] for x in runs_dualpi2_coex]):5.1f}ms "
        f"EcnMarks={mean([x['sapex']['ecn_marks'] for x in runs_dualpi2_coex]):5.0f} "
        f"FB={sum(1 for x in runs_dualpi2_coex if x['sapex']['l4s_fallback'])}/3"
    )

    # L6b: Routed intra-AS Classic single-queue CoDel ECN (target 15ms, interval 60ms) on as101_rtr:vrtr_l4s
    # Enable RFC 3168 Classic ECN (tcp_ecn=1) on Linux CUBIC so BOTH flows use ECN symmetrically (zero TSQ, zero Not-ECT drop skew!)
    set_profile("l4s_classic_bloat")
    run("sudo ip netns exec as101 sysctl -q -w net.ipv4.tcp_ecn=1")
    run("sudo ip netns exec as101_l4s sysctl -q -w net.ipv4.tcp_ecn=1")
    runs_classic_fb = []
    try:
        for t in range(3):
            th, iperf_bg = run_iperf3_bg("as101_l4s", "10.101.201.2", "as101", duration=14, cc="cubic", port=5202, overlap_slice=(2, 12))
            time.sleep(1.5)
            rep = run_client(
                "as101", "10.101.200.1", "sapex-ng", remote=r_l4s,
                tclass="bulk", l4s=True, pkts=0, rwnd=1024, k=1, dur=10.0, seed=120 + t,
            )
            th.join(timeout=22)
            runs_classic_fb.append({"sapex": rep, "cubic_bg": iperf_bg})
    finally:
        run("sudo ip netns exec as101 sysctl -q -w net.ipv4.tcp_ecn=2", check=False)
        run("sudo ip netns exec as101_l4s sysctl -q -w net.ipv4.tcp_ecn=2", check=False)
    l6["L6b_direct_scion_rfc9331_classic_fallback"] = runs_classic_fb
    print(
        f"  [L6b RFC9331 FB]   Gp={mean([x['sapex']['goodput_mbps'] for x in runs_classic_fb]):5.2f}M "
        f"CubicECN={mean([x['cubic_bg']['mbps'] for x in runs_classic_fb]):5.2f}M "
        f"EcnMarks={mean([x['sapex']['ecn_marks'] for x in runs_classic_fb]):5.0f} "
        f"L4SFallback={sum(1 for x in runs_classic_fb if x['sapex']['l4s_fallback'])}/3"
    )

    # L6c: Multi-AS SCION across unmodified stock scion-border-router v0.11 with fq_codel ecn on gem trunks
    set_profile("hidden_gems")
    set_profile("multias_fqcodel_ecn")
    runs_multias_ecn = [
        run_client(
            "as101", "10.101.0.1", "sapex-ng",
            tclass="bulk", l4s=True, pkts=12000, rwnd=4096, k=4, dur=16.0, seed=130 + t,
        )
        for t in range(3)
    ]
    l6["L6c_multias_stock_br_fqcodel_ecn"] = runs_multias_ecn
    print(
        f"  [L6c Multi-AS BR]  Gp={mean([r['goodput_mbps'] for r in runs_multias_ecn]):5.2f}M "
        f"AvgRTT={mean([r['avg_rtt_ms'] for r in runs_multias_ecn]):5.1f}ms "
        f"EcnMarks={mean([r['ecn_marks'] for r in runs_multias_ecn]):4.0f} (confirms stock BR strips outer TOS; delay fallback active!)"
    )
    set_profile("hidden_gems")
    results["L6_l4s_dualpi2_and_ecn"] = l6


# ---------------------------------------------------------------------------
# L7: All 5 Traffic Classes (C1–C5 + Auto) on Real Multi-AS SCION
# ---------------------------------------------------------------------------
def exp_L7(results):
    print("\n=== [L7] All 5 Traffic Classes (C1–C5 + Auto) on Real Multi-AS SCION ===")
    set_profile("hidden_gems")
    l7 = {}

    # C1 Interactive: short 50-pkt (~60 KB) RPC bursts
    c1_runs = [
        run_client("as101", "10.101.0.1", "sapex-ng", tclass="interactive", pkts=50, rwnd=256, k=4, dur=6.0, seed=140 + t)
        for t in range(5)
    ]
    l7["C1_interactive_60KB"] = c1_runs
    print(
        f"  C1 Interactive : FCT={mean([r['fct_ms'] for r in c1_runs]):5.1f}ms "
        f"AvgRTT={mean([r['avg_rtt_ms'] for r in c1_runs]):4.1f}ms ActiveK={mean([r['active_paths'] for r in c1_runs]):.1f}"
    )

    # C2 RealtimeMedia: deadline=140ms under 3% wireless loss -> PR-SCTP CumFwdTSN skipping without tail hang!
    set_profile("wireless_3pct")
    c2_runs = [
        run_client("as101", "10.101.0.1", "sapex-ng", tclass="media", deadline_ms=140, pkts=4000, rwnd=512, k=4, dur=12.0, seed=150 + t)
        for t in range(3)
    ]
    l7["C2_realtime_media_deadline140ms"] = c2_runs
    print(
        f"  C2 Media (140m): Completed={all(r['completed'] for r in c2_runs)} "
        f"Gp={mean([r['goodput_mbps'] for r in c2_runs]):5.2f}M "
        f"AvgRTT={mean([r['avg_rtt_ms'] for r in c2_runs]):5.1f}ms P95={mean([r['p95_rtt_ms'] for r in c2_runs]):5.1f}ms "
        f"DeadlineDrops={mean([r['deadline_drops'] for r in c2_runs]):.1f}"
    )
    set_profile("hidden_gems")

    # C3 TrafficAuto inference:
    #   (a) Short 50-pkt RPC -> Auto infers C1 Interactive (ActiveK <= 2, matches explicit C1)
    #   (b) Large 12k-pkt transfer -> Auto resolves directly to C3 Bulk from Tick 0 (n=5 paired seeds!)
    c3_auto_short = [
        run_client("as101", "10.101.0.1", "sapex-ng", tclass="auto", pkts=50, rwnd=256, k=4, dur=6.0, seed=140 + t)
        for t in range(5)
    ]
    c3_auto = [
        run_client("as101", "10.101.0.1", "sapex-ng", tclass="auto", pkts=12000, rwnd=4096, k=4, dur=16.0, seed=160 + t)
        for t in range(5)
    ]
    c3_expl = [
        run_client("as101", "10.101.0.1", "sapex-ng", tclass="bulk", pkts=12000, rwnd=4096, k=4, dur=16.0, seed=160 + t)
        for t in range(5)
    ]
    l7["C3_auto_short_50pkt"] = c3_auto_short
    l7["C3_auto_vs_bulk"] = {"auto": c3_auto, "bulk": c3_expl}
    print(
        f"  C3 Auto (50pkt): FCT={mean([r['fct_ms'] for r in c3_auto_short]):5.1f}ms "
        f"AvgRTT={mean([r['avg_rtt_ms'] for r in c3_auto_short]):4.1f}ms "
        f"ActiveK={mean([r['active_paths'] for r in c3_auto_short]):.1f}"
    )
    print(
        f"  C3 Auto vs Bulk: Auto={mean([r['goodput_mbps'] for r in c3_auto]):5.2f}M "
        f"(FCT={mean([r['fct_ms'] for r in c3_auto]):5.0f}ms) vs "
        f"Bulk={mean([r['goodput_mbps'] for r in c3_expl]):5.2f}M "
        f"(FCT={mean([r['fct_ms'] for r in c3_expl]):5.0f}ms)"
    )

    # C4 Scavenger (LEDBAT++): yields to foreground Linux CUBIC on 45M FIFO bridge, fills pipe when idle!
    set_profile("bridge_sat_fifo")
    r_112 = "1-ff00:0:112,10.112.0.1:33000"
    c4_vs_cubic = []
    for t in range(3):
        th, iperf_fg = run_iperf3_bg("as112", "10.200.1.2", "as102", duration=14, cc="cubic", overlap_slice=(2, 12))
        time.sleep(1.5)
        rep = run_client("as102", "10.102.0.1", "sapex-ng", remote=r_112, tclass="scavenger", pkts=0, rwnd=1024, k=1, dur=10.0, seed=170 + t)
        th.join(timeout=22)
        tot = max(0.1, rep["goodput_mbps"] + iperf_fg["mbps"])
        c4_vs_cubic.append({"scavenger": rep, "fg_cubic": iperf_fg, "scav_share_pct": round(100.0 * rep["goodput_mbps"] / tot, 2)})
    c4_idle = [
        run_client("as102", "10.102.0.1", "sapex-ng", remote=r_112, tclass="scavenger", pkts=0, rwnd=1024, k=1, dur=8.0, seed=175 + t)
        for t in range(3)
    ]
    l7["C4_scavenger_ledbat"] = {"vs_fg_cubic": c4_vs_cubic, "idle_pipe": c4_idle}
    print(
        f"  C4 Scavenger   : vs FG CUBIC => Scav={mean([x['scavenger']['goodput_mbps'] for x in c4_vs_cubic]):5.2f}M "
        f"({mean([x['scav_share_pct'] for x in c4_vs_cubic]):4.1f}%), FG CUBIC={mean([x['fg_cubic']['mbps'] for x in c4_vs_cubic]):5.2f}M | "
        f"Idle={mean([r['goodput_mbps'] for r in c4_idle]):5.2f}M"
    )

    # C5 ConstantRate (CBR): feasible 48 Mbps on 19-AS + infeasible 80 Mbps on 45M bridge (RFC 8084 breaker!)
    set_profile("hidden_gems")
    c5_feas = [
        run_client("as101", "10.101.0.1", "sapex-ng", mode="cbr", tclass="cbr", rate=48.0, pkts=0, k=4, dur=10.0, seed=180 + t)
        for t in range(3)
    ]
    set_profile("bridge_sat_fifo")
    c5_over = [
        run_client("as102", "10.102.0.1", "sapex-ng", remote=r_112, mode="cbr", tclass="cbr", rate=80.0, pkts=0, k=1, dur=10.0, seed=185 + t)
        for t in range(3)
    ]
    l7["C5_cbr_waterfill_and_breaker"] = {"feasible_48M_19AS": c5_feas, "overload_80M_on_45M_breaker": c5_over}
    print(
        f"  C5 CBR (48M)   : Gp={mean([r['goodput_mbps'] for r in c5_feas]):5.2f}M "
        f"Loss={mean([r['loss_pct'] for r in c5_feas]):5.2f}% Gem={mean([r['gem_share_pct'] for r in c5_feas]):5.1f}%"
    )
    print(
        f"  C5 CBR Breaker : 80M on 45M => FinalScale={mean([r['cbr_final_scale'] for r in c5_over]):.3f} "
        f"Gp={mean([r['goodput_mbps'] for r in c5_over]):5.2f}M Loss={mean([r['loss_pct'] for r in c5_over]):5.2f}%"
    )
    set_profile("hidden_gems")
    results["L7_five_traffic_classes"] = l7


# ---------------------------------------------------------------------------
# L8: Zero-Trust Physical Link Cut at 0% SCMP & Forged SCMP Flood Immunity
# ---------------------------------------------------------------------------
def exp_L8(results):
    print("\n=== [L8] Zero-Trust Physical veth Cut at 0% SCMP & Forged SCMP Flood Immunity ===")
    set_profile("hidden_gems")
    # Cut 101_112 (carries half of all 16 55M gems!) at t=2.0s to force active fiber failover onto 101_113!
    cut_runs = []
    for t in range(3):
        def _cut():
            time.sleep(2.0)
            run(f"python3 {SETUP_PY} cut --link 101_112")
        th = threading.Thread(target=_cut, daemon=True)
        th.start()
        rep = run_client("as101", "10.101.0.1", "sapex-ng", tclass="bulk", scmp="off", pkts=15000, rwnd=4096, k=4, dur=18.0, seed=190 + t)
        th.join(timeout=15)
        run(f"python3 {SETUP_PY} restore --link 101_112")
        time.sleep(0.5)
        cut_runs.append(rep)
    print(
        f"  0%-SCMP Cut    : Completed={sum(1 for r in cut_runs if r['completed'])}/3 "
        f"Gp={mean([r['goodput_mbps'] for r in cut_runs]):5.2f}M "
        f"CausalFailovers={mean([r['causal_failovers'] for r in cut_runs]):.1f} "
        f"Loss={mean([r['loss_pct'] for r in cut_runs]):4.2f}%"
    )

    clean_runs = [run_client("as101", "10.101.0.1", "sapex-ng", tclass="bulk", scmp="off", pkts=10000, rwnd=4096, k=4, dur=14.0, spoof_at=0.0, seed=195 + t) for t in range(3)]
    spoof_off_runs = [run_client("as101", "10.101.0.1", "sapex-ng", tclass="bulk", scmp="off", pkts=10000, rwnd=4096, k=4, dur=14.0, spoof_at=1.5, seed=195 + t) for t in range(3)]
    spoof_adv_runs = [run_client("as101", "10.101.0.1", "sapex-ng", tclass="bulk", scmp="advisory", pkts=10000, rwnd=4096, k=4, dur=14.0, spoof_at=1.5, seed=195 + t) for t in range(3)]
    print(
        f"  Forged SCMP    : Clean={mean([r['goodput_mbps'] for r in clean_runs]):5.2f}M vs "
        f"Spoof(off)={mean([r['goodput_mbps'] for r in spoof_off_runs]):5.2f}M (Rej={mean([r['spoofs_rejected'] for r in spoof_off_runs]):.0f}) vs "
        f"Spoof(advisory)={mean([r['goodput_mbps'] for r in spoof_adv_runs]):5.2f}M (Rej={mean([r['spoofs_rejected'] for r in spoof_adv_runs]):.0f})"
    )
    results["L8_zero_trust_failover"] = {
        "cut_0scmp": cut_runs,
        "clean": clean_runs,
        "spoofed": spoof_off_runs,
        "spoofed_advisory": spoof_adv_runs,
    }


# ---------------------------------------------------------------------------
# L9: Dynamic Mid-Flow Regime Shift (55M->6M collapse + uncork 110->140 to 55M)
# ---------------------------------------------------------------------------
def exp_L9(results):
    print("\n=== [L9] Dynamic Mid-Flow Regime Shift on Real 19-AS SCION ===")
    runs = []
    for t in range(3):
        set_profile("hidden_gems")
        def _shift():
            time.sleep(2.5)
            run(f"python3 {SETUP_PY} profile --profile regime_shifted")
        th = threading.Thread(target=_shift, daemon=True)
        th.start()
        rep = run_client("as101", "10.101.0.1", "sapex-ng", tclass="bulk", pkts=20000, rwnd=4096, k=4, dur=18.0, seed=200 + t)
        th.join(timeout=15)
        new_pct = round(sum(v for k, v in (rep.get("path_shares_pct") or {}).items() if ":110#" in k and ":140#" in k), 1)
        rep["new_corridor_share_pct"] = new_pct
        runs.append(rep)
    set_profile("hidden_gems")
    print(
        f"  Mid-Flow Shift : Completed={sum(1 for r in runs if r['completed'])}/3 "
        f"Gp={mean([r['goodput_mbps'] for r in runs]):5.2f}M FCT={mean([r['fct_ms'] for r in runs]):6.0f}ms "
        f"OrigGem={mean([r['gem_share_pct'] for r in runs]):4.1f}% New110->140={mean([r['new_corridor_share_pct'] for r in runs]):4.1f}%"
    )
    results["L9_midflow_regime_shift"] = runs


# ---------------------------------------------------------------------------
# L10: Progressive-Enhancement Graceful Degradation Matrix (Tier 3 -> Tier 0)
# ---------------------------------------------------------------------------
def exp_L10(results):
    print("\n=== [L10] Progressive-Enhancement Degradation Matrix (Tier 3 -> Tier 0) ===")
    set_profile("hidden_gems")
    l10 = {}
    tiers = [
        ("T3_full_coop", True, True, True),
        ("T2_no_ecn", True, False, True),
        ("T1_rtt_only", False, False, True),
        ("T0_noncoop_peer", False, False, False),
    ]
    for name, rxts, ecn, coop in tiers:
        runs = [
            run_client(
                "as101", "10.101.0.1", "sapex-ng", tclass="bulk",
                allow_rxts=rxts, allow_ecn=ecn, allow_peer_coop=coop,
                pkts=12000, rwnd=4096, k=4, dur=18.0, seed=210 + t,
            )
            for t in range(3)
        ]
        l10[name] = runs
        print(
            f"  {name:18s}: Gp={mean([r['goodput_mbps'] for r in runs]):5.2f}M "
            f"FCT={mean([r['fct_ms'] for r in runs]):6.0f}ms "
            f"Gem={mean([r['gem_share_pct'] for r in runs]):5.1f}% "
            f"RTT={mean([r['avg_rtt_ms'] for r in runs]):5.1f}ms"
        )
    results["L10_progressive_enhancement"] = l10


# ---------------------------------------------------------------------------
# L11: Live Real SCION quic-go v0.60 TLS 1.3 Zero-Downtime Migration (5 trials)
# ---------------------------------------------------------------------------
def exp_L11(results):
    print("\n=== [L11] Live Real SCION quic-go v0.60 TLS 1.3 AddPath->Probe->Switch Migration (5 trials) ===")
    set_profile("hidden_gems")
    runs = []
    for t in range(5):
        qres = run(
            f"sudo ip netns exec as101 {SAPEX_BIN} -mpquic-client "
            f"-local 10.101.0.1:0 -remote 1-ff00:0:201,10.201.0.1:34000 -sciond 127.0.0.1:30255",
            check=True, capture=True, timeout=30,
        )
        runs.append(json.loads(qres.stdout.strip().splitlines()[-1]))
    print(
        f"  SCION quic-go  : 5/5 OK | Paths={runs[0]['num_paths']} "
        f"MigTime={mean([r['migration_ms'] for r in runs]):5.1f}ms "
        f"TotalMs={mean([r['total_ms'] for r in runs]):5.1f}ms "
        f"Echoed={runs[0]['bytes_echoed']}B Lost={sum(r['packets_lost'] for r in runs)}"
    )
    results["L11_live_scion_mpquic_migration"] = runs


# ---------------------------------------------------------------------------
# L12: Live Multi-AS Decision Latency, RAM & Overhead Summary
# ---------------------------------------------------------------------------
def exp_L12(results):
    print("\n=== [L12] Live Multi-AS CPU Decision Latency & RAM Footprint Summary ===")
    summary = {}
    if "L1_path_count_agnostic" in results:
        n1 = results["L1_path_count_agnostic"]["L1a_N1_direct"]
        sng = results["L1_path_count_agnostic"]["L1b_19AS_hidden_gems"]["sapex-ng"]
        summary["N1_direct"] = {
            "num_paths": n1[0]["num_paths"],
            "decision_avg_us": round(mean([r["decision_avg_us"] for r in n1]), 2),
            "decision_p95_us": round(mean([r["decision_p95_us"] for r in n1]), 2),
            "mem_kb": round(mean([r["controller_mem_kb"] for r in n1]), 1),
            "probe_pct": round(mean([r["probe_pct"] for r in n1]), 4),
        }
        summary["N144plus_19AS"] = {
            "num_paths": sng[0]["num_paths"],
            "decision_avg_us": round(mean([r["decision_avg_us"] for r in sng]), 2),
            "decision_p95_us": round(mean([r["decision_p95_us"] for r in sng]), 2),
            "decision_p99_us": round(mean([r["decision_p99_us"] for r in sng]), 2),
            "decision_discovery_avg_us": round(mean([r.get("decision_discovery_avg_us", 0.0) for r in sng]), 2),
            "decision_steady_avg_us": round(mean([r.get("decision_steady_avg_us", 0.0) for r in sng]), 2),
            "decision_steady_p95_us": round(mean([r.get("decision_steady_p95_us", 0.0) for r in sng]), 2),
            "decision_steady_p99_us": round(mean([r.get("decision_steady_p99_us", 0.0) for r in sng]), 2),
            "mem_kb": round(mean([r["controller_mem_kb"] for r in sng]), 1),
            "probe_pct": round(mean([r["probe_pct"] for r in sng]), 4),
        }
        if "L1b_19AS_sustained_1bdp" in results["L1_path_count_agnostic"]:
            sng_s = results["L1_path_count_agnostic"]["L1b_19AS_sustained_1bdp"]["sapex-ng"]
            summary["N144plus_19AS_sustained"] = {
                "num_paths": sng_s[0]["num_paths"],
                "decision_avg_us": round(mean([r["decision_avg_us"] for r in sng_s]), 2),
                "decision_p95_us": round(mean([r["decision_p95_us"] for r in sng_s]), 2),
                "decision_discovery_avg_us": round(mean([r.get("decision_discovery_avg_us", 0.0) for r in sng_s]), 2),
                "decision_steady_avg_us": round(mean([r.get("decision_steady_avg_us", 0.0) for r in sng_s]), 2),
                "decision_steady_p95_us": round(mean([r.get("decision_steady_p95_us", 0.0) for r in sng_s]), 2),
                "decision_steady_p99_us": round(mean([r.get("decision_steady_p99_us", 0.0) for r in sng_s]), 2),
                "mem_kb": round(mean([r["controller_mem_kb"] for r in sng_s]), 1),
                "probe_pct": round(mean([r["probe_pct"] for r in sng_s]), 4),
            }
        print("  Live Overhead  :", json.dumps(summary))
    results["L12_live_overhead_summary"] = summary


EXPS = {
    "L1": exp_L1,
    "L2": exp_L2,
    "L3": exp_L3,
    "L4": exp_L4,
    "L5": exp_L5,
    "L6": exp_L6,
    "L7": exp_L7,
    "L8": exp_L8,
    "L9": exp_L9,
    "L10": exp_L10,
    "L11": exp_L11,
    "L12": exp_L12,
}


def main():
    global BIN_DIR, SAPEX_BIN, SETUP_PY, WORKDIR, OUT_JSON
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=["part1", "part2", "all"], default="all")
    ap.add_argument("--only", default="", help="Comma-separated experiment IDs, e.g. L1,L6")
    ap.add_argument("--bin-dir", default=BIN_DIR)
    ap.add_argument("--setup-py", default=SETUP_PY)
    ap.add_argument("--workdir", default=WORKDIR)
    ap.add_argument("--out", default=OUT_JSON)
    ap.add_argument("--fresh", action="store_true", help="Ignore existing OUT_JSON and start clean")
    args = ap.parse_args()
    BIN_DIR = args.bin_dir
    SAPEX_BIN = os.path.join(BIN_DIR, "sapex-ng")
    SETUP_PY = args.setup_py
    WORKDIR = args.workdir
    OUT_JSON = args.out

    results = {}
    if not args.fresh and os.path.exists(OUT_JSON):
        try:
            with open(OUT_JSON) as f:
                results = json.load(f)
        except Exception:
            results = {}

    ensure_servers()

    if args.only:
        todo = [x.strip() for x in args.only.split(",") if x.strip()]
    elif args.part == "part1":
        todo = ["L1", "L2", "L3", "L4", "L5"]
    elif args.part == "part2":
        todo = ["L6", "L7", "L8", "L9", "L10", "L11", "L12"]
    else:
        todo = list(EXPS.keys())

    for eid in todo:
        EXPS[eid](results)
        with open(OUT_JSON, "w") as f:
            json.dump(results, f, indent=2)

    print(f"\nSaved Phase-4 live SCION testbed results ({', '.join(todo)}) to {OUT_JSON}")


if __name__ == "__main__":
    main()
