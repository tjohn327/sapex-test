#!/usr/bin/env python3
"""
Phase 2 Tier-1 Head-to-Head Prototype Shootout (v3.1 — Parallelized for multi-core gpuserver):
Pits P1+ (bbrv3_q), P2+ (copa_sf), P3 (hybrid_rf), v2.1, MPQUIC-OLIA, SP-CUBIC, and SP-BBR across:
  S1: N=1 Single-Path (Clean 50M + 1% Wireless; 0% probe, <5 us/tick goal)
  S2: Multi-Hop Opaque Intra-AS Bottleneck (50M, verified 0 shared SCION edges!) vs. CUBIC
      over 1.5-BDP Deep FIFO, 15-pkt Shallow FIFO, and non-dropping 2-BDP CoDel+ECN [Zeynali ANRW'24]
      measured strictly over steady-state overlap window [3s, 11s] (5 seeds!)
  S3: Multi-Hop Opaque Intra-AS Bottleneck (50M) vs. BBR (1.5-BDP FIFO & 2-BDP CoDel, [3s, 11s], 5 seeds!)
  S4: Wireless (3% i.i.d., Gilbert-Elliott Bursty, LEO +30ms Step Shift w/ 1% loss, 40M->10M->40M swing)
  S5: Unilateral RTT-Only Mode (allow_rx_ts=False, allow_ecn=False, allow_peer_coop=False):
      Disjoint Clean, Disjoint 1%-Wire, Shared Reverse-Path Congestion, and Opaque vs. CUBIC
  S6: N=400 Hidden-Gem Path Discovery + S6b Mid-Flow Primary Corridor Collapse (50M -> 6M)
  S7: Researched 5-Class Workload (C1 periodic RPCs via Auto, C2 Real-Time Media under 2% loss + bulk,
      C3 Bulk, C4 Scavenger solo & vs CUBIC & vs BBR, C5 Equalized 28M CBR + 55M RFC 8084 Circuit Breaker)
  S8: Adversarial SBD Safety (S8a I3a Synchronized Bursts on Disjoint Paths -> 0% FPR;
      S8b Avoidable Inter-AS Bottleneck -> Visibility Boundary sbl_edges curation away!)
  S9: Scale-Invariance (5 Mbps cellular, 200 Mbps fiber) & Tight W_rx=256 HoL Do-No-Harm
"""

import argparse
import concurrent.futures
import json
import os
import random
import statistics
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import simpy
from application import Application
from metrics import MetricsCollector
from sapex_ng import SAPEXNGAlgorithm, get_path_topo
from topology import Topology
from algorithms.mpquic_olia import MpquicOliaAlgorithm
from experiments.redteam_ng.scorecard import (
    LowestLatencyBbrAlgorithm,
    LowestLatencyCubicAlgorithm,
    _flow_m,
    _inject_paths,
    _make_400path_topo,
    _make_skew_topo,
    _skew_paths,
    _quiet_run,
    _write_temp_topo,
)
from experiments.v3_shootout.v3_core import SAPEXNGv3Prototype


def _make_multihop_opaque_as_topo(
    shared_bw=50, trunk_bw=55, d_hop=8, d_asym_extra=3, n_hosts=4, shared_in_transit=True
):
    hosts_s = {f"h{i}": {"addr": f"10.0.1.{i}"} for i in range(1, n_hosts + 1)}
    hosts_d = {f"h{i}": {"addr": f"10.0.2.{i}"} for i in range(1, n_hosts + 1)}
    hi_in = max(120, int(trunk_bw * 2.5))
    return {
        "1-ff00:0:110": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-in1", "latency_ms": d_hop, "bandwidth_mbps": trunk_bw},
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-in2", "latency_ms": d_hop + d_asym_extra, "bandwidth_mbps": trunk_bw},
                ]}
            },
            "hosts": hosts_s,
        },
        "1-ff00:0:115": {
            "core": True,
            "border_routers": {
                "br-in1": {"interfaces": [{"isd_as": "1-ff00:0:115", "neighbor_router": "core-1", "latency_ms": 2, "bandwidth_mbps": hi_in}]},
                "br-in2": {"interfaces": [{"isd_as": "1-ff00:0:115", "neighbor_router": "core-1" if shared_in_transit else "core-1b", "latency_ms": 3, "bandwidth_mbps": hi_in}]},
                "core-1": {"interfaces": [{"isd_as": "1-ff00:0:115", "neighbor_router": "core-2", "latency_ms": d_hop, "bandwidth_mbps": shared_bw}]},
                "core-1b": {"interfaces": [{"isd_as": "1-ff00:0:115", "neighbor_router": "core-2b", "latency_ms": d_hop, "bandwidth_mbps": shared_bw}]},
                "core-2": {"interfaces": [
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-out1", "latency_ms": 2, "bandwidth_mbps": hi_in},
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-out2", "latency_ms": 2, "bandwidth_mbps": hi_in},
                ]},
                "core-2b": {"interfaces": [
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-out2", "latency_ms": 2, "bandwidth_mbps": hi_in},
                ]},
                "br-out1": {"interfaces": [{"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": d_hop, "bandwidth_mbps": trunk_bw}]},
                "br-out2": {"interfaces": [{"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": d_hop + d_asym_extra, "bandwidth_mbps": trunk_bw}]},
            },
        },
        "1-ff00:0:120": {"core": True, "border_routers": {"br-1": {"interfaces": []}}, "hosts": hosts_d},
    }


def _opaque_paths(shared_in_transit=True):
    p1 = ["1-ff00:0:110-br-1", "1-ff00:0:115-br-in1", "1-ff00:0:115-core-1", "1-ff00:0:115-core-2", "1-ff00:0:115-br-out1", "1-ff00:0:120-br-1"]
    if shared_in_transit:
        p2 = ["1-ff00:0:110-br-1", "1-ff00:0:115-br-in2", "1-ff00:0:115-core-1", "1-ff00:0:115-core-2", "1-ff00:0:115-br-out2", "1-ff00:0:120-br-1"]
    else:
        p2 = ["1-ff00:0:110-br-1", "1-ff00:0:115-br-in2", "1-ff00:0:115-core-1b", "1-ff00:0:115-core-2b", "1-ff00:0:115-br-out2", "1-ff00:0:120-br-1"]
    e1, e2 = get_path_topo(tuple(p1))[1], get_path_topo(tuple(p2))[1]
    assert not (e1 & e2), f"ORACLE LEAKAGE! Shared visible edges: {e1 & e2}"
    return [p1, p2]


