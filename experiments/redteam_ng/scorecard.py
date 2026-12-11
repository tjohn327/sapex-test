# experiments/redteam_ng/scorecard.py
"""
SAPEX-NG Red-Team Benchmark Suite & Automated Invariant Scorecard (I1-I5).

Tests SAPEX-NG ruthlessly across 5 non-negotiable engineering invariants:
  I1: Do No Harm vs. Single-Path (tight W_rx, generous W_rx aggregation, short RPC)
  I2: 300-500 Path Hidden-Gem Discovery, Probe Overhead (<2%), & Scaling
  I3: Multi-Host SBD Safety (Sync bursts, uncongested bridge, 20 concurrent SAPEX hosts vs CUBIC)
  I4: Zero-Trust & Churn Resilience (Scheduled SCION expiry, 0%-SCMP cut w/ zero collateral quarantine, forged SCMP)
  I5: Reverse-Path ACK Drop Immunity (Multipath ACK return) & Mixed FIFO/CoDel + BBR/CUBIC Coexistence
"""

import contextlib
import io
import json
import os
import random
import statistics
import sys
import tempfile
import time
import simpy

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from topology import Topology
from application import Application
from metrics import MetricsCollector
from sapex_ng import SAPEXNGAlgorithm, extract_inter_as_edges, undirected_edge
from sapex3_algorithm import Sapex3Algorithm
from algorithms.single_path_cc import LowestLatencyCubicAlgorithm, LowestLatencyBbrAlgorithm
from algorithms.mpquic_olia import MpquicOliaAlgorithm
from algorithms.disjoint_umcc import DisjointUmccAlgorithm


def _quiet_run(env, until):
    with contextlib.redirect_stdout(io.StringIO()):
        env.run(until=until)


def _flow_m(mc, name):
    m = mc.get_flow_stats(name)
    m["fct_eff"] = m["fct_ms"] if m["fct_ms"] is not None else m["transfer_time_ms"]
    return m


def _write_temp_topo(data):
    fd, path = tempfile.mkstemp(prefix="sapex_ng_topo_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return path


def _inject_paths(algo, src_as, dst_as, paths):
    algo.path_store[(src_as, dst_as)] = [list(p) for p in paths]
    algo.path_store[(dst_as, src_as)] = [list(reversed(p)) for p in paths]


def _make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=65, d_slow=90):
    """3-trunk skewed topology (40 / 130 / 180 ms RTTs) matching real testbed T1a."""
    return {
        "1-ff00:0:110": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:111", "neighbor_router": "br-1", "latency_ms": d_fast // 2, "bandwidth_mbps": bw_fast},
                {"isd_as": "1-ff00:0:112", "neighbor_router": "br-1", "latency_ms": d_mid // 2, "bandwidth_mbps": bw_slow},
                {"isd_as": "1-ff00:0:113", "neighbor_router": "br-1", "latency_ms": d_slow // 2, "bandwidth_mbps": bw_slow},
            ]}},
            "hosts": {"h1": {"addr": "10.0.1.1"}},
        },
        "1-ff00:0:111": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": d_fast - d_fast // 2, "bandwidth_mbps": bw_fast},
            ]}},
        },
        "1-ff00:0:112": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": d_mid - d_mid // 2, "bandwidth_mbps": bw_slow},
            ]}},
        },
        "1-ff00:0:113": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": d_slow - d_slow // 2, "bandwidth_mbps": bw_slow},
            ]}},
        },
        "1-ff00:0:120": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": []}},
            "hosts": {"h1": {"addr": "10.0.2.1"}},
        },
    }


def _skew_paths():
    return [
        ["1-ff00:0:110-br-1", "1-ff00:0:111-br-1", "1-ff00:0:120-br-1"],
        ["1-ff00:0:110-br-1", "1-ff00:0:112-br-1", "1-ff00:0:120-br-1"],
        ["1-ff00:0:110-br-1", "1-ff00:0:113-br-1", "1-ff00:0:120-br-1"],
    ]


# ---------------------------------------------------------------------------
# I1: Do No Harm vs. Single-Path (Tight W_rx, Generous W_rx, Short RPC)
# ---------------------------------------------------------------------------

def run_i1_do_no_harm():
    print("\n=== [I1] Do No Harm vs. Single-Path ===")
    topo_path = _write_temp_topo(_make_skew_topo())
    paths = _skew_paths()

    def _run_case(algo_fn, rwnd, num_pkts, rev_pol="cleanest", seed=7):
        random.seed(seed)
        env = simpy.Environment()
        topo = Topology(env, topo_path)
        algo = algo_fn(topo)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths)
        mc = MetricsCollector()
        res = {"latencies": [], "packet_loss": 0}
        app = Application(
            env, "f1",
            topo.get_host("1-ff00:0:110,10.0.1.1"),
            topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo,
            {"name": "f1", "num_packets": num_pkts, "start_time_ms": 0, "transport_mode": "cc"},
            res, metrics_collector=mc, strict_causal=True,
            rwnd_packets=rwnd, reverse_path_policy=rev_pol,
        )
        env.process(app.run())
        _quiet_run(env, until=15000)
        m = _flow_m(mc, "f1")
        return m["goodput_mbps"], m["fct_eff"], m.get("rwnd_stall_ms", 0.0)

    # I1a: Tight W_rx = 256, 2000 pkts
    sp_gp, sp_fct, _ = _run_case(lambda t: LowestLatencyCubicAlgorithm(t), 256, 2000, "symmetric")
    v3_gp, v3_fct, _ = _run_case(lambda t: Sapex3Algorithm(t), 256, 2000, "symmetric")
    ol_gp, ol_fct, _ = _run_case(lambda t: MpquicOliaAlgorithm(t), 256, 2000, "symmetric")
    ng_gp, ng_fct, ng_st = _run_case(lambda t: SAPEXNGAlgorithm(t, seed=7), 256, 2000, "cleanest")

    # I1b: Generous W_rx = 1024, 3000 pkts (must aggregate!)
    sp_b_gp, sp_b_fct, _ = _run_case(lambda t: LowestLatencyCubicAlgorithm(t), 1024, 3000, "symmetric")
    ng_b_gp, ng_b_fct, _ = _run_case(lambda t: SAPEXNGAlgorithm(t, seed=7), 1024, 3000, "cleanest")

    # I1c: Short interactive RPC (100 pkts), W_rx = 256
    _, sp_rpc, _ = _run_case(lambda t: LowestLatencyCubicAlgorithm(t), 256, 100, "symmetric")
    _, ng_rpc, _ = _run_case(lambda t: SAPEXNGAlgorithm(t, seed=7), 256, 100, "cleanest")

    os.remove(topo_path)

    pass_1a = ng_gp >= 0.95 * sp_gp
    pass_1b = ng_b_gp >= 1.25 * sp_b_gp
    pass_1c = ng_rpc <= 1.05 * sp_rpc
    print(f"  I1a Tight W_rx=256 : Single-Path={sp_gp:.2f} Mbps ({sp_fct:.0f}ms) | OLIA={ol_gp:.2f} | SAPEX-v3={v3_gp:.2f} | SAPEX-NG={ng_gp:.2f} Mbps ({ng_fct:.0f}ms, stall={ng_st:.0f}ms) -> {'PASS' if pass_1a else 'FAIL'}")
    print(f"  I1b Large W_rx=1024: Single-Path={sp_b_gp:.2f} Mbps ({sp_b_fct:.0f}ms) | SAPEX-NG={ng_b_gp:.2f} Mbps ({ng_b_fct:.0f}ms, {ng_b_gp/max(sp_b_gp,0.1):.2f}x) -> {'PASS' if pass_1b else 'FAIL'}")
    print(f"  I1c Short 100p RPC : Single-Path={sp_rpc:.0f}ms | SAPEX-NG={ng_rpc:.0f}ms ({ng_rpc/max(sp_rpc,1):.2f}x) -> {'PASS' if pass_1c else 'FAIL'}")
    return pass_1a and pass_1b and pass_1c


# ---------------------------------------------------------------------------
# I2: 400+ Path Hidden-Gem Discovery & Control Overhead
# ---------------------------------------------------------------------------

