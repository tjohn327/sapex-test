#!/usr/bin/env python3
"""
SAPEX-NG Invariant I6: Scaled 19-AS (100+ Real sciond Paths) Testbed Evaluation Suite.

Runs the compiled standalone Go `go-sapex` binary (`sapex-ng`) over 76 real SCION v0.11
daemons across 19 Linux network namespaces shaped by real kernel tc netem/tbf/fq_codel,
alongside real Linux kernel iperf3 TCP CUBIC & TCP BBR competitors and live quic-go v0.60
TLS 1.3 zero-downtime SCION path migration!
"""

import json
import os
import subprocess
import sys
import threading
import time

BIN_DIR = "/home/tony/sapex-scratch/bin"
SAPEX_BIN = os.path.join(BIN_DIR, "sapex-ng")
SETUP_PY = "/home/tony/sapex-scratch/setup_scion_100paths.py"
WORKDIR = "/home/tony/sapex-scratch/scion_100p"
OUT_JSON = "/home/tony/sapex-scratch/scion_100p/testbed_ng_results.json"


def run(cmd, check=True, capture=True, timeout=90):
    return subprocess.run(cmd, shell=True, check=check, text=True, capture_output=capture, timeout=timeout)


def set_profile(prof):
    run(f"python3 {SETUP_PY} profile --profile {prof}")
    time.sleep(0.3)


def ensure_servers():
    run("sudo pkill -x sapex-ng || true", check=False)
    time.sleep(0.3)
    log_dir = os.path.join(WORKDIR, "logs")
    os.makedirs(log_dir, exist_ok=True)
    # 1. Cooperative snetshim server on as201:33000
    run(
        f"sudo ip netns exec as201 sh -c 'nohup {SAPEX_BIN} -server "
        f"-local 10.201.0.1:33000 -sciond 127.0.0.1:30255 "
        f"</dev/null >{log_dir}/server_snet.log 2>&1 &'"
    )
    # 2. Real SCION quic-go v0.60 TLS 1.3 server on as201:34000
    run(
        f"sudo ip netns exec as201 sh -c 'nohup {SAPEX_BIN} -mpquic-server "
        f"-local 10.201.0.1:34000 -sciond 127.0.0.1:30255 "
        f"</dev/null >{log_dir}/server_mpquic.log 2>&1 &'"
    )
    time.sleep(0.6)


def is_gem_path_id(pid):
    # Pure 55 Mbps fiber paths traverse ONLY {112,113} -> {122,123} -> {132,133} -> {142,143}
    for bad in (":110#", ":111#", ":120#", ":121#", ":130#", ":131#", ":140#", ":141#"):
        if bad in pid:
            return False
    return (":112#" in pid or ":113#" in pid) and (":142#" in pid or ":143#" in pid)


def gem_share_pct(rep):
    shares = rep.get("path_shares_pct", {}) or {}
    return round(sum(v for k, v in shares.items() if is_gem_path_id(k)), 1)


def run_client(ns, local_ip, algo, mode="cc", intent="bulk", scmp="off", pkts=8000, rwnd=1024, k=3, rate=48.0, dur=14.0, spoof_at=0.0, seed=42):
    cmd = (
        f"sudo ip netns exec {ns} {SAPEX_BIN} "
        f"-local {local_ip}:0 -remote 1-ff00:0:201,10.201.0.1:33000 "
        f"-sciond 127.0.0.1:30255 -algo {algo} -mode {mode} -intent {intent} -scmp {scmp} "
        f"-pkts {pkts} -rwnd {rwnd} -k {k} -rate {rate} -dur {dur} -spoof-at {spoof_at} -seed {seed}"
    )
    res = run(cmd, check=True, capture=True, timeout=int(dur) + 25)
    line = res.stdout.strip().splitlines()[-1]
    rep = json.loads(line)
    rep["gem_share_pct"] = gem_share_pct(rep)
    return rep


