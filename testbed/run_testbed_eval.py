#!/usr/bin/env python3
"""
Real 6-AS SCION Multi-Path Linux Netns Testbed Evaluation Suite (T1-T5).

Runs real SCION v0.11 traffic via the compiled Go `sapex-scion` prototype
through real sciond, scion-control-service, and scion-border-router daemons
over real Linux kernel tc netem / tbf / fq_codel qdiscs alongside real
Linux kernel TCP CUBIC and TCP BBR (iperf3) competitors.
"""

import json
import os
import subprocess
import sys
import threading
import time

BIN_DIR = "/home/tony/sapex-scratch/bin"
SAPEX_BIN = os.path.join(BIN_DIR, "sapex-scion")
SETUP_PY = "/home/tony/sapex-scratch/setup_scion_netns.py"
OUT_JSON = "/home/tony/sapex-scratch/scion_testbed/testbed_results.json"


def run(cmd, check=True, capture=True, timeout=60):
    return subprocess.run(cmd, shell=True, check=check, text=True, capture_output=capture, timeout=timeout)


def set_profile(prof):
    run(f"python3 {SETUP_PY} profile --profile {prof}")
    time.sleep(0.2)


def ensure_server():
    run("sudo pkill -x sapex-scion || true", check=False)
    time.sleep(0.2)
    run(
        f"sudo ip netns exec as120 sh -c 'nohup {SAPEX_BIN} -server "
        f"-local 10.120.0.1:33000 -sciond 127.0.0.1:30255 "
        f"</dev/null >/home/tony/sapex-scratch/scion_testbed/logs/server.log 2>&1 &'"
    )
    time.sleep(0.5)


def run_client(ns, local_ip, algo, mode="cc", scmp="off", pkts=3500, rwnd=256, k=3, rate=48.0, dur=12.0, spoof_at=0.0):
    cmd = (
        f"sudo ip netns exec {ns} {SAPEX_BIN} "
        f"-local {local_ip}:0 -remote 1-ff00:0:120,10.120.0.1:33000 "
        f"-sciond 127.0.0.1:30255 -algo {algo} -mode {mode} -scmp {scmp} "
        f"-pkts {pkts} -rwnd {rwnd} -k {k} -rate {rate} -dur {dur} -spoof-at {spoof_at}"
    )
    res = run(cmd, check=True, capture=True, timeout=int(dur) + 20)
    line = res.stdout.strip().splitlines()[-1]
    return json.loads(line)