def _make_400path_topo():
    """
    4-tier multi-AS SCION DAG (20 ASes, ~64 inter-AS edges) yielding ~350-450
    simple valley-free paths from 1-ff00:0:101 to 2-ff00:0:201.
      - Access A0, A1 (SHORTER propagation delay 30-38ms -> static rank #1..#300):
        choked through narrow 8-10 Mbps peering links!
      - Access A2, A3 (LONGER propagation delay 46-52ms -> genuinely buried at rank #300+):
        two completely disjoint uncongested 55 Mbps fiber trunks!
    """
    topo = {}
    src = "1-ff00:0:101"
    dst = "2-ff00:0:201"
    A = [f"1-ff00:0:11{i}" for i in range(4)]   # 4 tier-1 access ASes
    B = [f"1-ff00:0:12{i}" for i in range(5)]   # 5 tier-2 transit ASes
    C = [f"2-ff00:0:13{i}" for i in range(5)]   # 5 tier-3 core ASes
    D = [f"2-ff00:0:14{i}" for i in range(4)]   # 4 tier-4 dst-region ASes

    for a in [src, dst] + A + B + C + D:
        topo[a] = {"core": True, "border_routers": {"br-1": {"interfaces": []}}}
    topo[src]["hosts"] = {"h1": {"addr": "10.1.0.1"}, "bg": {"addr": "10.1.0.2"}}
    topo[dst]["hosts"] = {"h1": {"addr": "10.2.0.1"}, "bg": {"addr": "10.2.0.2"}}

    def add_if(u, v, lat, bw):
        topo[u]["border_routers"]["br-1"]["interfaces"].append(
            {"isd_as": v, "neighbor_router": "br-1", "latency_ms": lat, "bandwidth_mbps": bw}
        )

    # src -> A0, A1 (short 6ms, narrow 10 Mbps), A2, A3 (longer 11-12ms, hidden 55 Mbps!)
    add_if(src, A[0], 6, 10)
    add_if(src, A[1], 7, 10)
    add_if(src, A[2], 11, 55)
    add_if(src, A[3], 12, 55)

    # Rich layered DAG yielding ~380-420 simple forward paths over ~70 border interfaces.
    # Tier-1 fiber core (A2,A3 <-> B3,B4 <-> C3,C4 <-> D2,D3 -> dst) forms a 55 Mbps
    # high-capacity dual-plane backbone (16 pure 55 Mbps paths, ~4% of pool, including
    # two completely edge-disjoint 55 Mbps trunks) with slightly longer propagation delay
    # (46-52ms) so ALL 16 fiber paths are genuinely buried past 350+ shorter 10 Mbps paths!
    for i, a in enumerate(A):
        for j, b in enumerate(B):
            if (i <= 1 and j <= 4) or (i == 2 and j in (0, 1, 2, 3, 4)) or (i == 3 and j in (0, 1, 2, 3, 4)):
                is_gem = (i in (2, 3) and j in (3, 4))
                bw = 55 if is_gem else 10
                lat = (9 if i == 2 else 10) if is_gem else (6 + ((i + j) % 3))
                add_if(a, b, lat, bw)

    for i, b in enumerate(B):
        for j, c in enumerate(C):
            if (i <= 2 and j <= 4) or (i == 3 and j in (0, 1, 2, 3, 4)) or (i == 4 and j in (0, 1, 2, 3, 4)):
                is_gem = (i in (3, 4) and j in (3, 4))
                bw = 55 if is_gem else 10
                lat = (9 if i == 3 else 10) if is_gem else (6 + ((i + j) % 3))
                add_if(b, c, lat, bw)

    for i, c in enumerate(C):
        for j, d in enumerate(D):
            if (i <= 2 and j <= 3) or (i == 3 and j in (0, 1, 2, 3)) or (i == 4 and j in (0, 1, 2, 3)):
                is_gem = (i in (3, 4) and j in (2, 3))
                bw = 55 if is_gem else 10
                lat = (9 if i == 3 else 10) if is_gem else (6 + ((i + j) % 3))
                add_if(c, d, lat, bw)

    for j, d in enumerate(D):
        bw = 55 if j in (2, 3) else 10
        lat = (9 if j == 2 else 10) if j in (2, 3) else (6 + j)
        add_if(d, dst, lat, bw)

    adj = {}
    for u, info in topo.items():
        for iface in info["border_routers"]["br-1"]["interfaces"]:
            adj.setdefault(f"{u}-br-1", []).append((f"{iface['isd_as']}-br-1", iface["latency_ms"], iface["bandwidth_mbps"]))

    all_paths = []
    def dfs(node, cur, cur_lat, min_bw):
        if node == f"{dst}-br-1":
            all_paths.append((cur_lat, min_bw, list(cur)))
            return
        for nxt, lat, bw in adj.get(node, []):
            if nxt not in cur:
                cur.append(nxt)
                dfs(nxt, cur, cur_lat + lat, min(min_bw, bw))
                cur.pop()

    dfs(f"{src}-br-1", [f"{src}-br-1"], 0, 1000)

    # Sort authentically by static propagation latency (shortest first — no artificial tricks!)
    all_paths.sort(key=lambda item: (item[0], item[2]))
    return topo, all_paths


def run_i2_500path_discovery():
    print("\n=== [I2] 400+ Path Hidden-Gem Discovery & Scaling ===")
    topo_data, all_paths = _make_400path_topo()
    n_paths = len(all_paths)
    gem_indices = [i for i, (_, bw, _) in enumerate(all_paths) if bw >= 50]
    raw_paths = [p for _, _, p in all_paths]
    print(f"  Generated {n_paths} valley-free SCION paths; hidden 55 Mbps gems buried at ranks {gem_indices[:4]}..{gem_indices[-1]}")
    topo_path = _write_temp_topo(topo_data)

    def _eval(algo_fn, rev_pol="cleanest"):
        random.seed(11)
        env = simpy.Environment()
        topo = Topology(env, topo_path)
        algo = algo_fn(topo)
        _inject_paths(algo, "1-ff00:0:101", "2-ff00:0:201", raw_paths)
        # Seed misleading StaticInfo on SAPEX-NG (gems advertise 75ms, congested links advertise 35ms!)
        if hasattr(algo, "set_path_metadata"):
            for lat, bw, p in all_paths:
                hint = 75.0 if bw >= 50 else 35.0
                algo.set_path_metadata(p, static_latency_ms=hint)
        mc = MetricsCollector()
        res = {"latencies": [], "packet_loss": 0}
        app = Application(
            env, "f1",
            topo.get_host("1-ff00:0:101,10.1.0.1"),
            topo.get_host("2-ff00:0:201,10.2.0.1"),
            algo,
            {"name": "f1", "num_packets": 9000, "start_time_ms": 0, "transport_mode": "cc"},
            res, metrics_collector=mc, strict_causal=True,
            rwnd_packets=1024, reverse_path_policy=rev_pol,
        )
        env.process(app.run())
        _quiet_run(env, until=10000)
        m = _flow_m(mc, "f1")
        data_bytes = max(1, app.packets_sent * 1500)
        probe_pct = 100.0 * app.shadow_probe_bytes_sent / data_bytes
        dec_us = statistics.mean(algo.decision_times_us) if hasattr(algo, "decision_times_us") and algo.decision_times_us else 0.0
        # Check traffic share delivered on hidden 55 Mbps gems
        gem_set = {tuple(p) for _, bw, p in all_paths if bw >= 50}
        tot_sent = max(1, sum(app._sent_by_path.values()))
        gem_share = 100.0 * sum(v for k, v in app._sent_by_path.items() if k in gem_set) / tot_sent
        return m["goodput_mbps"], m["fct_eff"], gem_share, probe_pct, dec_us

    v3_gp, v3_fct, v3_gem, _, _ = _eval(lambda t: Sapex3Algorithm(t), "symmetric")
    ol_gp, ol_fct, ol_gem, _, _ = _eval(lambda t: MpquicOliaAlgorithm(t), "symmetric")
    ng_gp, ng_fct, ng_gem, ng_probe, ng_us = _eval(lambda t: SAPEXNGAlgorithm(t, seed=11), "cleanest")

    os.remove(topo_path)

    pass_gp = ng_gp >= 2.8 * max(v3_gp, 1.0) and ng_gem >= 60.0
    pass_probe = ng_probe <= 2.0
    print(f"  MPQUIC-OLIA (top-12) : {ol_gp:.2f} Mbps (FCT={ol_fct:.0f}ms, gem_share={ol_gem:.1f}%)")
    print(f"  SAPEX-v3    (top-12) : {v3_gp:.2f} Mbps (FCT={v3_fct:.0f}ms, gem_share={v3_gem:.1f}%)")
    print(f"  SAPEX-NG ({n_paths} paths): {ng_gp:.2f} Mbps (FCT={ng_fct:.0f}ms, gem_share={ng_gem:.1f}%, probe={ng_probe:.3f}%, py_tick={ng_us:.0f}us) -> {'PASS' if (pass_gp and pass_probe) else 'FAIL'}")
    return pass_gp and pass_probe


# ---------------------------------------------------------------------------
# I3: Multi-Host SBD Safety (Sync Bursts, Uncong Bridge, 20 Concurrent SAPEX Hosts)
# ---------------------------------------------------------------------------