def run_iperf3_bg(server_ns, server_ip, client_ns, duration=9, cc="cubic", port=5201):
    out = {"mbps": 0.0}
    run(f"sudo ip netns exec {server_ns} pkill -x iperf3 || true", check=False)
    srv = subprocess.Popen(
        f"sudo ip netns exec {server_ns} iperf3 -s -1 -p {port} -B {server_ip}",
        shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(0.25)
    c_cmd = f"sudo ip netns exec {client_ns} iperf3 -c {server_ip} -p {port} -C {cc} -t {duration} -J"

    def _worker():
        try:
            r = run(c_cmd, check=False, capture=True, timeout=duration + 15)
            data = json.loads(r.stdout)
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
    ensure_servers()
    results = {}

    # ------------------------------------------------------------------
    # I6a: 100+ Real sciond Paths — Hidden Disjoint 55 Mbps Fiber Discovery
    # ------------------------------------------------------------------
    print("\n=== [I6a] Real 19-AS SCION (100+ sciond Paths): Hidden-Gem Discovery (3 trials) ===")
    set_profile("hidden_gems")
    i6a = {}
    for algo in ("sapex-ng", "sapex-ng-olia", "sapex-v3", "olia-mp", "single-path"):
        runs = [run_client("as101", "10.101.0.1", algo, mode="cc", intent="bulk", pkts=12000, rwnd=1024, k=3, dur=18.0, seed=10 + t) for t in range(3)]
        i6a[algo] = runs
        print(
            f"  {algo:14s}: Paths={runs[0]['num_paths']:3d} "
            f"Gp={sum(r['goodput_mbps'] for r in runs)/3:5.2f}M "
            f"FCT={sum(r['fct_ms'] for r in runs)/3:6.0f}ms "
            f"GemShare={sum(r['gem_share_pct'] for r in runs)/3:5.1f}% "
            f"Probe={sum(r['probe_pct'] for r in runs)/3:.3f}% "
            f"DecUs={sum(r['decision_avg_us'] for r in runs)/3:5.1f}us"
        )
    results["I6a_100plus_hidden_gems"] = i6a

    # ------------------------------------------------------------------
    # I6b: Tight W_rx=256 Do-No-Harm on Real SCION
    # ------------------------------------------------------------------
    print("\n=== [I6b] Real SCION Tight W_rx=256 Do-No-Harm (2 trials) ===")
    i6b = {}
    for algo in ("sapex-ng", "single-path", "olia-mp"):
        runs = [run_client("as101", "10.101.0.1", algo, mode="cc", intent="bulk", pkts=6000, rwnd=256, k=3, dur=14.0, seed=30 + t) for t in range(2)]
        i6b[algo] = runs
        print(
            f"  {algo:14s}: Gp={sum(r['goodput_mbps'] for r in runs)/2:5.2f}M "
            f"FCT={sum(r['fct_ms'] for r in runs)/2:6.0f}ms "
            f"rwndStall={sum(r['rwnd_stall_ms'] for r in runs)/2:5.1f}ms"
        )
    results["I6b_tight_rwnd"] = i6b

    # ------------------------------------------------------------------
    # I6c: Real Linux Kernel TCP CUBIC & TCP BBR Coexistence on 45 Mbps Saturated Bridge
    # ------------------------------------------------------------------
    print("\n=== [I6c] Real Kernel TCP CUBIC & BBR Coexistence on Saturated 45 Mbps Bridge (as102 -> as201) ===")
    set_profile("bridge_sat")
    i6c = {}
    for cc in ("cubic", "bbr"):
        th, iperf_out = run_iperf3_bg("as112", "10.200.1.2", "as102", duration=10, cc=cc)
        time.sleep(0.4)
        rep = run_client("as102", "10.102.0.1", "sapex-ng", mode="cc", intent="bulk", pkts=0, rwnd=512, k=3, dur=10.0, seed=55)
        th.join(timeout=15)
        tot = max(0.1, rep["goodput_mbps"] + iperf_out["mbps"])
        share = round(100.0 * rep["goodput_mbps"] / tot, 1)
        i6c[cc] = {"sapex_ng": rep, "kernel_iperf3": iperf_out, "sapex_share_pct": share}
        print(f"  vs Linux {cc.upper():5s} (fq_codel): SAPEX-NG={rep['goodput_mbps']:5.2f}M ({share:4.1f}%), Kernel {cc.upper()}={iperf_out['mbps']:5.2f}M LockIn={rep['lockin_confirmations']}")
    set_profile("bridge_sat_fifo")
    th, iperf_fifo = run_iperf3_bg("as112", "10.200.1.2", "as102", duration=10, cc="bbr")
    time.sleep(0.4)
    rep_fifo = run_client("as102", "10.102.0.1", "sapex-ng", mode="cc", intent="bulk", pkts=0, rwnd=512, k=3, dur=10.0, seed=55)
    th.join(timeout=15)
    tot_f = max(0.1, rep_fifo["goodput_mbps"] + iperf_fifo["mbps"])
    sh_f = round(100.0 * rep_fifo["goodput_mbps"] / tot_f, 1)
    i6c["bbr_fifo"] = {"sapex_ng": rep_fifo, "kernel_iperf3": iperf_fifo, "sapex_share_pct": sh_f}
    print(f"  vs Linux BBR   (FIFO)    : SAPEX-NG={rep_fifo['goodput_mbps']:5.2f}M ({sh_f:4.1f}%), Kernel BBR={iperf_fifo['mbps']:5.2f}M LockIn={rep_fifo['lockin_confirmations']}")
    set_profile("bridge_uncong")
    uncong_rep = run_client("as102", "10.102.0.1", "sapex-ng", mode="cc", intent="bulk", pkts=10000, rwnd=1024, k=3, dur=12.0, seed=56)
    i6c["uncongested_bridge"] = uncong_rep
    print(f"  Uncong Bridge            : SAPEX-NG={uncong_rep['goodput_mbps']:.2f}M (Paths={uncong_rep['num_paths']}, GemShare={uncong_rep['gem_share_pct']:.1f}%)")
    results["I6c_kernel_fairness"] = i6c

    # ------------------------------------------------------------------
    # I6d: Real Physical Link Cut at 0% SCMP + Forged SCMP Flood Immunity
    # ------------------------------------------------------------------
    print("\n=== [I6d] Real Physical veth Cut at 0% SCMP + Forged SCMP Flood Immunity ===")
    set_profile("hidden_gems")
    cut_done = []

    def _cut_link():
        time.sleep(2.0)
        run(f"python3 {SETUP_PY} cut --link 142_201")
        cut_done.append(True)

    cth = threading.Thread(target=_cut_link, daemon=True)
    cth.start()
    cut_rep = run_client("as101", "10.101.0.1", "sapex-ng", mode="cc", intent="bulk", scmp="off", pkts=12000, rwnd=1024, k=3, dur=16.0, seed=11)
    cth.join(timeout=10)
    run(f"python3 {SETUP_PY} restore --link 142_201")
    time.sleep(0.5)
    print(f"  0%-SCMP Cut    : Completed={cut_rep['completed']} Gp={cut_rep['goodput_mbps']:.2f}M CausalFailovers={cut_rep['causal_failovers']} Loss={cut_rep['loss_pct']:.2f}%")

    clean_rep = run_client("as101", "10.101.0.1", "sapex-ng", mode="cc", intent="bulk", scmp="off", pkts=8000, rwnd=1024, k=3, dur=12.0, spoof_at=0.0, seed=11)
    spoof_rep = run_client("as101", "10.101.0.1", "sapex-ng", mode="cc", intent="bulk", scmp="off", pkts=8000, rwnd=1024, k=3, dur=12.0, spoof_at=1.5, seed=11)
    print(f"  Forged SCMP    : Clean={clean_rep['goodput_mbps']:.2f}M vs Spoofed={spoof_rep['goodput_mbps']:.2f}M (SpoofsRejected={spoof_rep['spoofs_rejected']})")
    results["I6d_zero_trust"] = {"cut_0scmp": cut_rep, "clean": clean_rep, "spoofed": spoof_rep}

    # ------------------------------------------------------------------
    # I6e: Real SCION quic-go v0.60 TLS 1.3 + Zero-Downtime AddPath->Probe->Switch
    # ------------------------------------------------------------------
    print("\n=== [I6e] Real SCION quic-go v0.60 TLS 1.3 + Live AddPath->Probe->Switch Migration ===")
    qres = run(
        f"sudo ip netns exec as101 {SAPEX_BIN} -mpquic-client "
        f"-local 10.101.0.1:0 -remote 1-ff00:0:201,10.201.0.1:34000 -sciond 127.0.0.1:30255",
        check=True, capture=True, timeout=30,
    )
    qdata = json.loads(qres.stdout.strip().splitlines()[-1])
    results["I6e_real_scion_mpquic"] = qdata
    print(
        f"  SCION quic-go  : Paths={qdata['num_paths']} Migrations={qdata['migrations']} "
        f"MigTime={qdata['migration_ms']:.1f}ms Echoed={qdata['bytes_echoed']}B "
        f"SRTT={qdata['srtt_pre_ms']:.1f}->{qdata['srtt_post_ms']:.1f}ms Lost={qdata['packets_lost']}"
    )

    # ------------------------------------------------------------------
    # I6f: Real Kernel 1% Random Wireless Loss (Delay-Confirmed Hybrid CC)
    # ------------------------------------------------------------------
    print("\n=== [I6f] Real Linux netem 1% Random Wireless Loss (as101 -> as201, 2 trials) ===")
    set_profile("wireless_loss")
    i6f = {}
    for algo in ("sapex-ng", "olia-mp", "single-path"):
        runs = [run_client("as101", "10.101.0.1", algo, mode="cc", intent="bulk", pkts=8000, rwnd=1024, k=3, dur=18.0, seed=70 + t) for t in range(2)]
        i6f[algo] = runs
        print(
            f"  {algo:14s}: Gp={sum(r['goodput_mbps'] for r in runs)/2:5.2f}M "
            f"FCT={sum(r['fct_ms'] for r in runs)/2:6.0f}ms "
            f"GemShare={sum(r['gem_share_pct'] for r in runs)/2:5.1f}% "
            f"Loss={sum(r['loss_pct'] for r in runs)/2:4.2f}%"
        )
    results["I6f_wireless_loss_1pct"] = i6f

    # ------------------------------------------------------------------
    # I6g: Real Linux tc Shallow-Buffer (24 KB / ~16 pkt FIFO) vs Kernel CUBIC
    # ------------------------------------------------------------------
    print("\n=== [I6g] Real Linux tc Shallow 24KB FIFO Bridge vs Kernel TCP CUBIC ===")
    set_profile("bridge_shallow")
    th_sh, iperf_sh = run_iperf3_bg("as112", "10.200.1.2", "as102", duration=10, cc="cubic")
    time.sleep(0.4)
    rep_sh = run_client("as102", "10.102.0.1", "sapex-ng", mode="cc", intent="bulk", pkts=0, rwnd=512, k=3, dur=10.0, seed=57)
    th_sh.join(timeout=15)
    tot_sh = max(0.1, rep_sh["goodput_mbps"] + iperf_sh["mbps"])
    sh_pct = round(100.0 * rep_sh["goodput_mbps"] / tot_sh, 1)
    results["I6g_shallow_buffer_vs_cubic"] = {"sapex_ng": rep_sh, "kernel_iperf3": iperf_sh, "sapex_share_pct": sh_pct}
    print(f"  vs Linux CUBIC (24KB FIFO): SAPEX-NG={rep_sh['goodput_mbps']:5.2f}M ({sh_pct:4.1f}%, Loss={rep_sh['loss_pct']:.2f}%), Kernel CUBIC={iperf_sh['mbps']:5.2f}M LockIn={rep_sh['lockin_confirmations']}")

    # ------------------------------------------------------------------
    # I6h: Real Mid-Flow Dynamic Regime Shift (tc collapse 55->6M + uncork 110->140 to 55M @ t=2.5s)
    # ------------------------------------------------------------------
    print("\n=== [I6h] Real Mid-Flow Dynamic Regime Shift on 2,880 SCION Paths ===")
    set_profile("hidden_gems")
    def _trigger_shift():
        time.sleep(2.5)
        run(f"python3 {SETUP_PY} profile --profile regime_shifted")
    sth = threading.Thread(target=_trigger_shift, daemon=True)
    sth.start()
    shift_rep = run_client("as101", "10.101.0.1", "sapex-ng", mode="cc", intent="bulk", pkts=18000, rwnd=1024, k=3, dur=16.0, seed=13)
    sth.join(timeout=15)
    new_corridor_pct = round(sum(v for k, v in (shift_rep.get("path_shares_pct") or {}).items() if ":110#" in k and ":140#" in k), 1)
    shift_rep["new_corridor_share_pct"] = new_corridor_pct
    results["I6h_midflow_regime_shift"] = shift_rep
    print(f"  Mid-Flow Shift : Completed={shift_rep['completed']} Gp={shift_rep['goodput_mbps']:.2f}M FCT={shift_rep['fct_ms']:.0f}ms OrigGem={shift_rep['gem_share_pct']:.1f}% New110->140={new_corridor_pct:.1f}%")
    set_profile("hidden_gems")

    with open(OUT_JSON, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nSaved complete I6 real SCION testbed results to {OUT_JSON}")


if __name__ == "__main__":
    main()