def run_iperf3_bg(server_ns, server_ip, client_ns, duration=8, cc="cubic", udp_mbps=None, port=5201):
    """Run real Linux kernel iperf3 (TCP CUBIC/BBR or UDP) in background and return result dict."""
    out = {"mbps": 0.0}
    run(f"sudo ip netns exec {server_ns} pkill -f 'iperf3 -s -p {port}' || true", check=False)
    srv = subprocess.Popen(
        f"sudo ip netns exec {server_ns} iperf3 -s -1 -p {port} -B {server_ip}",
        shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(0.25)
    if udp_mbps is not None:
        c_cmd = f"sudo ip netns exec {client_ns} iperf3 -c {server_ip} -p {port} -u -b {udp_mbps}M -t {duration} -J"
    else:
        c_cmd = f"sudo ip netns exec {client_ns} iperf3 -c {server_ip} -p {port} -C {cc} -t {duration} -J"

    def _worker():
        try:
            r = run(c_cmd, check=False, capture=True, timeout=duration + 10)
            data = json.loads(r.stdout)
            if udp_mbps is not None:
                out["mbps"] = round(data["end"]["sum"]["bits_per_second"] / 1e6, 2)
            else:
                out["mbps"] = round(data["end"]["sum_received"]["bits_per_second"] / 1e6, 2)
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


def main():
    ensure_server()
    results = {}

    # ------------------------------------------------------------------
    # T1a: Real SCION Heterogeneous-RTT CC (40ms vs 130ms vs 180ms RTT, rwnd=256)
    # ------------------------------------------------------------------
    print("\n=== T1a: Real SCION Heterogeneous-RTT CC (skew_45ms, rwnd=256, 3 trials) ===")
    set_profile("skew_45ms")
    t1a = {}
    for algo in ("sapex3", "sapex3-minrtt", "olia-mp", "single-path"):
        runs = [run_client("as110", "10.110.0.1", algo, mode="cc", pkts=8000, rwnd=256, k=3, dur=12.0) for _ in range(3)]
        t1a[algo] = runs
        print(
            f"  {algo:14s}: FCT={sum(r['fct_ms'] for r in runs)/3:6.1f}ms "
            f"Gp={sum(r['goodput_mbps'] for r in runs)/3:5.2f}M "
            f"AppP95={sum(r['app_p95_ms'] for r in runs)/3:5.1f}ms "
            f"RD95={sum(r['reorder_depth_p95'] for r in runs)/3:5.1f} "
            f"rwndStall={sum(r['rwnd_stall_ms'] for r in runs)/3:5.1f}ms "
            f"DecUs={sum(r['decision_avg_us'] for r in runs)/3:5.1f}us"
        )
    results["T1a_skew_cc"] = t1a

    # ------------------------------------------------------------------
    # T1b: Real SCION Deep-FIFO (tbf) vs Shallow AQM (fq_codel) CBR (56 Mbps offered)
    # ------------------------------------------------------------------
    print("\n=== T1b: Real SCION Deep-FIFO vs Linux Kernel fq_codel AQM (56 Mbps CBR, 3 trials) ===")
    set_profile("fifo_vs_aqm")
    t1b = {}
    for algo in ("sapex3", "static-ecmp", "single-path"):
        runs = [run_client("as110", "10.110.0.1", algo, mode="cbr", pkts=25000, rate=56.0, k=2, dur=6.0) for _ in range(3)]
        t1b[algo] = runs
        print(
            f"  {algo:14s}: Loss={sum(r['loss_pct'] for r in runs)/3:5.2f}% "
            f"RTT={sum(r['avg_rtt_ms'] for r in runs)/3:5.1f}ms "
            f"Gp={sum(r['goodput_mbps'] for r in runs)/3:5.2f}M "
            f"Shares={runs[0]['path_shares_pct']}"
        )
    results["T1b_fifo_vs_fqcodel"] = t1b

    # ------------------------------------------------------------------
    # T2a: Real SCION Uncongested Access Bridge (stub 101 -> 120, 100M bridge + 2x35M trunks)
    # ------------------------------------------------------------------
    print("\n=== T2a: Real SCION Uncongested Access Bridge (stub as101 -> as120, 3 trials) ===")
    set_profile("bridge_uncong")
    t2a = {}
    for algo in ("sapex3", "olia-mp", "umcc-mp"):
        runs = [run_client("as101", "10.101.0.1", algo, mode="cc", pkts=10000, rwnd=512, k=2, dur=10.0) for _ in range(3)]
        t2a[algo] = runs
        print(
            f"  {algo:14s}: Gp={sum(r['goodput_mbps'] for r in runs)/3:5.2f}M "
            f"FCT={sum(r['fct_ms'] for r in runs)/3:6.1f}ms "
            f"SBL_FP={sum(r['sbl_detections'] for r in runs)/3:4.1f} "
            f"Shares={runs[0]['path_shares_pct']}"
        )
    results["T2a_bridge_uncong"] = t2a

    # ------------------------------------------------------------------
    # T2b: Real SCION Saturated Access Bridge (45M) vs Real Linux Kernel CUBIC & BBR (iperf3)
    # ------------------------------------------------------------------
    print("\n=== T2b: Real SCION Saturated Bridge (45M) vs Real Linux Kernel TCP CUBIC & BBR ===")
    set_profile("bridge_sat")
    t2b = {}
    for bg_cc in ("cubic", "bbr"):
        t2b[bg_cc] = {}
        for algo in ("sapex3", "olia-mp", "uncoupled-mp"):
            trials = []
            for _ in range(3):
                # Real Linux kernel iperf3 shares v101_110 (10.200.1.1 -> 10.200.1.2)
                th, bg_out = run_iperf3_bg("as110", "10.200.1.2", "as101", duration=8, cc=bg_cc, port=5201)
                time.sleep(0.2)
                rep = run_client("as101", "10.101.0.1", algo, mode="cc", pkts=120000, rwnd=512, k=2, dur=8.0)
                th.join(timeout=15)
                bg_m = bg_out.get("mbps", 0.0)
                sh = 100.0 * rep["goodput_mbps"] / max(1e-6, rep["goodput_mbps"] + bg_m)
                trials.append({"sapex": rep, "bg_mbps": bg_m, "mp_share_pct": round(sh, 1)})
            t2b[bg_cc][algo] = trials
            print(
                f"  vs {bg_cc:5s} | {algo:14s}: MP={sum(x['sapex']['goodput_mbps'] for x in trials)/3:5.2f}M "
                f"BG={sum(x['bg_mbps'] for x in trials)/3:5.2f}M "
                f"MP_Share={sum(x['mp_share_pct'] for x in trials)/3:5.1f}% "
                f"LockInDet={sum(1 for x in trials if x['sapex']['coupled_detections']>0)}/3"
            )
    results["T2b_bridge_sat_cubic_bbr"] = t2b

    # ------------------------------------------------------------------
    # T3: Real SCION Synchronized Independent Congestion (Zero-FP Validation on Linux Kernel)
    # ------------------------------------------------------------------
    print("\n=== T3: Real SCION Synchronized Independent Congestion (as110 -> as120, 3 trials) ===")
    set_profile("default")
    t3 = []
    for _ in range(3):
        # Independent synchronized UDP cross-traffic saturating v111_120 and v112_120 simultaneously!
        th1, b1 = run_iperf3_bg("as120", "10.200.3.2", "as111", duration=7, udp_mbps=22, port=5202)
        th2, b2 = run_iperf3_bg("as120", "10.200.5.2", "as112", duration=7, udp_mbps=22, port=5203)
        time.sleep(0.15)
        rep = run_client("as110", "10.110.0.1", "sapex3", mode="cc", pkts=120000, rwnd=512, k=2, dur=7.5)
        th1.join(timeout=12)
        th2.join(timeout=12)
        t3.append(rep)
    fpr = 100.0 * sum(1 for r in t3 if (r["coupled_detections"] > 0 or r["sbl_detections"] > 0)) / len(t3)
    print(f"  sapex3: FalsePosRate={fpr:4.1f}%  Goodput={sum(r['goodput_mbps'] for r in t3)/3:5.2f}M")
    results["T3_sync_indep_fp"] = t3

    # ------------------------------------------------------------------
    # T4: Real Physical veth Link Cut (0% SCMP) & Forged Unauthenticated SCMP Attack
    # ------------------------------------------------------------------
    print("\n=== T4a: Real Physical `ip link set v110_111 down` Cut at 0% SCMP (3 trials) ===")
    set_profile("default")
    t4a = {}
    for algo in ("sapex3", "olia-mp"):
        runs = []
        for _ in range(3):
            def _cutter():
                time.sleep(1.0)
                run(f"python3 {SETUP_PY} cut --link 110_111", check=False)
                time.sleep(3.5)
                run(f"python3 {SETUP_PY} restore --link 110_111", check=False)
            ct = threading.Thread(target=_cutter, daemon=True)
            ct.start()
            rep = run_client("as110", "10.110.0.1", algo, mode="cc", scmp="off", pkts=10000, rwnd=256, k=3, dur=12.0)
            ct.join(timeout=10)
            run(f"python3 {SETUP_PY} restore --link 110_111", check=False)
            time.sleep(0.3)
            runs.append(rep)
        t4a[algo] = runs
        print(
            f"  {algo:14s}: Comp={sum(1 for r in runs if r['completed'])}/3 "
            f"FCT={sum(r['fct_ms'] for r in runs)/3:6.1f}ms "
            f"Gp={sum(r['goodput_mbps'] for r in runs)/3:5.2f}M "
            f"CausalFailovers={sum(r['causal_failovers'] for r in runs)/3:4.1f}"
        )
    results["T4a_phys_cut_noscmp"] = t4a

    print("\n=== T4b: Forged Unauthenticated SCMP Attack on Healthy Primary Link (3 trials) ===")
    set_profile("default")
    t4b = {}
    for label, scmp_pol in (("sapex3_off", "off"), ("sapex3_advisory", "advisory"), ("sapex3_naive", "naive")):
        runs = [
            run_client("as110", "10.110.0.1", "sapex3", mode="cc", scmp=scmp_pol, pkts=10000, rwnd=256, k=2, dur=10.0, spoof_at=0.6)
            for _ in range(3)
        ]
        t4b[label] = runs
        print(
            f"  {label:16s}: FCT={sum(r['fct_ms'] for r in runs)/3:6.1f}ms "
            f"Gp={sum(r['goodput_mbps'] for r in runs)/3:5.2f}M "
            f"SpoofsRej={sum(r['spoofs_rejected'] for r in runs)/3:4.1f} "
            f"Shares={runs[0]['path_shares_pct']}"
        )
    results["T4b_spoof_scmp"] = t4b

    with open(OUT_JSON, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nSaved complete real SCION testbed results to {OUT_JSON}")


if __name__ == "__main__":
    main()