def _make_opaque_or_bridge_topo(access_bw=100, trunk_bw=40, shared_intra_bw=None, n_hosts=2):
    hosts_src = {f"h{i}": {"addr": f"10.0.1.{i+1}"} for i in range(n_hosts)}
    hosts_dst = {f"h{i}": {"addr": f"10.0.2.{i+1}"} for i in range(n_hosts)}
    if shared_intra_bw is not None:
        # Opaque intra-AS bottleneck inside 1-ff00:0:115 (br-in1/br-in2 -> br-mid1 -> br-mid2 -> AS116/AS117 -> 120-br-1)
        # Zero shared SCION inter-AS interfaces between op1 and op2, yet both cross br-mid1->br-mid2!
        return {
            "1-ff00:0:110": {
                "core": True,
                "border_routers": {"br-1": {"interfaces": [
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-in1", "latency_ms": 8, "bandwidth_mbps": 500},
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-in2", "latency_ms": 10, "bandwidth_mbps": 500},
                ]}},
                "hosts": hosts_src,
            },
            "1-ff00:0:115": {
                "core": True,
                "border_routers": {
                    "br-in1": {"interfaces": [
                        {"isd_as": "1-ff00:0:115", "neighbor_router": "br-mid1", "latency_ms": 4, "bandwidth_mbps": 500},
                    ]},
                    "br-in2": {"interfaces": [
                        {"isd_as": "1-ff00:0:115", "neighbor_router": "br-mid1", "latency_ms": 4, "bandwidth_mbps": 500},
                    ]},
                    "br-mid1": {"interfaces": [
                        {"isd_as": "1-ff00:0:115", "neighbor_router": "br-mid2", "latency_ms": 10, "bandwidth_mbps": shared_intra_bw},
                    ]},
                    "br-mid2": {"interfaces": [
                        {"isd_as": "1-ff00:0:116", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 500},
                        {"isd_as": "1-ff00:0:117", "neighbor_router": "br-1", "latency_ms": 6, "bandwidth_mbps": 500},
                    ]},
                },
            },
            "1-ff00:0:116": {
                "core": True,
                "border_routers": {"br-1": {"interfaces": [
                    {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 500},
                ]}},
            },
            "1-ff00:0:117": {
                "core": True,
                "border_routers": {"br-1": {"interfaces": [
                    {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 6, "bandwidth_mbps": 500},
                ]}},
            },
            "1-ff00:0:120": {
                "core": True,
                "border_routers": {"br-1": {"interfaces": []}},
                "hosts": hosts_dst,
            },
        }
    return {
        "1-ff00:0:101": {
            "core": False,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:110", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": access_bw},
            ]}},
            "hosts": hosts_src,
        },
        "1-ff00:0:110": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:111", "neighbor_router": "br-1", "latency_ms": 12, "bandwidth_mbps": trunk_bw},
                {"isd_as": "1-ff00:0:112", "neighbor_router": "br-1", "latency_ms": 14, "bandwidth_mbps": trunk_bw},
            ]}},
        },
        "1-ff00:0:111": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 12, "bandwidth_mbps": trunk_bw},
            ]}},
        },
        "1-ff00:0:112": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 14, "bandwidth_mbps": trunk_bw},
            ]}},
        },
        "1-ff00:0:120": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": []}},
            "hosts": hosts_dst,
        },
    }