def _make_avoidable_interas_topo():
    """
    Visibility-Boundary Topology (S8b):
      - p1, p2 share a visible non-bridge inter-AS ingress link (110-br-1 -> 115-br-in1, 20 Mbps!)
        then diverge inside AS 115 to br-out1 and br-out2.
      - p3 avoids that congested inter-AS link completely via AS 116 (45 Mbps, slightly higher base latency!).
    Lock-In SBD MUST detect the shared bottleneck on (p1, p2), populate graph.sbl_edges with
    (110-br-1 <-> 115-br-in1), and curate away to p3!
    """
    return {
        "1-ff00:0:110": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-in1", "latency_ms": 8, "bandwidth_mbps": 20},
                    {"isd_as": "1-ff00:0:116", "neighbor_router": "br-in1", "latency_ms": 22, "bandwidth_mbps": 25},
                ]}
            },
            "hosts": {"h1": {"addr": "10.0.1.1"}, "h2": {"addr": "10.0.1.2"}},
        },
        "1-ff00:0:115": {
            "core": True,
            "border_routers": {
                "br-in1": {"interfaces": [
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-out1", "latency_ms": 4, "bandwidth_mbps": 80},
                    {"isd_as": "1-ff00:0:115", "neighbor_router": "br-out2", "latency_ms": 5, "bandwidth_mbps": 80},
                ]},
                "br-out1": {"interfaces": [{"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 8, "bandwidth_mbps": 80}]},
                "br-out2": {"interfaces": [{"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 9, "bandwidth_mbps": 80}]},
            },
        },
        "1-ff00:0:116": {
            "core": True,
            "border_routers": {
                "br-in1": {"interfaces": [{"isd_as": "1-ff00:0:116", "neighbor_router": "br-out1", "latency_ms": 4, "bandwidth_mbps": 80}]},
                "br-out1": {"interfaces": [{"isd_as": "1-ff00:0:120", "neighbor_router": "br-1", "latency_ms": 22, "bandwidth_mbps": 25}]},
            },
        },
        "1-ff00:0:120": {"core": True, "border_routers": {"br-1": {"interfaces": []}}, "hosts": {"h1": {"addr": "10.0.2.1"}, "h2": {"addr": "10.0.2.2"}}},
    }


def _make_proto(name, topo, traffic_class="bulk", allow_rx_ts=True, allow_ecn=True, allow_peer_coop=True, seed=42, k_max=4):
    if name == "v2.1":
        return SAPEXNGAlgorithm(topo, seed=seed)
    if name == "MPQUIC-OLIA":
        return MpquicOliaAlgorithm(topo)
    if name == "SP-CUBIC":
        return LowestLatencyCubicAlgorithm(topo)
    if name == "SP-BBR":
        return LowestLatencyBbrAlgorithm(topo)
    return SAPEXNGv3Prototype(
        topo, cc_engine=name, traffic_class=traffic_class, k_max=k_max,
        allow_rx_ts=allow_rx_ts, allow_ecn=allow_ecn,
        allow_peer_coop=allow_peer_coop, seed=seed,
    )


def _attach_loss(lk, mode, seed_val):
    orig = lk.enqueue
    rng = random.Random(seed_val)
    st = {"bad": False}

    def _wrap(pkt):
        if getattr(pkt, "seq_num", None) is not None and not getattr(pkt, "is_ack", False):
            if mode == "iid1":
                if rng.random() < 0.01:
                    if pkt.loss_callback:
                        pkt.loss_callback(pkt)
                    return False
            elif mode == "iid2":
                if rng.random() < 0.02:
                    if pkt.loss_callback:
                        pkt.loss_callback(pkt)
                    return False
            elif mode == "iid3":
                if rng.random() < 0.03:
                    if pkt.loss_callback:
                        pkt.loss_callback(pkt)
                    return False
            elif mode == "ge":
                if st["bad"]:
                    if rng.random() < 0.40:
                        st["bad"] = False
                else:
                    if rng.random() < 0.025:
                        st["bad"] = True
                if rng.random() < (0.25 if st["bad"] else 0.002):
                    if pkt.loss_callback:
                        pkt.loss_callback(pkt)
                    return False
        return orig(pkt)

    lk.enqueue = _wrap


def _set_queue(lk, qmode, e2e_bdp_pkts=240):
    if qmode == "deep_fifo":
        lk.buffer_bytes = int(1.5 * e2e_bdp_pkts * 1500)
        lk.aqm_mode = "droptail"
        lk.ecn_threshold_fraction = None
    elif qmode == "shallow15":
        lk.buffer_bytes = 15 * 1500
        lk.aqm_mode = "droptail"
        lk.ecn_threshold_fraction = None
    elif qmode == "codel_ecn":
        lk.buffer_bytes = int(2.0 * e2e_bdp_pkts * 1500)
        lk.aqm_mode = "codel"
        lk.ecn_threshold_fraction = 0.0
    elif qmode == "codel_drop":
        lk.buffer_bytes = int(2.0 * e2e_bdp_pkts * 1500)
        lk.aqm_mode = "codel"
        lk.ecn_threshold_fraction = None


# ---------------------------------------------------------------------------
# Worker Functions (100% Picklable for ProcessPoolExecutor)
# ---------------------------------------------------------------------------

def _worker_s1(c, mode):
    tp = _write_temp_topo(_make_multihop_opaque_as_topo(shared_bw=50, trunk_bw=55, d_hop=8, n_hosts=1))
    try:
        p_single = [_opaque_paths(True)[0]]
        random.seed(101)
        env = simpy.Environment()
        topo = Topology(env, tp)
        lk = topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"]
        _set_queue(lk, "deep_fifo", 240)
        if mode == "iid1":
            _attach_loss(lk, "iid1", 1011)
        algo = _make_proto(c, topo, seed=101)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", p_single)
        mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
        app = Application(
            env, "f1", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
            algo, {"name": "f1", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
            {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
            rwnd_packets=1024, reverse_path_policy="symmetric",
        )
        env.process(app.run())
        _quiet_run(env, until=8000)
        gp = mc.get_window_goodput_mbps("f1", 2000, 7500)
        lat_p95 = mc.get_window_latency_p95_ms("f1", 2000, 7500)
        pr = getattr(app, "shadow_probe_bytes_sent", 0)
        us_list = getattr(algo, "decision_times_us", [])
        us_med = statistics.median(us_list) if us_list else 0.0
        return {"gp": gp, "p95": lat_p95, "probe_B": pr, "tick_us": us_med, "drops": lk.drops}
    finally:
        os.remove(tp)


def _worker_s2_s3(peer_type, c, qmode, sd):
    tp = _write_temp_topo(_make_multihop_opaque_as_topo(shared_bw=50, trunk_bw=55, d_hop=8, n_hosts=2))
    try:
        p_op = _opaque_paths(True)
        random.seed(sd)
        env = simpy.Environment()
        topo = Topology(env, tp)
        lk = topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"]
        _set_queue(lk, qmode, 240)
        algo = _make_proto(c, topo, seed=sd)
        peer = LowestLatencyCubicAlgorithm(topo) if peer_type == "cubic" else LowestLatencyBbrAlgorithm(topo)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", p_op)
        _inject_paths(peer, "1-ff00:0:110", "1-ff00:0:120", [p_op[0]])
        mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
        a1 = Application(env, "cand", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                         algo, {"name": "cand", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                         {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                         rwnd_packets=512, reverse_path_policy="symmetric")
        a2 = Application(env, "peer", topo.get_host("1-ff00:0:110,10.0.1.2"), topo.get_host("1-ff00:0:120,10.0.2.2"),
                         peer, {"name": "peer", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                         {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                         rwnd_packets=512, reverse_path_policy="symmetric")
        env.process(a1.run())
        env.process(a2.run())
        _quiet_run(env, until=11500)
        g1 = mc.get_window_goodput_mbps("cand", 3000, 11000)
        g2 = mc.get_window_goodput_mbps("peer", 3000, 11000)
        return {"share": 100.0 * g1 / max(0.1, g1 + g2), "g1": g1, "g2": g2, "drops": lk.drops, "ecn": lk.ecn_marks}
    finally:
        os.remove(tp)


def _worker_s4(c, mode):
    tp = _write_temp_topo(_make_multihop_opaque_as_topo(shared_bw=40, trunk_bw=45, d_hop=8, n_hosts=1, shared_in_transit=False))
    try:
        p_disj = _opaque_paths(False)
        random.seed(404)
        env = simpy.Environment()
        topo = Topology(env, tp)
        l1 = topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"]
        l2 = topo.get_node("1-ff00:0:115-core-1b").ports["1-ff00:0:115-core-2b"]
        _set_queue(l1, "deep_fifo", 200)
        _set_queue(l2, "deep_fifo", 200)
        if mode in ("iid3", "ge"):
            _attach_loss(l1, mode, 4041)
            _attach_loss(l2, mode, 4042)
        elif mode == "leo_loss":
            _attach_loss(l1, "iid1", 4043)
            _attach_loss(l2, "iid1", 4044)
        algo = _make_proto(c, topo, seed=404)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", p_disj)
        mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
        app = Application(env, "w", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                          algo, {"name": "w", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                          {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                          rwnd_packets=1024, reverse_path_policy="cleanest")
        if mode == "leo_loss":
            def _shift():
                yield env.timeout(2000.0)
                l1.latency += 30.0
                l2.latency += 30.0
            env.process(_shift())
        elif mode == "cap_swing":
            def _swing():
                yield env.timeout(2500.0)
                l1.rate_bytes_per_ms = 10.0 * 125.0
                l2.rate_bytes_per_ms = 10.0 * 125.0
                yield env.timeout(3000.0)
                l1.rate_bytes_per_ms = 40.0 * 125.0
                l2.rate_bytes_per_ms = 40.0 * 125.0
            env.process(_swing())
        env.process(app.run())
        _quiet_run(env, until=9000)
        if mode == "cap_swing":
            return {"rec": round(mc.get_window_goodput_mbps("w", 6250, 8750), 1), "dip_p95": round(mc.get_window_latency_p95_ms("w", 3000, 5250), 0)}
        elif mode == "leo_loss":
            return {"gp": round(mc.get_window_goodput_mbps("w", 3000, 8500), 1)}
        return {"gp": round(mc.get_window_goodput_mbps("w", 2000, 8500), 1)}
    finally:
        os.remove(tp)


def _worker_s5(c, mode):
    shared = (mode == "vs_cubic")
    tp = _write_temp_topo(_make_multihop_opaque_as_topo(shared_bw=(50 if shared else 40), trunk_bw=(55 if shared else 45), d_hop=8, n_hosts=2, shared_in_transit=shared))
    try:
        paths_use = _opaque_paths(shared)
        random.seed(505)
        env = simpy.Environment()
        topo = Topology(env, tp)
        if shared:
            _set_queue(topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"], "deep_fifo", 240)
        else:
            l1 = topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"]
            l2 = topo.get_node("1-ff00:0:115-core-1b").ports["1-ff00:0:115-core-2b"]
            _set_queue(l1, "deep_fifo", 200)
            _set_queue(l2, "deep_fifo", 200)
            if mode == "iid1":
                _attach_loss(l1, "iid1", 5051)
                _attach_loss(l2, "iid1", 5052)
        algo = _make_proto(c, topo, allow_rx_ts=False, allow_ecn=False, allow_peer_coop=False, seed=505)
        _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", paths_use)
        mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
        a1 = Application(env, "u", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                         algo, {"name": "u", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                         {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                         rwnd_packets=(512 if mode == "vs_cubic" else 1024), reverse_path_policy="symmetric")
        env.process(a1.run())
        if mode == "rev_cong":
            rev_algo = LowestLatencyCubicAlgorithm(topo)
            _inject_paths(rev_algo, "1-ff00:0:120", "1-ff00:0:110", [list(reversed(paths_use[0])), list(reversed(paths_use[1]))])
            ar = Application(env, "rev", topo.get_host("1-ff00:0:120,10.0.2.2"), topo.get_host("1-ff00:0:110,10.0.1.2"),
                             rev_algo, {"name": "rev", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cbr", "rate_mbps": 44.0},
                             {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True)
            env.process(ar.run())
        elif mode == "vs_cubic":
            peer = LowestLatencyCubicAlgorithm(topo)
            _inject_paths(peer, "1-ff00:0:110", "1-ff00:0:120", [paths_use[0]])
            a2 = Application(env, "cub", topo.get_host("1-ff00:0:110,10.0.1.2"), topo.get_host("1-ff00:0:120,10.0.2.2"),
                             peer, {"name": "cub", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                             {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                             rwnd_packets=512, reverse_path_policy="symmetric")
            env.process(a2.run())
        _quiet_run(env, until=10000)
        if mode == "vs_cubic":
            g1 = mc.get_window_goodput_mbps("u", 3000, 9500)
            g2 = mc.get_window_goodput_mbps("cub", 3000, 9500)
            return round(100.0 * g1 / max(0.1, g1 + g2), 1)
        return round(mc.get_window_goodput_mbps("u", 2500, 9500), 1)
    finally:
        os.remove(tp)


def _worker_s6(c, mode):
    topo_400, all_paths = _make_400path_topo()
    raw_paths = [p for _, _, p in all_paths]
    gem_paths = [p for _, bw, p in all_paths if bw >= 50]
    gem_set = {tuple(p) for p in gem_paths}
    tp = _write_temp_topo(topo_400)
    try:
        random.seed(11)
        env = simpy.Environment()
        topo = Topology(env, tp)
        algo = _make_proto(c, topo, seed=11)
        _inject_paths(algo, "1-ff00:0:101", "2-ff00:0:201", raw_paths)
        for _, bw, p in all_paths:
            algo.set_path_metadata(p, static_latency_ms=(75.0 if bw >= 50 else 35.0))
        mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
        n_pkts = 9000 if mode == "discover" else 100000
        app = Application(env, "f400", topo.get_host("1-ff00:0:101,10.1.0.1"), topo.get_host("2-ff00:0:201,10.2.0.1"),
                          algo, {"name": "f400", "num_packets": n_pkts, "start_time_ms": 0, "transport_mode": "cc"},
                          {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                          rwnd_packets=1024, reverse_path_policy="cleanest")
        if mode == "collapse":
            # Mid-flow collapse of the first gem corridor (55M -> 6M at t=3.5s) while 2nd gem stays 55M!
            p_g0 = gem_paths[0]
            def _collapse():
                yield env.timeout(3500.0)
                for u, v in zip(p_g0[:-1], p_g0[1:]):
                    nd = topo.get_node(u)
                    if nd and v in nd.ports:
                        nd.ports[v].rate_bytes_per_ms = 6.0 * 125.0
            env.process(_collapse())
        env.process(app.run())
        _quiet_run(env, until=10000)
        if mode == "collapse":
            gp_post = mc.get_window_goodput_mbps("f400", 5000, 9500)
            p95_post = mc.get_window_latency_p95_ms("f400", 5000, 9500)
            return {"post_collapse_mbps": round(gp_post, 1), "post_p95_ms": round(p95_post, 0)}
        m = _flow_m(mc, "f400")
        tot_s = max(1, sum(app._sent_by_path.values()))
        gsh = 100.0 * sum(v for k, v in app._sent_by_path.items() if k in gem_set) / tot_s
        pr_pct = 100.0 * app.shadow_probe_bytes_sent / max(1, app.packets_sent * 1500)
        return {"goodput_mbps": round(m["goodput_mbps"], 2), "fct_ms": round(m["fct_eff"], 0), "gem_pct": round(gsh, 1), "probe_pct": round(pr_pct, 3)}
    finally:
        os.remove(tp)


def _worker_s7(c, sub):
    p_op = _opaque_paths(True)
    p_disj_skew = _opaque_paths(False)
    if sub in ("eq28", "cb55"):
        tp = _write_temp_topo(_make_multihop_opaque_as_topo(shared_bw=22, trunk_bw=25, d_hop=8, d_asym_extra=12, n_hosts=1, shared_in_transit=False))
        try:
            rate_c = 28.0 if sub == "eq28" else 55.0
            random.seed(707)
            env = simpy.Environment()
            topo = Topology(env, tp)
            a_cbr = _make_proto(c, topo, traffic_class="constant_rate", seed=707)
            _inject_paths(a_cbr, "1-ff00:0:110", "1-ff00:0:120", p_disj_skew)
            mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
            fc = Application(env, "cbr", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                             a_cbr, {"name": "cbr", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cbr", "rate_mbps": rate_c, "datagram_order": "equalized"},
                             {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, reverse_path_policy="cleanest")
            env.process(fc.run())
            _quiet_run(env, until=6000)
            mcb = _flow_m(mc, "cbr")
            cb_sc = list(a_cbr._flow_state.values())[0]["cb_scale"] if a_cbr._flow_state else 1.0
            return {"loss_pct": round(mcb["loss_rate_percent"], 2), "reord_pct": round(mcb["reordering_rate_percent"], 2), "cb_scale": round(cb_sc, 2)}
        finally:
            os.remove(tp)

    tp = _write_temp_topo(_make_multihop_opaque_as_topo(shared_bw=50, trunk_bw=55, d_hop=8, n_hosts=4))
    try:
        if sub == "scav_solo":
            random.seed(701)
            env = simpy.Environment()
            topo = Topology(env, tp)
            _set_queue(topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"], "deep_fifo", 240)
            a_sc = _make_proto(c, topo, traffic_class="scavenger", seed=701)
            _inject_paths(a_sc, "1-ff00:0:110", "1-ff00:0:120", p_op)
            mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
            f0 = Application(env, "scav", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                             a_sc, {"name": "scav", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                             {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=512, reverse_path_policy="cleanest")
            env.process(f0.run())
            _quiet_run(env, until=9000)
            return {"scav_solo_mbps": round(mc.get_window_goodput_mbps("scav", 2500, 8500), 1)}
        elif sub == "scav_cubic_rpc":
            random.seed(702)
            env = simpy.Environment()
            topo = Topology(env, tp)
            _set_queue(topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"], "deep_fifo", 240)
            a_cub = LowestLatencyCubicAlgorithm(topo)
            a_sc2 = _make_proto(c, topo, traffic_class="scavenger", seed=702)
            a_rpc = _make_proto(c, topo, traffic_class="auto", seed=703)
            _inject_paths(a_cub, "1-ff00:0:110", "1-ff00:0:120", [p_op[0]])
            _inject_paths(a_sc2, "1-ff00:0:110", "1-ff00:0:120", p_op)
            _inject_paths(a_rpc, "1-ff00:0:110", "1-ff00:0:120", p_op)
            mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
            fc1 = Application(env, "cubic", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                              a_cub, {"name": "cubic", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                              {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=512)
            fs1 = Application(env, "scav", topo.get_host("1-ff00:0:110,10.0.1.2"), topo.get_host("1-ff00:0:120,10.0.2.2"),
                              a_sc2, {"name": "scav", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                              {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=512, reverse_path_policy="cleanest")
            rpc_names = []
            for idx, t_st in enumerate((2500, 4500, 6500, 8500)):
                rn = f"rpc{idx}"
                rpc_names.append(rn)
                fr = Application(env, rn, topo.get_host("1-ff00:0:110,10.0.1.3"), topo.get_host("1-ff00:0:120,10.0.2.3"),
                                 a_rpc, {"name": rn, "num_packets": 20, "start_time_ms": t_st, "transport_mode": "cc"},
                                 {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=256, reverse_path_policy="cleanest")
                env.process(fr.run())
            env.process(fc1.run())
            env.process(fs1.run())
            _quiet_run(env, until=11500)
            gc = mc.get_window_goodput_mbps("cubic", 3000, 11000)
            gs = mc.get_window_goodput_mbps("scav", 3000, 11000)
            fcts = [_flow_m(mc, rn)["fct_eff"] for rn in rpc_names if _flow_m(mc, rn)["completed"]]
            return {"scav_vs_cubic_pct": round(100.0 * gs / max(0.1, gc + gs), 1), "rpc_med_ms": round(statistics.median(fcts) if fcts else 9999.0, 0)}
        elif sub == "scav_bbr":
            random.seed(704)
            env = simpy.Environment()
            topo = Topology(env, tp)
            _set_queue(topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"], "deep_fifo", 240)
            a_bbr = LowestLatencyBbrAlgorithm(topo)
            a_sc3 = _make_proto(c, topo, traffic_class="scavenger", seed=704)
            _inject_paths(a_bbr, "1-ff00:0:110", "1-ff00:0:120", [p_op[0]])
            _inject_paths(a_sc3, "1-ff00:0:110", "1-ff00:0:120", p_op)
            mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
            fb = Application(env, "bbr", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                             a_bbr, {"name": "bbr", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                             {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=512)
            fs = Application(env, "scav", topo.get_host("1-ff00:0:110,10.0.1.2"), topo.get_host("1-ff00:0:120,10.0.2.2"),
                             a_sc3, {"name": "scav", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                             {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=512, reverse_path_policy="cleanest")
            env.process(fb.run())
            env.process(fs.run())
            _quiet_run(env, until=11500)
            gb = mc.get_window_goodput_mbps("bbr", 3000, 11000)
            gs = mc.get_window_goodput_mbps("scav", 3000, 11000)
            return {"scav_vs_bbr_pct": round(100.0 * gs / max(0.1, gb + gs), 1)}
        elif sub == "media":
            random.seed(705)
            env = simpy.Environment()
            topo = Topology(env, tp)
            lk7 = topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"]
            _set_queue(lk7, "deep_fifo", 240)
            _attach_loss(lk7, "iid2", 7051)
            # Pair C2 Media against real CUBIC bulk cross-traffic (NO self-play bias!) under 2% wireless loss!
            a_med = _make_proto(c, topo, traffic_class="realtime_media", seed=705)
            a_b2 = LowestLatencyCubicAlgorithm(topo)
            _inject_paths(a_med, "1-ff00:0:110", "1-ff00:0:120", p_op)
            _inject_paths(a_b2, "1-ff00:0:110", "1-ff00:0:120", [p_op[0]])
            mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
            fm = Application(env, "media", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                             a_med, {"name": "media", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc", "deadline_ms": 75.0},
                             {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=512, reverse_path_policy="cleanest")
            fb2 = Application(env, "bulk2", topo.get_host("1-ff00:0:110,10.0.1.2"), topo.get_host("1-ff00:0:120,10.0.2.2"),
                              a_b2, {"name": "bulk2", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                              {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=512, reverse_path_policy="cleanest")
            env.process(fm.run())
            env.process(fb2.run())
            _quiet_run(env, until=8000)
            mm = _flow_m(mc, "media")
            return {"media_mbps": round(mc.get_window_goodput_mbps("media", 2000, 7500), 1), "media_miss_pct": round(mm["deadline_miss_rate_percent"], 2)}
    finally:
        os.remove(tp)


def _worker_s8(c, sub):
    if sub == "i3a":
        tp = _write_temp_topo(_make_multihop_opaque_as_topo(shared_bw=40, trunk_bw=45, d_hop=8, n_hosts=3, shared_in_transit=False))
        try:
            p_disj = _opaque_paths(False)
            random.seed(801)
            env = simpy.Environment()
            topo = Topology(env, tp)
            _set_queue(topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"], "deep_fifo", 200)
            _set_queue(topo.get_node("1-ff00:0:115-core-1b").ports["1-ff00:0:115-core-2b"], "deep_fifo", 200)
            algo = _make_proto(c, topo, seed=801)
            _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", p_disj)
            mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
            a_main = Application(env, "main", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                                 algo, {"name": "main", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                                 {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=1024, reverse_path_policy="cleanest")
            env.process(a_main.run())
            for b_idx, t_b in enumerate((1000, 2200, 3400, 4600, 5800)):
                for p_i, h_i in ((0, 2), (1, 3)):
                    ba = LowestLatencyCubicAlgorithm(topo)
                    _inject_paths(ba, "1-ff00:0:110", "1-ff00:0:120", [p_disj[p_i]])
                    fb = Application(env, f"burst_{b_idx}_{p_i}", topo.get_host(f"1-ff00:0:110,10.0.1.{h_i}"),
                                     topo.get_host(f"1-ff00:0:120,10.0.2.{h_i}"), ba,
                                     {"name": f"burst_{b_idx}_{p_i}", "num_packets": 350, "start_time_ms": t_b, "transport_mode": "cbr", "rate_mbps": 24.0},
                                     {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True)
                    env.process(fb.run())
            _quiet_run(env, until=8500)
            g = list(algo._host_graphs.values())[0]
            return {"gp": round(mc.get_window_goodput_mbps("main", 2000, 8000), 1), "fp_pairs": g.lockin_confirmed_pairs, "epochs": g.lockin_epochs_run}
        finally:
            os.remove(tp)
    else:
        # S8b: Avoidable Inter-AS Bottleneck -> Visibility Boundary sbl_edges + curate away to p3!
        tp = _write_temp_topo(_make_avoidable_interas_topo())
        try:
            p1 = ["1-ff00:0:110-br-1", "1-ff00:0:115-br-in1", "1-ff00:0:115-br-out1", "1-ff00:0:120-br-1"]
            p2 = ["1-ff00:0:110-br-1", "1-ff00:0:115-br-in1", "1-ff00:0:115-br-out2", "1-ff00:0:120-br-1"]
            p3 = ["1-ff00:0:110-br-1", "1-ff00:0:116-br-in1", "1-ff00:0:116-br-out1", "1-ff00:0:120-br-1"]
            random.seed(802)
            env = simpy.Environment()
            topo = Topology(env, tp)
            _set_queue(topo.get_node("1-ff00:0:110-br-1").ports["1-ff00:0:115-br-in1"], "deep_fifo", 100)
            # k_max=2 with p3 genuinely higher base latency (48ms OWD vs 20ms on p1,p2) and similar BW (25M vs 20M)
            # so Log-Det initially selects (p1,p2) sharing congested 20M inter-AS edge (110->115); Lock-In MUST
            # populate sbl_edges and curate away to p3!
            algo = _make_proto(c, topo, seed=802, k_max=2)
            _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", [p1, p2, p3])
            algo.set_path_metadata(p1, static_latency_ms=20.0)
            algo.set_path_metadata(p2, static_latency_ms=22.0)
            algo.set_path_metadata(p3, static_latency_ms=48.0)
            mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
            app = Application(env, "vis", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                              algo, {"name": "vis", "num_packets": 100000, "start_time_ms": 0, "transport_mode": "cc"},
                              {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=1024, reverse_path_policy="cleanest")
            env.process(app.run())
            _quiet_run(env, until=8500)
            g = list(algo._host_graphs.values())[0]
            gp = mc.get_window_goodput_mbps("vis", 3000, 8000)
            tot_s = max(1, sum(app._sent_by_path.values()))
            p3_sh = 100.0 * app._sent_by_path.get(tuple(p3), 0) / tot_s
            return {"vis_gp": round(gp, 1), "sbl_edges": len(g.sbl_edges), "p3_share_pct": round(p3_sh, 1)}
        finally:
            os.remove(tp)


def _worker_s9(c, sub):
    p_single = [_opaque_paths(True)[0]]
    if sub in ("5m", "200m"):
        bw_t, tr_t, dh, bdp_p, win_end = (5, 6, 8, 30, 8000) if sub == "5m" else (200, 220, 5, 650, 6000)
        tp = _write_temp_topo(_make_multihop_opaque_as_topo(shared_bw=bw_t, trunk_bw=tr_t, d_hop=dh, n_hosts=1))
        try:
            random.seed(901)
            env = simpy.Environment()
            topo = Topology(env, tp)
            _set_queue(topo.get_node("1-ff00:0:115-core-1").ports["1-ff00:0:115-core-2"], "deep_fifo", bdp_p)
            algo = _make_proto(c, topo, seed=901)
            _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", p_single)
            mc = MetricsCollector(enable_timeseries=True, timeseries_bin_ms=250)
            app = Application(env, "sc", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                              algo, {"name": "sc", "num_packets": 200000, "start_time_ms": 0, "transport_mode": "cc"},
                              {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True, rwnd_packets=2048, reverse_path_policy="symmetric")
            env.process(app.run())
            _quiet_run(env, until=win_end)
            return round(mc.get_window_goodput_mbps("sc", 2000, win_end - 500), 2)
        finally:
            os.remove(tp)
    else:
        tp = _write_temp_topo(_make_skew_topo())
        try:
            p_sk = _skew_paths()
            random.seed(902)
            env = simpy.Environment()
            topo = Topology(env, tp)
            algo = _make_proto(c, topo, seed=902)
            _inject_paths(algo, "1-ff00:0:110", "1-ff00:0:120", p_sk)
            mc = MetricsCollector()
            app = Application(env, "hol", topo.get_host("1-ff00:0:110,10.0.1.1"), topo.get_host("1-ff00:0:120,10.0.2.1"),
                              algo, {"name": "hol", "num_packets": 2000, "start_time_ms": 0, "transport_mode": "cc"},
                              {"latencies": [], "packet_loss": 0}, metrics_collector=mc, strict_causal=True,
                              rwnd_packets=256, reverse_path_policy="symmetric")
            env.process(app.run())
            _quiet_run(env, until=12000)
            mh = _flow_m(mc, "hol")
            return {"mbps": round(mh["goodput_mbps"], 2), "stall_ms": round(mh.get("rwnd_stall_ms", 0.0), 0)}
        finally:
            os.remove(tp)


def _dispatch(task):
    kind = task[0]
    if kind == "S1":
        return task, _worker_s1(task[1], task[2])
    if kind in ("S2", "S3"):
        return task, _worker_s2_s3("cubic" if kind == "S2" else "bbr", task[1], task[2], task[3])
    if kind == "S4":
        return task, _worker_s4(task[1], task[2])
    if kind == "S5":
        return task, _worker_s5(task[1], task[2])
    if kind == "S6":
        return task, _worker_s6(task[1], task[2])
    if kind == "S7":
        return task, _worker_s7(task[1], task[2])
    if kind == "S8":
        return task, _worker_s8(task[1], task[2])
    if kind == "S9":
        return task, _worker_s9(task[1], task[2])
    raise ValueError(kind)


def run_shootout(workers=None, only=None, cands_filter=None, n_seeds=5):
    t_start = time.time()
    v3_cands = ["bbrv3_q", "copa_sf", "hybrid_rf"]
    all_cands = v3_cands + ["v2.1", "MPQUIC-OLIA", "SP-CUBIC", "SP-BBR"]
    if cands_filter:
        v3_cands = [c for c in v3_cands if c in cands_filter]
        all_cands = [c for c in all_cands if c in cands_filter]

    enabled = set(only) if only else {"S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9"}
    tasks = []

    if "S1" in enabled:
        for c in all_cands:
            for m in ("clean", "iid1"):
                tasks.append(("S1", c, m))
    if "S2" in enabled:
        for c in [x for x in v3_cands + ["v2.1", "MPQUIC-OLIA"] if x in all_cands]:
            for qm in ("deep_fifo", "shallow15", "codel_ecn"):
                for sd in range(201, 201 + n_seeds):
                    tasks.append(("S2", c, qm, sd))
    if "S3" in enabled:
        for c in [x for x in v3_cands + ["v2.1", "MPQUIC-OLIA"] if x in all_cands]:
            for qm in ("deep_fifo", "codel_drop"):
                for sd in range(301, 301 + n_seeds):
                    tasks.append(("S3", c, qm, sd))
    if "S4" in enabled:
        for c in [x for x in v3_cands + ["v2.1", "SP-CUBIC", "SP-BBR"] if x in all_cands]:
            for m in ("iid3", "ge", "leo_loss", "cap_swing"):
                tasks.append(("S4", c, m))
    if "S5" in enabled:
        for c in v3_cands:
            for m in ("clean", "iid1", "rev_cong", "vs_cubic"):
                tasks.append(("S5", c, m))
    if "S6" in enabled:
        for c in [x for x in v3_cands + ["v2.1"] if x in all_cands]:
            for m in ("discover", "collapse"):
                tasks.append(("S6", c, m))
    if "S7" in enabled:
        for c in v3_cands:
            for sub in ("scav_solo", "scav_cubic_rpc", "scav_bbr", "media", "eq28", "cb55"):
                tasks.append(("S7", c, sub))
    if "S8" in enabled:
        for c in v3_cands:
            for sub in ("i3a", "vis"):
                tasks.append(("S8", c, sub))
    if "S9" in enabled:
        for c in [x for x in v3_cands + ["SP-CUBIC", "SP-BBR"] if x in all_cands]:
            for sub in ("5m", "200m", "hol256"):
                tasks.append(("S9", c, sub))

    n_w = workers or min(len(tasks), max(1, (os.cpu_count() or 4)))
    print(f"Dispatching {len(tasks)} Tier-1 v3.1 simulation jobs across {n_w} workers...", flush=True)

    raw_res = {}
    with concurrent.futures.ProcessPoolExecutor(max_workers=n_w) as ex:
        for task, res in ex.map(_dispatch, tasks):
            raw_res[task] = res

    summary = {c: {} for c in all_cands}

    if "S1" in enabled:
        print("\n=== [S1] N=1 Single-Path (Clean 50M + 1% Wireless, 1.5-BDP Buffer) ===")
        for c in all_cands:
            r0, r1 = raw_res[("S1", c, "clean")], raw_res[("S1", c, "iid1")]
            print(f"  {c:12s}: Clean={r0['gp']:5.2f}M (p95={r0['p95']:4.1f}ms, d={r0['drops']}, probe={r0['probe_B']}B, tick={r0['tick_us']:4.1f}us) | 1%-Wire={r1['gp']:5.2f}M")
            summary[c]["S1"] = {
                "clean_mbps": round(r0["gp"], 2), "p95_ms": round(r0["p95"], 1), "drops": r0["drops"],
                "probe_B": r0["probe_B"], "tick_us": round(r0["tick_us"], 2), "wire1_mbps": round(r1["gp"], 2),
            }

    if "S2" in enabled:
        print(f"\n=== [S2] Multi-Hop Opaque Intra-AS (50M, 0 shared SCION edges) vs. CUBIC ([3s,11s], {n_seeds} seeds) ===")
        for c in [x for x in v3_cands + ["v2.1", "MPQUIC-OLIA"] if x in all_cands]:
            row = {}
            for qm in ("deep_fifo", "shallow15", "codel_ecn"):
                rs = [raw_res[("S2", c, qm, sd)] for sd in range(201, 201 + n_seeds)]
                sh = [r["share"] for r in rs]
                row[qm] = {
                    "share_pct": round(statistics.mean(sh), 1),
                    "std_pct": round(statistics.stdev(sh) if len(sh) > 1 else 0.0, 1),
                    "cand_mbps": round(statistics.mean(r["g1"] for r in rs), 1),
                    "peer_mbps": round(statistics.mean(r["g2"] for r in rs), 1),
                    "q_drops": int(statistics.mean(r["drops"] for r in rs)),
                }
            print(
                f"  {c:12s}: DeepFIFO={row['deep_fifo']['share_pct']:4.1f}±{row['deep_fifo']['std_pct']:.1f}% ({row['deep_fifo']['cand_mbps']}/{row['deep_fifo']['peer_mbps']}M) | "
                f"Shallow15={row['shallow15']['share_pct']:4.1f}±{row['shallow15']['std_pct']:.1f}% ({row['shallow15']['cand_mbps']}/{row['shallow15']['peer_mbps']}M,d={row['shallow15']['q_drops']}) | "
                f"CoDel+ECN={row['codel_ecn']['share_pct']:4.1f}±{row['codel_ecn']['std_pct']:.1f}% ({row['codel_ecn']['cand_mbps']}/{row['codel_ecn']['peer_mbps']}M,d={row['codel_ecn']['q_drops']})"
            )
            summary[c]["S2_cubic"] = row

    if "S3" in enabled:
        print(f"\n=== [S3] Multi-Hop Opaque Intra-AS (50M) vs. BBR ([3s,11s], {n_seeds} seeds) ===")
        for c in [x for x in v3_cands + ["v2.1", "MPQUIC-OLIA"] if x in all_cands]:
            row = {}
            for qm in ("deep_fifo", "codel_drop"):
                rs = [raw_res[("S3", c, qm, sd)] for sd in range(301, 301 + n_seeds)]
                sh = [r["share"] for r in rs]
                row[qm] = {
                    "share_pct": round(statistics.mean(sh), 1),
                    "std_pct": round(statistics.stdev(sh) if len(sh) > 1 else 0.0, 1),
                    "cand_mbps": round(statistics.mean(r["g1"] for r in rs), 1),
                    "peer_mbps": round(statistics.mean(r["g2"] for r in rs), 1),
                }
            print(
                f"  {c:12s}: vsBBR-FIFO={row['deep_fifo']['share_pct']:4.1f}±{row['deep_fifo']['std_pct']:.1f}% ({row['deep_fifo']['cand_mbps']}/{row['deep_fifo']['peer_mbps']}M) | "
                f"vsBBR-CoDel={row['codel_drop']['share_pct']:4.1f}±{row['codel_drop']['std_pct']:.1f}% ({row['codel_drop']['cand_mbps']}/{row['codel_drop']['peer_mbps']}M)"
            )
            summary[c]["S3_bbr"] = row

    if "S4" in enabled:
        print("\n=== [S4] Wireless (3% i.i.d., GE Bursty, LEO+30ms+1%Loss, 40M->10M->40M Swing) ===")
        for c in [x for x in v3_cands + ["v2.1", "SP-CUBIC", "SP-BBR"] if x in all_cands]:
            r_i3 = raw_res[("S4", c, "iid3")]["gp"]
            r_ge = raw_res[("S4", c, "ge")]["gp"]
            r_leo = raw_res[("S4", c, "leo_loss")]["gp"]
            r_sw = raw_res[("S4", c, "cap_swing")]
            print(f"  {c:12s}: 3%-i.i.d={r_i3:5.1f}M | GE={r_ge:5.1f}M | LEO+30ms+1%={r_leo:5.1f}M | Swing(rec={r_sw['rec']:4.1f}M, dip_p95={r_sw['dip_p95']:3.0f}ms)")
            summary[c]["S4_wireless"] = {"iid3": r_i3, "ge": r_ge, "leo_loss": r_leo, "cap_swing": r_sw}

    if "S5" in enabled:
        print("\n=== [S5] Unilateral RTT-Only Mode (Clean, 1%-Wire, Shared-Rev-Path, Opaque vs. CUBIC) ===")
        for c in v3_cands:
            vals = {m: raw_res[("S5", c, m)] for m in ("clean", "iid1", "rev_cong", "vs_cubic")}
            print(f"  {c:12s} (RTT-only): DisjClean={vals['clean']:5.1f}M | 1%Wire={vals['iid1']:5.1f}M | SharedRev={vals['rev_cong']:5.1f}M | vsCUBIC={vals['vs_cubic']:4.1f}%")
            summary[c]["S5_rtt_only"] = vals

    if "S6" in enabled:
        print("\n=== [S6] N=400 Hidden-Gem Path Discovery + S6b Mid-Flow Corridor Collapse (50M->6M) ===")
        for c in [x for x in v3_cands + ["v2.1"] if x in all_cands]:
            rd = raw_res[("S6", c, "discover")]
            rc = raw_res[("S6", c, "collapse")]
            print(f"  {c:12s}: Gp={rd['goodput_mbps']:5.2f}M FCT={rd['fct_ms']:5.0f}ms Gem={rd['gem_pct']:5.1f}% Probe={rd['probe_pct']:.3f}% | CollapsePost={rc['post_collapse_mbps']:4.1f}M (p95={rc['post_p95_ms']:.0f}ms)")
            summary[c]["S6_400p"] = {**rd, **rc}

    if "S7" in enabled:
        print("\n=== [S7] True 5-Class Mixed Workload (C4 Solo/vsCUBIC/vsBBR, C1 Auto-RPC, C2 Media+2%Loss, C5 Eq28+CB55) ===")
        for c in v3_cands:
            r_so = raw_res[("S7", c, "scav_solo")]
            r_cu = raw_res[("S7", c, "scav_cubic_rpc")]
            r_bb = raw_res[("S7", c, "scav_bbr")]
            r_me = raw_res[("S7", c, "media")]
            r_e28 = raw_res[("S7", c, "eq28")]
            r_c55 = raw_res[("S7", c, "cb55")]
            print(
                f"  {c:12s}: Scav(solo={r_so['scav_solo_mbps']:4.1f}M, vsCUB={r_cu['scav_vs_cubic_pct']:4.1f}%, vsBBR={r_bb['scav_vs_bbr_pct']:4.1f}%) | "
                f"RPC={r_cu['rpc_med_ms']:3.0f}ms | Media(gp={r_me['media_mbps']:4.1f}M, miss={r_me['media_miss_pct']:4.1f}%) | "
                f"CBR28(loss={r_e28['loss_pct']}%,reord={r_e28['reord_pct']}%) | CB55(scale={r_c55['cb_scale']},loss={r_c55['loss_pct']}%)"
            )
            summary[c]["S7_multiclass"] = {**r_so, **r_cu, **r_bb, **r_me, "cbr28": r_e28, "cb55": r_c55}

    if "S8" in enabled:
        print("\n=== [S8] Adversarial SBD Safety (I3a Sync Disjoint Bursts FPR + S8b Avoidable Inter-AS sbl_edges) ===")
        for c in v3_cands:
            r_i = raw_res[("S8", c, "i3a")]
            r_v = raw_res[("S8", c, "vis")]
            print(f"  {c:12s}: I3a Gp={r_i['gp']:5.1f}M FP={r_i['fp_pairs']} (ep={r_i['epochs']}) | VisBoundary Gp={r_v['vis_gp']:4.1f}M sbl_edges={r_v['sbl_edges']} p3_share={r_v['p3_share_pct']:4.1f}%")
            summary[c]["S8_sbd"] = {"i3a": r_i, "vis": r_v}

    if "S9" in enabled:
        print("\n=== [S9] Scale-Invariance (5M Cellular, 200M Fiber) & Tight W_rx=256 HoL Do-No-Harm ===")
        for c in [x for x in v3_cands + ["SP-CUBIC", "SP-BBR"] if x in all_cands]:
            b5 = raw_res[("S9", c, "5m")]
            b200 = raw_res[("S9", c, "200m")]
            hol = raw_res[("S9", c, "hol256")]
            print(f"  {c:12s}: 5M={b5:4.2f}M ({100*b5/5:.0f}%) | 200M={b200:6.2f}M ({100*b200/200:.0f}%) | TightW_rx256={hol['mbps']:5.2f}M (stall={hol['stall_ms']:.0f}ms)")
            summary[c]["S9_scale_hol"] = {"bw5M": b5, "bw200M": b200, "tight_wrx256_mbps": hol["mbps"], "tight_wrx256_stall_ms": hol["stall_ms"]}

    out_path = os.path.join(os.path.dirname(__file__), "tier1_shootout_results.json")
    if not only and not cands_filter:
        with open(out_path, "w") as f:
            json.dump(summary, f, indent=2)
        print(f"\nSaved Tier-1 v3.1 shootout results to {out_path} (wall time: {time.time() - t_start:.1f}s)")
    else:
        print(f"\nPartial run finished in {time.time() - t_start:.1f}s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--only", type=str, default=None, help="Comma-separated scenario IDs, e.g. S1,S2,S3")
    ap.add_argument("--cands", type=str, default=None, help="Comma-separated candidates")
    ap.add_argument("--seeds", type=int, default=5)
    args = ap.parse_args()
    only_l = [x.strip() for x in args.only.split(",")] if args.only else None
    cands_l = [x.strip() for x in args.cands.split(",")] if args.cands else None
    run_shootout(workers=args.workers, only=only_l, cands_filter=cands_l, n_seeds=args.seeds)