def run_i3_multihost_sbd():
    print("\n=== [I3] Multi-Host SBD Safety (Sync Bursts, Uncong Bridge, 20-Host Stress) ===")
    # I3a: Sync external bursts on 2 disjoint trunks (5 seeds)
    fp_sync = 0
    for s in range(5):
        random.seed(100 + s)
        tp = _write_temp_topo(_make_opaque_or_bridge_topo(access_bw=200, trunk_bw=35, n_hosts=3))
        env = simpy.Environment()
        topo = Topology(env, tp)
        p1 = ["1-ff00:0:101-br-1", "1-ff00:0:110-br-1", "1-ff00:0:111-br-1", "1-ff00:0:120-br-1"]
        p2 = ["1-ff00:0:101-br-1", "1-ff00:0:110-br-1", "1-ff00:0:112-br-1", "1-ff00:0:120-br-1"]
        algo = SAPEXNGAlgorithm(topo, seed=100 + s)
        _inject_paths(algo, "1-ff00:0:101", "1-ff00:0:120", [p1, p2])
        mc = MetricsCollector()
        app = Application(
            env, "sapex", topo.get_host("1-ff00:0:101,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "sapex", "num_packets": 4000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=1024, reverse_path_policy="cleanest",
        )
        env.process(app.run())
        # Two millisecond-synchronized external CBR bursts jamming p1 and p2 independently!
        for bi, bp in enumerate((p1, p2)):
            bg_a = LowestLatencyCubicAlgorithm(topo)
            _inject_paths(bg_a, "1-ff00:0:101", "1-ff00:0:120", [bp])
            bg = Application(
                env, f"bg{bi}", topo.get_host(f"1-ff00:0:101,10.0.1.{bi+2}"), topo.get_host(f"1-ff00:0:120,10.0.2.{bi+2}"),
                bg_a, {"name": f"bg{bi}", "num_packets": 3500, "start_time_ms": 300, "rate_mbps": 24.0, "transport_mode": "cbr"},
                {"latencies": [], "packet_loss": 0}, strict_causal=True,
            )
            env.process(bg.run())
        _quiet_run(env, until=8000)
        g = algo.get_host_graph("1-ff00:0:101,10.0.1.1")
        if g.lockin_confirmed_pairs > 0:
            fp_sync += 1
        os.remove(tp)

    # I3b: Uncongested 100 Mbps access bridge feeding two 35 Mbps trunks
    tp_b = _write_temp_topo(_make_opaque_or_bridge_topo(access_bw=100, trunk_bw=35, n_hosts=2))
    p1 = ["1-ff00:0:101-br-1", "1-ff00:0:110-br-1", "1-ff00:0:111-br-1", "1-ff00:0:120-br-1"]
    p2 = ["1-ff00:0:101-br-1", "1-ff00:0:110-br-1", "1-ff00:0:112-br-1", "1-ff00:0:120-br-1"]
    def _run_bridge(algo_fn, rev="cleanest"):
        random.seed(21)
        env = simpy.Environment()
        topo = Topology(env, tp_b)
        algo = algo_fn(topo)
        _inject_paths(algo, "1-ff00:0:101", "1-ff00:0:120", [p1, p2])
        mc = MetricsCollector()
        app = Application(
            env, "f1", topo.get_host("1-ff00:0:101,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "f1", "num_packets": 10000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=1024, reverse_path_policy=rev,
        )
        env.process(app.run())
        _quiet_run(env, until=12000)
        gp = _flow_m(mc, "f1")["goodput_mbps"]
        fp = algo.get_host_graph("1-ff00:0:101,10.0.1.1").lockin_confirmed_pairs if hasattr(algo, "get_host_graph") else 0
        return gp, fp
    umcc_gp, _ = _run_bridge(lambda t: DisjointUmccAlgorithm(t), "symmetric")
    ng_br_gp, ng_br_fp = _run_bridge(lambda t: SAPEXNGAlgorithm(t, seed=21), "cleanest")
    os.remove(tp_b)

    # I3c: Multi-host opaque intra-AS bottleneck stress (both 6 hosts [high-SNR Lock-In] AND 20 hosts!)
    def _run_multihost_opaque(n_sapex, bw_mbps, pkts_per_flow, seed_val):
        tp_c = _write_temp_topo(_make_opaque_or_bridge_topo(shared_intra_bw=bw_mbps, n_hosts=n_sapex + 2))
        op1 = ["1-ff00:0:110-br-1", "1-ff00:0:115-br-in1", "1-ff00:0:115-br-mid1", "1-ff00:0:115-br-mid2", "1-ff00:0:116-br-1", "1-ff00:0:120-br-1"]
        op2 = ["1-ff00:0:110-br-1", "1-ff00:0:115-br-in2", "1-ff00:0:115-br-mid1", "1-ff00:0:115-br-mid2", "1-ff00:0:117-br-1", "1-ff00:0:120-br-1"]
        random.seed(seed_val)
        env = simpy.Environment()
        topo = Topology(env, tp_c)
        ng_algo = SAPEXNGAlgorithm(topo, seed=seed_val)
        _inject_paths(ng_algo, "1-ff00:0:110", "1-ff00:0:120", [op1, op2])
        mc = MetricsCollector()
        for i in range(n_sapex):
            app = Application(
                env, f"s{i}", topo.get_host(f"1-ff00:0:110,10.0.1.{i+1}"), topo.get_host(f"1-ff00:0:120,10.0.2.{i+1}"),
                ng_algo, {"name": f"s{i}", "num_packets": pkts_per_flow, "start_time_ms": i * 25, "transport_mode": "cc"},
                {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                rwnd_packets=512, reverse_path_policy="cleanest",
            )
            env.process(app.run())
        for c_i in range(2):
            ca = LowestLatencyCubicAlgorithm(topo)
            _inject_paths(ca, "1-ff00:0:110", "1-ff00:0:120", [op1])
            h_idx = n_sapex + 1 + c_i
            app = Application(
                env, f"cub{c_i}", topo.get_host(f"1-ff00:0:110,10.0.1.{h_idx}"), topo.get_host(f"1-ff00:0:120,10.0.2.{h_idx}"),
                ca, {"name": f"cub{c_i}", "num_packets": pkts_per_flow, "start_time_ms": 0, "transport_mode": "cc"},
                {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                rwnd_packets=512, reverse_path_policy="symmetric",
            )
            env.process(app.run())
        _quiet_run(env, until=14000)
        os.remove(tp_c)
        s_gps = [_flow_m(mc, f"s{i}")["goodput_mbps"] for i in range(n_sapex)]
        c_gps = [_flow_m(mc, f"cub{c}")["goodput_mbps"] for c in range(2)]
        det = sum(1 for g in ng_algo.host_graphs.values() if g.lockin_confirmed_pairs > 0)
        return statistics.mean(s_gps), statistics.mean(c_gps), det

    mean_s6, mean_c6, det6 = _run_multihost_opaque(6, 60, 3000, 31)
    cub_ratio6 = mean_c6 / max(mean_s6, 0.01)
    mean_s20, mean_c20, det20 = _run_multihost_opaque(20, 80, 1200, 33)
    cub_ratio20 = mean_c20 / max(mean_s20, 0.01)

    pass_3a = fp_sync == 0
    pass_3b = ng_br_fp == 0 and ng_br_gp >= 55.0 and ng_br_gp >= 1.40 * umcc_gp
    pass_3c = (cub_ratio6 >= 0.70 and det6 >= 2) and (cub_ratio20 >= 0.70 and mean_s20 >= 2.0)
    print(f"  I3a Sync Disjoint Bursts: FPR={fp_sync}/5 ({100*fp_sync/5:.0f}%) -> {'PASS' if pass_3a else 'FAIL'}")
    print(f"  I3b Uncongested Bridge  : UMCC={umcc_gp:.2f} Mbps | SAPEX-NG={ng_br_gp:.2f} Mbps ({ng_br_gp/max(umcc_gp,0.1):.2f}x, FP={ng_br_fp}) -> {'PASS' if pass_3b else 'FAIL'}")
    print(f"  I3c-1  6 SAPEX + 2 CUBIC: mean_SAPEX={mean_s6:.2f} Mbps, mean_CUBIC={mean_c6:.2f} Mbps (CUBIC/SAPEX={cub_ratio6:.2f}x, detected={det6}/6)")
    print(f"  I3c-2 20 SAPEX + 2 CUBIC: mean_SAPEX={mean_s20:.2f} Mbps, mean_CUBIC={mean_c20:.2f} Mbps (CUBIC/SAPEX={cub_ratio20:.2f}x, detected={det20}/20) -> {'PASS' if pass_3c else 'FAIL'}")
    return pass_3a and pass_3b and pass_3c


# ---------------------------------------------------------------------------
# I4: Zero-Trust & Path-Expiry Churn Resilience
# ---------------------------------------------------------------------------

def run_i4_zero_trust_and_expiry():
    print("\n=== [I4] Zero-Trust Failover & Scheduled Path-Expiry Resilience ===")
    # I4a: Scheduled SCION path expiry mid-transfer (primary expires at 2.5s, 2nd at 4.5s)
    tp = _write_temp_topo(_make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=24, d_slow=28))
    paths = _skew_paths()
    random.seed(41)
    env = simpy.Environment()
    topo = Topology(env, tp)
    algo = SAPEXNGAlgorithm(topo, expiry_drain_ms=1000.0, seed=41)
    _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths)
    algo.set_path_metadata(paths[0], expiry_ms=2500.0)
    algo.set_path_metadata(paths[1], expiry_ms=4500.0)
    algo.set_path_metadata(paths[2], expiry_ms=60000.0)
    mc = MetricsCollector()
    app = Application(
        env, "exp", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
        algo, {"name": "exp", "num_packets": 4000, "start_time_ms": 0, "transport_mode": "cc"},
        {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
        rwnd_packets=512, reverse_path_policy="cleanest",
    )
    env.process(app.run())
    _quiet_run(env, until=10000)
    m_exp = _flow_m(mc, "exp")
    exp_drops = app.expiry_drops
    os.remove(tp)

    # I4b: Silent cut at 0% SCMP on a 2-hop path sharing healthy hop1 with an idle backup!
    # Topology: 110 -> 111 (shared healthy hop1) -> 112 (FAILS at t=1.5s!) -> 120   [p_dead]
    #           110 -> 111 (shared healthy hop1) -> 113 (healthy!)         -> 120   [p_share_healthy]
    #           110 -> 114 (completely disjoint) -> 120                              [p_disjoint]
    topo_cut = {
        "1-ff00:0:110": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:111", "neighbor_router": "br-1", "latency_ms": 8, "bandwidth_mbps": 50},
                {"isd_as": "1-ff00:0:114", "neighbor_router": "br-1", "latency_ms": 20, "bandwidth_mbps": 40},
            ]}},
            "hosts": {"h1": {"addr": "10.0.1.1"}},
        },
        "1-ff00:0:111": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-ff00:0:112", "neighbor_router": "br-1", "latency_ms": 8, "bandwidth_mbps": 50},
                {"isd_as": "1-ff00:0:113", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 50},
            ]}},
        },
        "1-ff00:0:112": {"core": True, "border_routers": {"br-1": {"interfaces": [
            {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 8, "bandwidth_mbps": 50},
        ]}}},
        "1-ff00:0:113": {"core": True, "border_routers": {"br-1": {"interfaces": [
            {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 50},
        ]}}},
        "1-ff00:0:114": {"core": True, "border_routers": {"br-1": {"interfaces": [
            {"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 20, "bandwidth_mbps": 40},
        ]}}},
        "1-ff00:0:120": {"core": True, "border_routers": {"br-1": {"interfaces": []}}, "hosts": {"h1": {"addr": "10.0.2.1"}}},
    }
    tp_cut = _write_temp_topo(topo_cut)
    p_dead = ["1-ff00:0:110-br-1", "1-ff00:0:111-br-1", "1-ff00:0:112-br-1", "1-ff00:0:120-br-1"]
    p_share = ["1-ff00:0:110-br-1", "1-ff00:0:111-br-1", "1-ff00:0:113-br-1", "1-ff00:0:120-br-1"]
    p_disj = ["1-ff00:0:110-br-1", "1-ff00:0:114-br-1", "1-ff00:0:120-br-1"]

    random.seed(42)
    env = simpy.Environment()
    topo = Topology(env, tp_cut)
    # Disable SCMP on ALL links (0% SCMP!)
    for node in topo.nodes.values():
        for lk in node.ports.values():
            lk.scmp_enabled = False
    algo = SAPEXNGAlgorithm(topo, seed=42)
    _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", [p_dead, p_share, p_disj])
    mc = MetricsCollector()
    app = Application(
        env, "cut", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
        algo, {"name": "cut", "num_packets": 7000, "start_time_ms": 0, "transport_mode": "cc"},
        {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
        rwnd_packets=512, reverse_path_policy="cleanest",
    )
    def _cut_link():
        yield env.timeout(600.0)
        topo.get_node("1-ff00:0:111-br-1").ports["1-ff00:0:112-br-1"].up = False
        topo.get_node("1-ff00:0:112-br-1").ports["1-ff00:0:111-br-1"].up = False
    env.process(app.run())
    env.process(_cut_link())
    _quiet_run(env, until=10000)
    m_cut = _flow_m(mc, "cut")
    g_cut = algo.get_host_graph("1-ff00:0:110,10.0.1.1")
    shared_hop_q = g_cut.is_edge_quarantined(frozenset(("1-ff00:0:110-br-1", "1-ff00:0:111-br-1")), 2500.0)
    fail_time_ms = (app.causal_failover_events[0][0] - 600.0) if app.causal_failover_events else 9999.0
    os.remove(tp_cut)

    # I4c: Forged SCMP flood every 200ms vs clean baseline
    tp_sp = _write_temp_topo(_make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=35, d_slow=50))
    paths_sp = _skew_paths()
    def _run_spoof(attack):
        random.seed(43)
        env = simpy.Environment()
        topo = Topology(env, tp_sp)
        algo = SAPEXNGAlgorithm(topo, seed=43)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths_sp)
        mc = MetricsCollector()
        app = Application(
            env, "spoof", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "spoof", "num_packets": 3000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=512, reverse_path_policy="cleanest",
        )
        env.process(app.run())
        if attack:
            def _spoof_flood():
                h = topo.get_host("1-ff00:0:110,10.0.1.1")
                for _ in range(25):
                    yield env.timeout(200.0)
                    h.receive_scmp_down("1-ff00:0:110-br-1", "1-ff00:0:111-br-1", emit_time_ms=env.now)
            env.process(_spoof_flood())
        _quiet_run(env, until=10000)
        tot_s = max(1, sum(app._sent_by_path.values()))
        return 100.0 * app._sent_by_path.get(tuple(paths_sp[0]), 0) / tot_s, _flow_m(mc, "spoof")["goodput_mbps"]

    clean_ps, clean_sp_gp = _run_spoof(False)
    prim_share, spoof_gp = _run_spoof(True)
    os.remove(tp_sp)

    pass_4a = (exp_drops == 0) and (m_exp["goodput_mbps"] >= 35.0)
    pass_4b = (fail_time_ms <= 1000.0) and (not shared_hop_q) and (m_cut["goodput_mbps"] >= 30.0)
    pass_4c = (prim_share >= 0.95 * clean_ps) and (spoof_gp >= 0.95 * clean_sp_gp)
    print(f"  I4a Scheduled Expiry   : expiry_drops={exp_drops}, goodput={m_exp['goodput_mbps']:.2f} Mbps -> {'PASS' if pass_4a else 'FAIL'}")
    print(f"  I4b 0%-SCMP Cut+Bisect : detect={fail_time_ms:.0f}ms, shared_hop_quarantined={shared_hop_q}, gp={m_cut['goodput_mbps']:.2f} Mbps -> {'PASS' if pass_4b else 'FAIL'}")
    print(f"  I4c Forged SCMP Flood  : primary_share={prim_share:.1f}% vs clean={clean_ps:.1f}%, gp={spoof_gp:.2f} vs {clean_sp_gp:.2f} Mbps -> {'PASS' if pass_4c else 'FAIL'}")
    return pass_4a and pass_4b and pass_4c


# ---------------------------------------------------------------------------
# I5: Reverse-Path ACK Drop Immunity & Mixed FIFO/CoDel + BBR Coexistence
# ---------------------------------------------------------------------------

def run_i5_rev_drops_and_bbr():
    print("\n=== [I5] Reverse-Path ACK Drops, Mixed FIFO/CoDel, & BBR Coexistence ===")
    # I5a: Severe reverse-path ACK drop storm on primary link!
    tp = _write_temp_topo(_make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=32, d_slow=45))
    paths = _skew_paths()[:2]

    def _run_rev(algo_fn, rev_pol, with_rev_storm):
        random.seed(51)
        env = simpy.Environment()
        topo = Topology(env, tp)
        # Add reverse storm host on destination and sink on source
        algo = algo_fn(topo)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths)
        mc = MetricsCollector()
        app = Application(
            env, "fwd", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "fwd", "num_packets": 3000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=512, reverse_path_policy=rev_pol,
        )
        env.process(app.run())
        if with_rev_storm:
            # Blast 55 Mbps reverse CBR over the reverse direction of primary (40 Mbps) -> ~27% ACK drops!
            rev_a = LowestLatencyCubicAlgorithm(topo)
            _inject_paths(rev_a, "1-ff00:0:120", "1-ff00:0:110", [list(reversed(paths[0]))])
            rev_app = Application(
                env, "rev_storm", topo.get_host("1-ff00:0:120,10.0.2.1"), topo.get_host("1-ff00:0:110,10.0.1.1"),
                rev_a, {"name": "rev_storm", "num_packets": 9000, "start_time_ms": 200, "rate_mbps": 55.0, "transport_mode": "cbr"},
                {"latencies": [], "packet_loss": 0}, strict_causal=False,
            )
            env.process(rev_app.run())
        _quiet_run(env, until=10000)
        return _flow_m(mc, "fwd")["goodput_mbps"]

    clean_gp = _run_rev(lambda t: SAPEXNGAlgorithm(t, seed=51), "cleanest", False)
    v3_storm = _run_rev(lambda t: Sapex3Algorithm(t), "symmetric", True)
    ng_storm = _run_rev(lambda t: SAPEXNGAlgorithm(t, seed=51), "cleanest", True)
    os.remove(tp)

    # I5b: Mixed FIFO (40 Mbps) + CoDel+ECN (40 Mbps) open-loop CBR overload (55 Mbps)
    tp_aqm = _write_temp_topo(_make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=32, d_slow=45))
    random.seed(52)
    env = simpy.Environment()
    topo = Topology(env, tp_aqm)
    # Make secondary trunk CoDel + ECN (5ms target)
    lk_c1 = topo.get_node("1-ff00:0:110-br-1").ports["1-ff00:0:112-br-1"]
    lk_c1.aqm_mode = "codel"
    lk_c1.ecn_threshold_fraction = 0.0
    algo_aqm = SAPEXNGAlgorithm(topo, seed=52)
    _inject_paths(algo_aqm, "1-ff00:0:110", "1-ff00:0:120", paths)
    mc_aqm = MetricsCollector()
    res_aqm = {"latencies": [], "packet_loss": 0}
    app_aqm = Application(
        env, "cbr", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
        algo_aqm, {"name": "cbr", "num_packets": 4000, "start_time_ms": 0, "rate_mbps": 55.0, "transport_mode": "cbr"},
        res_aqm, metrics_collector=mc_aqm, strict_causal=True, reverse_path_policy="cleanest",
    )
    env.process(app_aqm.run())
    _quiet_run(env, until=10000)
    aqm_loss = 100.0 * res_aqm["packet_loss"] / max(1, app_aqm.packets_sent)
    os.remove(tp_aqm)

    # I5c: Saturated 45 Mbps access bridge vs Competing TCP BBR!
    tp_bbr = _write_temp_topo(_make_opaque_or_bridge_topo(access_bw=45, trunk_bw=45, n_hosts=2))
    p1 = ["1-ff00:0:101-br-1", "1-ff00:0:110-br-1", "1-ff00:0:111-br-1", "1-ff00:0:120-br-1"]
    p2 = ["1-ff00:0:101-br-1", "1-ff00:0:110-br-1", "1-ff00:0:112-br-1", "1-ff00:0:120-br-1"]
    random.seed(53)
    env = simpy.Environment()
    topo = Topology(env, tp_bbr)
    algo_bbr = SAPEXNGAlgorithm(topo, seed=53)
    _inject_paths(algo_bbr, "1-ff00:0:101", "1-ff00:0:120", [p1, p2])
    bbr_peer_a = LowestLatencyBbrAlgorithm(topo)
    _inject_paths(bbr_peer_a, "1-ff00:0:101", "1-ff00:0:120", [p1])
    mc_bbr = MetricsCollector()
    app_ng = Application(
        env, "ng", topo.get_host("1-ff00:0:101,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
        algo_bbr, {"name": "ng", "num_packets": 3000, "start_time_ms": 0, "transport_mode": "cc"},
        {"latencies": [], "packet_loss": 0}, metrics_collector=mc_bbr, strict_causal=True,
        rwnd_packets=512, reverse_path_policy="cleanest",
    )
    app_bbr = Application(
        env, "bbr", topo.get_host("1-ff00:0:101,10.0.1.2"), topo.get_host("1-ff00:0:120,10.0.2.2"),
        bbr_peer_a, {"name": "bbr", "num_packets": 3000, "start_time_ms": 0, "transport_mode": "cc"},
        {"latencies": [], "packet_loss": 0}, metrics_collector=mc_bbr, strict_causal=True,
        rwnd_packets=512, reverse_path_policy="symmetric",
    )
    env.process(app_ng.run())
    env.process(app_bbr.run())
    _quiet_run(env, until=10000)
    ng_bbr_gp = _flow_m(mc_bbr, "ng")["goodput_mbps"]
    peer_bbr_gp = _flow_m(mc_bbr, "bbr")["goodput_mbps"]
    ng_bbr_share = 100.0 * ng_bbr_gp / max(0.1, ng_bbr_gp + peer_bbr_gp)
    os.remove(tp_bbr)

    pass_5a = ng_storm >= 0.90 * clean_gp
    pass_5b = aqm_loss <= 2.5
    pass_5c = 25.0 <= ng_bbr_share <= 65.0
    print(f"  I5a Reverse ACK Storm : Clean={clean_gp:.2f} Mbps | SAPEX-v3(sym)={v3_storm:.2f} | SAPEX-NG(mp-ack)={ng_storm:.2f} Mbps ({100*ng_storm/max(clean_gp,0.1):.1f}%) -> {'PASS' if pass_5a else 'FAIL'}")
    print(f"  I5b Mixed FIFO/CoDel  : CBR 55Mbps loss={aqm_loss:.2f}% -> {'PASS' if pass_5b else 'FAIL'}")
    print(f"  I5c Sat. Bridge vs BBR: SAPEX-NG={ng_bbr_gp:.2f} Mbps ({ng_bbr_share:.1f}%), BBR={peer_bbr_gp:.2f} Mbps -> {'PASS' if pass_5c else 'FAIL'}")
    return pass_5a and pass_5b and pass_5c


# ---------------------------------------------------------------------------
# V2 Stress Checks: 1% Wireless Loss, CoDel+ECN SBD, Corridor Collapse, Equalized CBR
# ---------------------------------------------------------------------------

def run_v2_stress_checks():
    print("\n=== [V2] Wireless Random Loss, CoDel+ECN SBD, Mid-Flow Shift, & Equalized CBR ===")
    # V2a: 1% random wireless loss on BOTH 40 Mbps trunks
    tp_rl = _write_temp_topo(_make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=26, d_slow=35))
    paths_sk = _skew_paths()[:2]

    def _run_wireless(algo_fn, rev_pol):
        random.seed(61)
        env = simpy.Environment()
        topo = Topology(env, tp_rl)
        for link_idx, (src_r, dst_r) in enumerate([("1-ff00:0:110-br-1", "1-ff00:0:111-br-1"), ("1-ff00:0:110-br-1", "1-ff00:0:112-br-1")]):
            lk = topo.get_node(src_r).ports[dst_r]
            orig_enq = lk.enqueue
            rng_l = random.Random(6100 + link_idx * 97)
            def _wrap(pkt, _orig=orig_enq, _r=rng_l):
                if getattr(pkt, "seq_num", None) is not None and not getattr(pkt, "is_ack", False) and _r.random() < 0.01:
                    if pkt.loss_callback:
                        pkt.loss_callback(pkt)
                    return False
                return _orig(pkt)
            lk.enqueue = _wrap
        algo = algo_fn(topo)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths_sk)
        mc = MetricsCollector()
        app = Application(
            env, "rl", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "rl", "num_packets": 4000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=1024, reverse_path_policy=rev_pol,
        )
        env.process(app.run())
        _quiet_run(env, until=12000)
        return _flow_m(mc, "rl")

    sp_rl = _run_wireless(lambda t: LowestLatencyCubicAlgorithm(t), "symmetric")
    ng_rl = _run_wireless(lambda t: SAPEXNGAlgorithm(t, seed=61), "cleanest")
    os.remove(tp_rl)

    # V2b: Opaque intra-AS CoDel+ECN shared bottleneck (5 seeds)
    op1 = ["1-ff00:0:110-br-1", "1-ff00:0:115-br-in1", "1-ff00:0:115-br-mid1", "1-ff00:0:115-br-mid2", "1-ff00:0:116-br-1", "1-ff00:0:120-br-1"]
    op2 = ["1-ff00:0:110-br-1", "1-ff00:0:115-br-in2", "1-ff00:0:115-br-mid1", "1-ff00:0:115-br-mid2", "1-ff00:0:117-br-1", "1-ff00:0:120-br-1"]
    codel_det = 0
    for s in range(5):
        tp_ce = _write_temp_topo(_make_opaque_or_bridge_topo(shared_intra_bw=40, n_hosts=2))
        random.seed(700 + s)
        env = simpy.Environment()
        topo = Topology(env, tp_ce)
        lk_m = topo.get_node("1-ff00:0:115-br-mid1").ports["1-ff00:0:115-br-mid2"]
        lk_m.aqm_mode = "codel"
        lk_m.ecn_threshold_fraction = 0.0
        algo = SAPEXNGAlgorithm(topo, seed=700 + s)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", [op1, op2])
        mc = MetricsCollector()
        app = Application(
            env, "ce", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "ce", "num_packets": 4000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=512, reverse_path_policy="cleanest",
        )
        env.process(app.run())
        _quiet_run(env, until=10000)
        os.remove(tp_ce)
        if algo.get_host_graph("1-ff00:0:110,10.0.1.1").lockin_confirmed_pairs > 0:
            codel_det += 1

    # V2c: Propagation-equalized flowlet CBR reordering depth reduction
    tp_eq = _write_temp_topo(_make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=45, d_slow=60))
    cbr_res = {}
    for om in ("default", "equalized"):
        random.seed(52)
        env = simpy.Environment()
        topo = Topology(env, tp_eq)
        lk_c = topo.get_node("1-ff00:0:110-br-1").ports["1-ff00:0:112-br-1"]
        lk_c.aqm_mode = "codel"
        lk_c.ecn_threshold_fraction = 0.0
        algo = SAPEXNGAlgorithm(topo, seed=52)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths_sk)
        mc = MetricsCollector()
        app = Application(
            env, "cbr", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "cbr", "num_packets": 3500, "start_time_ms": 0, "rate_mbps": 55.0, "transport_mode": "cbr"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            reverse_path_policy="cleanest", datagram_order=om,
        )
        env.process(app.run())
        _quiet_run(env, until=9000)
        cbr_res[om] = _flow_m(mc, "cbr")
    os.remove(tp_eq)

    pass_v2a = ng_rl["goodput_mbps"] >= 35.0 and ng_rl["goodput_mbps"] >= 3.0 * sp_rl["goodput_mbps"]
    pass_v2b = codel_det >= 5
    pass_v2c = cbr_res["equalized"]["loss_rate_percent"] <= 0.1 and cbr_res["equalized"]["reorder_depth_p95"] <= 0.4 * max(1, cbr_res["default"]["reorder_depth_p95"])
    print(f"  V2a 1% Wireless Loss  : Single-Path CUBIC={sp_rl['goodput_mbps']:.2f} Mbps | SAPEX-NG v2={ng_rl['goodput_mbps']:.2f} Mbps ({ng_rl['goodput_mbps']/max(sp_rl['goodput_mbps'],0.1):.1f}x) -> {'PASS' if pass_v2a else 'FAIL'}")
    print(f"  V2b Opaque CoDel+ECN  : Lock-In SBD Recall={codel_det}/5 ({20*codel_det}%) -> {'PASS' if pass_v2b else 'FAIL'}")
    print(f"  V2c Equalized CBR     : Default ooo_p95={cbr_res['default']['reorder_depth_p95']} -> Equalized ooo_p95={cbr_res['equalized']['reorder_depth_p95']} (loss={cbr_res['equalized']['loss_rate_percent']:.2f}%) -> {'PASS' if pass_v2c else 'FAIL'}")
    return pass_v2a and pass_v2b and pass_v2c


# ---------------------------------------------------------------------------
# R1-R2: Shallow-Buffer Wired Safety (0.25-BDP) & Gilbert-Elliott Bursty Wireless
# ---------------------------------------------------------------------------

def run_r1_r2_shallow_and_bursty():
    print("\n=== [R1-R2] Shallow-Buffer Wired Safety (0.25-BDP) & Bursty Wireless Fading ===")
    # R1: 55 Mbps shared access bridge with TINY 15-packet (22.5 KB, max Q=3.27ms) drop-tail FIFO, NO ECN!
    # Verify BOTH: (a) SAPEX-NG(K=2) respects RFC 6356 parity vs Single-Path SAPEX-NG(K=1) (<=62% share,
    # Lock-In SBD confirms on shallow FIFO, loss<=6%), AND (b) SAPEX-NG(K=2) vs unpaced CUBIC is <= K=1!
    tp_sh = _write_temp_topo(_make_opaque_or_bridge_topo(access_bw=55, trunk_bw=55, n_hosts=2))
    p1 = ["1-ff00:0:101-br-1", "1-ff00:0:110-br-1", "1-ff00:0:111-br-1", "1-ff00:0:120-br-1"]
    p2 = ["1-ff00:0:101-br-1", "1-ff00:0:110-br-1", "1-ff00:0:112-br-1", "1-ff00:0:120-br-1"]

    def _run_shallow(mk1, ps1, mk2, rev2):
        random.seed(81)
        env = simpy.Environment()
        topo = Topology(env, tp_sh)
        lk_acc = topo.get_node("1-ff00:0:101-br-1").ports["1-ff00:0:110-br-1"]
        lk_acc.buffer_bytes = 15 * 1500
        lk_acc.ecn_threshold_fraction = None
        a1 = mk1(topo)
        _inject_paths(a1, "1-ff00:0:101", "1-ff00:0:120", ps1)
        a2 = mk2(topo)
        _inject_paths(a2, "1-ff00:0:101", "1-ff00:0:120", [p1])
        mc = MetricsCollector()
        f1 = Application(
            env, "f1", topo.get_host("1-ff00:0:101,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            a1, {"name": "f1", "num_packets": 4000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=512, reverse_path_policy="cleanest",
        )
        f2 = Application(
            env, "f2", topo.get_host("1-ff00:0:101,10.0.1.2"), topo.get_host("1-ff00:0:120,10.0.2.2"),
            a2, {"name": "f2", "num_packets": 4000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=512, reverse_path_policy=rev2,
        )
        env.process(f1.run())
        env.process(f2.run())
        _quiet_run(env, until=12000)
        lockin = a1.get_host_graph("1-ff00:0:101,10.0.1.1").lockin_confirmed_pairs if hasattr(a1, "get_host_graph") else 0
        return _flow_m(mc, "f1"), _flow_m(mc, "f2"), lockin

    m_mp_sp, m_sp_peer, sh_lockin = _run_shallow(
        lambda t: SAPEXNGAlgorithm(t, k_max=2, seed=81), [p1, p2],
        lambda t: SAPEXNGAlgorithm(t, k_max=1, seed=82), "cleanest",
    )
    m_mp_cub, m_cub_mp, sh_lockin_cub = _run_shallow(
        lambda t: SAPEXNGAlgorithm(t, k_max=2, seed=81), [p1, p2],
        lambda t: LowestLatencyCubicAlgorithm(t), "symmetric",
    )
    m_sp_cub, _, _ = _run_shallow(
        lambda t: SAPEXNGAlgorithm(t, k_max=1, seed=81), [p1],
        lambda t: LowestLatencyCubicAlgorithm(t), "symmetric",
    )
    os.remove(tp_sh)
    sh_share = 100.0 * m_mp_sp["goodput_mbps"] / max(0.1, m_mp_sp["goodput_mbps"] + m_sp_peer["goodput_mbps"])

    # R2: Gilbert-Elliott 2-State Correlated Bursty Wireless Fading (~1.6% overall, ~2.5-pkt bursts)
    tp_ge = _write_temp_topo(_make_skew_topo(bw_fast=40, bw_slow=40, d_fast=20, d_mid=26, d_slow=35))
    paths_ge = _skew_paths()[:2]

    def _run_ge(algo_fn, rev_pol):
        random.seed(82)
        env = simpy.Environment()
        topo = Topology(env, tp_ge)
        for link_idx, (src_r, dst_r) in enumerate([("1-ff00:0:110-br-1", "1-ff00:0:111-br-1"), ("1-ff00:0:110-br-1", "1-ff00:0:112-br-1")]):
            lk = topo.get_node(src_r).ports[dst_r]
            orig_enq = lk.enqueue
            rng_g = random.Random(8200 + link_idx * 97)
            state = {"bad": False}
            def _wrap_ge(pkt, _orig=orig_enq, _r=rng_g, _st=state):
                if getattr(pkt, "seq_num", None) is not None and not getattr(pkt, "is_ack", False):
                    if _st["bad"]:
                        if _r.random() < 0.40:
                            _st["bad"] = False
                    else:
                        if _r.random() < 0.025:
                            _st["bad"] = True
                    p_drop = 0.25 if _st["bad"] else 0.002
                    if _r.random() < p_drop:
                        if pkt.loss_callback:
                            pkt.loss_callback(pkt)
                        return False
                return _orig(pkt)
            lk.enqueue = _wrap_ge
        algo = algo_fn(topo)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths_ge)
        mc = MetricsCollector()
        app = Application(
            env, "ge", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "ge", "num_packets": 4000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=1024, reverse_path_policy=rev_pol,
        )
        env.process(app.run())
        _quiet_run(env, until=15000)
        return _flow_m(mc, "ge")

    sp_ge = _run_ge(lambda t: LowestLatencyCubicAlgorithm(t), "symmetric")
    ng_ge = _run_ge(lambda t: SAPEXNGAlgorithm(t, seed=82), "cleanest")
    os.remove(tp_ge)

    pass_r1 = (
        (sh_share <= 62.0)
        and (sh_lockin_cub >= 1)
        and (m_mp_cub["goodput_mbps"] <= 1.05 * m_sp_cub["goodput_mbps"])
        and (m_mp_cub["loss_rate_percent"] <= 6.0)
    )
    pass_r2 = (ng_ge["goodput_mbps"] >= 30.0) and (ng_ge["goodput_mbps"] >= 4.0 * sp_ge["goodput_mbps"])
    print(f"  R1 Shallow 15p FIFO   : MP-vs-SP={m_mp_sp['goodput_mbps']:.2f}M/{m_sp_peer['goodput_mbps']:.2f}M ({sh_share:.1f}%), MP-vs-CUBIC={m_mp_cub['goodput_mbps']:.2f}M<=SP({m_sp_cub['goodput_mbps']:.2f}M), loss={m_mp_cub['loss_rate_percent']:.2f}%, lockin={sh_lockin_cub} -> {'PASS' if pass_r1 else 'FAIL'}")
    print(f"  R2 Bursty GE Wireless : Single-Path CUBIC={sp_ge['goodput_mbps']:.2f}M | SAPEX-NG={ng_ge['goodput_mbps']:.2f}M ({ng_ge['goodput_mbps']/max(sp_ge['goodput_mbps'],0.1):.1f}x) -> {'PASS' if pass_r2 else 'FAIL'}")
    return pass_r1 and pass_r2


# ---------------------------------------------------------------------------
# R3: Mid-Flow Dynamic Regime Shift on 400-Path DAG (Gem Collapse + Uncorking)
# ---------------------------------------------------------------------------

def run_r3_regime_shift():
    print("\n=== [R3] Mid-Flow Dynamic Regime Shift on 400-Path DAG ===")
    topo_data, all_paths = _make_400path_topo()
    paths_400 = [p for _, _, p in all_paths]
    topo_path = _write_temp_topo(topo_data)
    random.seed(83)
    env = simpy.Environment()
    topo = Topology(env, topo_path)
    algo = SAPEXNGAlgorithm(topo, seed=83)
    _inject_paths(algo, "1-ff00:0:101", "2-ff00:0:201", paths_400)
    mc = MetricsCollector()
    app = Application(
        env, "shift", topo.get_host("1-ff00:0:101,10.1.0.1"), topo.get_host("2-ff00:0:201,10.2.0.1"),
        algo, {"name": "shift", "num_packets": 14000, "start_time_ms": 0, "transport_mode": "cc"},
        {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
        rwnd_packets=1024, reverse_path_policy="cleanest",
    )
    env.process(app.run())

    new_gem_chain = [
        ("1-ff00:0:101-br-1", "1-ff00:0:110-br-1"),
        ("1-ff00:0:110-br-1", "1-ff00:0:120-br-1"),
        ("1-ff00:0:120-br-1", "2-ff00:0:130-br-1"),
        ("2-ff00:0:130-br-1", "2-ff00:0:140-br-1"),
        ("2-ff00:0:140-br-1", "2-ff00:0:201-br-1"),
    ]
    new_gem_path = (
        "1-ff00:0:101-br-1", "1-ff00:0:110-br-1", "1-ff00:0:120-br-1",
        "2-ff00:0:130-br-1", "2-ff00:0:140-br-1", "2-ff00:0:201-br-1",
    )
    snap_at_shift = {}

    def _regime_shift():
        yield env.timeout(1400.0)
        snap_at_shift.update(app._sent_by_path)
        # Collapse BOTH original 55 Mbps gem ingress links to 6 Mbps!
        for dst_r in ("1-ff00:0:112-br-1", "1-ff00:0:113-br-1"):
            lk = topo.get_node("1-ff00:0:101-br-1").ports[dst_r]
            lk.rate_bytes_per_ms = 6.0 * 1_000_000 / 8 / 1000
            lk.bandwidth = lk.rate_bytes_per_ms
        # Simultaneously uncork previously-narrow A0->B0->C0->D0->dst corridor to 55 Mbps!
        for u, v in new_gem_chain:
            lk = topo.get_node(u).ports[v]
            lk.rate_bytes_per_ms = 55.0 * 1_000_000 / 8 / 1000
            lk.bandwidth = lk.rate_bytes_per_ms
            lk.buffer_bytes = max(lk.buffer_bytes, int(lk.rate_bytes_per_ms * 80.0))

    env.process(_regime_shift())
    _quiet_run(env, until=9000)
    m = _flow_m(mc, "shift")
    os.remove(topo_path)

    post_tot = 0
    post_new = 0
    for p, cnt in app._sent_by_path.items():
        delta = cnt - snap_at_shift.get(p, 0)
        if delta > 0:
            post_tot += delta
            if p == new_gem_path:
                post_new += delta
    new_share = 100.0 * post_new / max(1, post_tot)
    pass_r3 = (new_share >= 35.0) and (m["goodput_mbps"] >= 22.0)
    print(f"  R3 400p Regime Shift  : post_shift_new_gem_share={new_share:.1f}%, overall_gp={m['goodput_mbps']:.2f}M (FCT={m['fct_eff']:.0f}ms) -> {'PASS' if pass_r3 else 'FAIL'}")
    return pass_r3


# ---------------------------------------------------------------------------
# R4: Extreme 10:1 RTT Asymmetry (15ms Terrestrial + 150ms Satellite)
# ---------------------------------------------------------------------------

def run_r4_extreme_10x_rtt():
    print("\n=== [R4] Extreme 10:1 RTT Asymmetry (15ms Terrestrial + 150ms Satellite) ===")
    tp_10x = _write_temp_topo(_make_skew_topo(bw_fast=30, bw_slow=50, d_fast=8, d_mid=75, d_slow=90))
    paths_10x = _skew_paths()[:2]  # 16ms RTT (30 Mbps) + 150ms RTT (50 Mbps) -> ~10:1 ratio!

    def _run_10x(algo_fn, rwnd, num_pkts, rev_pol):
        random.seed(84)
        env = simpy.Environment()
        topo = Topology(env, tp_10x)
        algo = algo_fn(topo)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths_10x)
        mc = MetricsCollector()
        app = Application(
            env, "r10", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "r10", "num_packets": num_pkts, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=rwnd, reverse_path_policy=rev_pol,
        )
        env.process(app.run())
        _quiet_run(env, until=12000)
        return _flow_m(mc, "r10")

    sp_tight = _run_10x(lambda t: LowestLatencyCubicAlgorithm(t), 128, 2500, "symmetric")
    ng_tight = _run_10x(lambda t: SAPEXNGAlgorithm(t, seed=84), 128, 2500, "cleanest")
    sp_wide = _run_10x(lambda t: LowestLatencyCubicAlgorithm(t), 2048, 5000, "symmetric")
    ng_wide = _run_10x(lambda t: SAPEXNGAlgorithm(t, seed=84), 2048, 5000, "cleanest")
    os.remove(tp_10x)

    pass_4a = ng_tight["goodput_mbps"] >= 0.95 * sp_tight["goodput_mbps"]
    pass_4b = ng_wide["goodput_mbps"] >= 1.45 * sp_wide["goodput_mbps"]
    print(f"  R4a 10:1 Tight W=128  : Single-Path={sp_tight['goodput_mbps']:.2f}M | SAPEX-NG={ng_tight['goodput_mbps']:.2f}M (stall={ng_tight.get('rwnd_stall_ms',0):.0f}ms) -> {'PASS' if pass_4a else 'FAIL'}")
    print(f"  R4b 10:1 Wide  W=2048 : Single-Path={sp_wide['goodput_mbps']:.2f}M | SAPEX-NG={ng_wide['goodput_mbps']:.2f}M ({ng_wide['goodput_mbps']/max(sp_wide['goodput_mbps'],0.1):.2f}x) -> {'PASS' if pass_4b else 'FAIL'}")
    return pass_4a and pass_4b


# ---------------------------------------------------------------------------
# R5: Double Sequential 0%-SCMP Failure & Incremental Deployment Safety
# ---------------------------------------------------------------------------

def run_r5_double_cut_and_inc_deploy():
    print("\n=== [R5] Double Sequential 0%-SCMP Failure & Incremental Deployment ===")
    # R5a: 3 disjoint 35 Mbps trunks; Trunk 1 blackholes @ 600ms, Trunk 2 blackholes @ 1800ms (0% SCMP!)
    tp_dc = _write_temp_topo(_make_skew_topo(bw_fast=35, bw_slow=35, d_fast=16, d_mid=22, d_slow=28))
    paths_dc = _skew_paths()
    random.seed(85)
    env = simpy.Environment()
    topo = Topology(env, tp_dc)
    for u, v in [("1-ff00:0:110-br-1", "1-ff00:0:111-br-1"), ("1-ff00:0:110-br-1", "1-ff00:0:112-br-1")]:
        topo.get_node(u).ports[v].scmp_enabled = False
    algo_dc = SAPEXNGAlgorithm(topo, seed=85, enable_scmp_advisory=False)
    _inject_paths(algo_dc, "1-ff00:0:110", "1-ff00:0:120", paths_dc)
    mc_dc = MetricsCollector()
    app_dc = Application(
        env, "dbl", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
        algo_dc, {"name": "dbl", "num_packets": 4000, "start_time_ms": 0, "transport_mode": "cc"},
        {"latencies": [], "packet_loss": 0}, metrics_collector=mc_dc, strict_causal=True,
        rwnd_packets=512, reverse_path_policy="cleanest",
    )
    env.process(app_dc.run())

    def _double_cut():
        yield env.timeout(600.0)
        topo.get_node("1-ff00:0:110-br-1").ports["1-ff00:0:111-br-1"].up = False
        yield env.timeout(1200.0)
        topo.get_node("1-ff00:0:110-br-1").ports["1-ff00:0:112-br-1"].up = False

    env.process(_double_cut())
    _quiet_run(env, until=10000)
    m_dc = _flow_m(mc_dc, "dbl")
    os.remove(tp_dc)
    completed_dc = m_dc["fct_ms"] is not None

    # R5b: Incremental Deployment Sweep (0%, 25%, 50%, 75%, 100% SAPEX-NG among 8 flows on 3x40 Mbps trunks)
    tp_inc = _make_skew_topo(bw_fast=40, bw_slow=40, d_fast=18, d_mid=24, d_slow=30)
    tp_inc["1-ff00:0:110"]["hosts"] = {f"h{i}": {"addr": f"10.0.1.{i+1}"} for i in range(8)}
    tp_inc["1-ff00:0:120"]["hosts"] = {f"h{i}": {"addr": f"10.0.2.{i+1}"} for i in range(8)}
    tp_inc_path = _write_temp_topo(tp_inc)
    inc_gps = {}
    for n_ng in (0, 2, 4, 6, 8):
        random.seed(86)
        env = simpy.Environment()
        topo = Topology(env, tp_inc_path)
        mc = MetricsCollector()
        for i in range(8):
            if i < n_ng:
                al = SAPEXNGAlgorithm(topo, seed=860 + i)
                rp = "cleanest"
            else:
                al = LowestLatencyCubicAlgorithm(topo)
                rp = "symmetric"
            _inject_paths(al, "1-ff00:0:110", "1-ff00:0:120", paths_dc)
            ap = Application(
                env, f"f{i}", topo.get_host(f"1-ff00:0:110,10.0.1.{i+1}"), topo.get_host(f"1-ff00:0:120,10.0.2.{i+1}"),
                al, {"name": f"f{i}", "num_packets": 2000, "start_time_ms": i * 25, "transport_mode": "cc"},
                {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                rwnd_packets=512, reverse_path_policy=rp,
            )
            env.process(ap.run())
        _quiet_run(env, until=12000)
        tot_gp = sum(_flow_m(mc, f"f{i}")["goodput_mbps"] for i in range(8))
        inc_gps[int(100 * n_ng / 8)] = round(tot_gp, 2)
    os.remove(tp_inc_path)

    pass_5a = completed_dc and (m_dc["goodput_mbps"] >= 18.0)
    base_0 = inc_gps[0]
    pass_5b = all(gp >= 0.95 * base_0 for gp in inc_gps.values()) and (inc_gps[100] >= 1.5 * base_0)
    print(f"  R5a Double 0%-SCMP Cut: completed={completed_dc}, gp={m_dc['goodput_mbps']:.2f}M (FCT={m_dc['fct_eff']:.0f}ms) -> {'PASS' if pass_5a else 'FAIL'}")
    print(f"  R5b Inc. Deploy Mix   : {inc_gps} Mbps -> {'PASS' if pass_5b else 'FAIL'}")
    return pass_5a and pass_5b


def main():
    t0 = time.time()
    results = {
        "I1_DoNoHarm": run_i1_do_no_harm(),
        "I2_500PathDiscovery": run_i2_500path_discovery(),
        "I3_MultiHostSBD": run_i3_multihost_sbd(),
        "I4_ZeroTrustExpiry": run_i4_zero_trust_and_expiry(),
        "I5_RevDropsAQMBBR": run_i5_rev_drops_and_bbr(),
        "V2_WirelessCoDelCBR": run_v2_stress_checks(),
        "R1R2_ShallowAndBursty": run_r1_r2_shallow_and_bursty(),
        "R3_MidFlowRegimeShift": run_r3_regime_shift(),
        "R4_Extreme10xRTT": run_r4_extreme_10x_rtt(),
        "R5_DoubleCutIncDeploy": run_r5_double_cut_and_inc_deploy(),
    }
    print("\n================ SAPEX-NG INVARIANT SCORECARD ================")
    for k, ok in results.items():
        print(f"  {k:24s}: {'[PASS]' if ok else '[FAIL]'}")
    n_pass = sum(1 for v in results.values() if v)
    print(f"  TOTAL: {n_pass}/{len(results)} invariants passed in {time.time() - t0:.1f}s")
    sys.exit(0 if n_pass == len(results) else 1)


if __name__ == "__main__":
    main()
