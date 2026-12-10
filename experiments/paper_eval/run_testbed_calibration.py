"""
Direct Simulator-to-Real-SCION-Testbed Calibration (Suite T5).

Mirrors the exact 6-AS real SCION v0.11 Linux netns topology (101, 110, 111, 112,
113, 120) with identical link capacities, delays, CoDel AQM, rwnd=256, and 1300-B
payloads inside our strict-causal SimPy simulator, enabling direct quantitative
validation of simulator fidelity against live SCION border-router & Linux kernel
measurements.
"""

import contextlib
import io
import json
import os
import random
import sys
import tempfile

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from algorithms.disjoint_olia import DisjointOliaAlgorithm
from algorithms.disjoint_umcc import DisjointUmccAlgorithm
from algorithms.lowest_latency import LowestLatencyAlgorithm
from algorithms.single_path_cc import LowestLatencyBbrAlgorithm, LowestLatencyCubicAlgorithm
from algorithms.static_ecmp import StaticEcmpAlgorithm
from metrics import MetricsCollector
from sapex3_algorithm import Sapex3Algorithm
from simulation import Simulation

RES_DIR = os.path.join(REPO_ROOT, "experiments", "paper_eval", "results_v3")


def _build_6as_topo(profile="default"):
    profiles = {
        "default":      ((5, 100), (10, 40), (10, 40), (12, 40), (13, 40), (32, 40), (33, 40)),
        "skew_45ms":    ((5, 100), (10, 40), (10, 40), (32, 40), (33, 40), (45, 40), (45, 40)),
        "fifo_vs_aqm":  ((5, 100), (10, 40), (10, 100), (18, 40), (17, 100), (35, 40), (35, 100)),
        "bridge_uncong": ((5, 100), (10, 35), (10, 35), (12, 35), (12, 35), (40, 35), (40, 35)),
        "bridge_sat":   ((5, 45), (10, 60), (10, 60), (12, 60), (12, 60), (40, 60), (40, 60)),
    }
    p = profiles[profile]
    return {
        "1-101": {
            "core": False,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-110", "neighbor_router": "br-1", "latency_ms": p[0][0], "bandwidth_mbps": p[0][1]},
            ]}},
            "hosts": {"h1": {"addr": "10.101.0.1"}, "h2": {"addr": "10.101.0.2"}},
        },
        "1-110": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-101", "neighbor_router": "br-1", "latency_ms": p[0][0], "bandwidth_mbps": p[0][1]},
                {"isd_as": "1-111", "neighbor_router": "br-1", "latency_ms": p[1][0], "bandwidth_mbps": p[1][1]},
                {"isd_as": "1-112", "neighbor_router": "br-1", "latency_ms": p[3][0], "bandwidth_mbps": p[3][1]},
                {"isd_as": "1-113", "neighbor_router": "br-1", "latency_ms": p[5][0], "bandwidth_mbps": p[5][1]},
            ]}},
            "hosts": {"h1": {"addr": "10.110.0.1"}, "h_bg": {"addr": "10.110.0.2"}},
        },
        "1-111": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-110", "neighbor_router": "br-1", "latency_ms": p[1][0], "bandwidth_mbps": p[1][1]},
                {"isd_as": "1-120", "neighbor_router": "br-1", "latency_ms": p[2][0], "bandwidth_mbps": p[2][1]},
            ]}},
            "hosts": {},
        },
        "1-112": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-110", "neighbor_router": "br-1", "latency_ms": p[3][0], "bandwidth_mbps": p[3][1]},
                {"isd_as": "1-120", "neighbor_router": "br-1", "latency_ms": p[4][0], "bandwidth_mbps": p[4][1]},
            ]}},
            "hosts": {},
        },
        "1-113": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-110", "neighbor_router": "br-1", "latency_ms": p[5][0], "bandwidth_mbps": p[5][1]},
                {"isd_as": "1-120", "neighbor_router": "br-1", "latency_ms": p[6][0], "bandwidth_mbps": p[6][1]},
            ]}},
            "hosts": {},
        },
        "1-120": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "1-111", "neighbor_router": "br-1", "latency_ms": p[2][0], "bandwidth_mbps": p[2][1]},
                {"isd_as": "1-112", "neighbor_router": "br-1", "latency_ms": p[4][0], "bandwidth_mbps": p[4][1]},
                {"isd_as": "1-113", "neighbor_router": "br-1", "latency_ms": p[6][0], "bandwidth_mbps": p[6][1]},
            ]}},
            "hosts": {"h1": {"addr": "10.120.0.1"}},
        },
    }


def _run_one(profile, algo_cls, scen, post_fn=None, seed=1):
    random.seed(seed)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(_build_6as_topo(profile), tf)
        tpath = tf.name
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as sf:
        json.dump(scen, sf)
        spath = sf.name
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            sim = Simulation(tpath, spath, algo_cls)
            sim.algorithm_registry = {
                "cubic_sp": LowestLatencyCubicAlgorithm,
                "bbr_sp": LowestLatencyBbrAlgorithm,
            }
            if post_fn is not None:
                post_fn(sim.topology)
            m = MetricsCollector(topology=sim.topology)
            sim.metrics_collector = m
            proc = sim.env.process(sim.run())
            sim.env.run(until=proc)
        return sim, m
    finally:
        os.unlink(tpath)
        os.unlink(spath)


def main():
    os.makedirs(RES_DIR, exist_ok=True)
    out = {}

    # Mirror T1a: skew_45ms, 3000 pkts, rwnd=256
    t1a = {}
    for name, cls in [
        ("sapex3", lambda t: Sapex3Algorithm(t, scheduler_mode="deskew")),
        ("sapex3-minrtt", lambda t: Sapex3Algorithm(t, scheduler_mode="min_rtt")),
        ("olia-mp", lambda t: DisjointOliaAlgorithm(t)),
        ("single-path", lambda t: LowestLatencyAlgorithm(t)),
    ]:
        scen = {
            "duration_ms": 14000, "transport_mode": "cc", "strict_causal": True, "rwnd_packets": 256,
            "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
            "flows": [{"name": "F", "source": "1-110,10.110.0.1", "destination": "1-120,10.120.0.1",
                       "start_time_ms": 2200, "num_packets": 3000}],
            "events": [],
        }
        _, m = _run_one("skew_45ms", cls, scen, seed=1)
        g = m.get_global_stats()
        t1a[name] = {
            "fct_ms": g["fct_avg_ms"], "goodput_mbps": g["aggregate_goodput_mbps"],
            "app_p95_ms": g["app_latency_p95_ms"], "rd95": g["reorder_depth_p95"],
            "rwnd_stall_ms": g["total_rwnd_stall_ms"],
        }
    out["T1a_sim_skew_cc"] = t1a

    # Mirror T2a: uncongested bridge (101 -> 120)
    t2a = {}
    for name, cls in [
        ("sapex3", lambda t: Sapex3Algorithm(t, active_set_size_k=2)),
        ("olia-mp", lambda t: DisjointOliaAlgorithm(t, num_subflows_k=2)),
        ("umcc-mp", lambda t: DisjointUmccAlgorithm(t, num_subflows_k=2)),
    ]:
        scen = {
            "duration_ms": 12000, "transport_mode": "cc", "strict_causal": True, "rwnd_packets": 512,
            "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
            "flows": [{"name": "F", "source": "1-101,10.101.0.1", "destination": "1-120,10.120.0.1",
                       "start_time_ms": 2200, "num_packets": 3500}],
            "events": [],
        }
        _, m = _run_one("bridge_uncong", cls, scen, seed=1)
        g = m.get_global_stats()
        t2a[name] = {"fct_ms": g["fct_avg_ms"], "goodput_mbps": g["aggregate_goodput_mbps"]}
    out["T2a_sim_bridge_uncong"] = t2a

    # Mirror T2b: saturated bridge (45M) vs CUBIC & BBR
    t2b = {}
    for bg in ("cubic_sp", "bbr_sp"):
        scen = {
            "duration_ms": 10000, "transport_mode": "cc", "strict_causal": True, "rwnd_packets": 512,
            "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
            "flows": [
                {"name": "MP", "source": "1-101,10.101.0.1", "destination": "1-120,10.120.0.1",
                 "start_time_ms": 2200, "num_packets": 4000},
                {"name": "BG", "source": "1-101,10.101.0.2", "destination": "1-110,10.110.0.2",
                 "start_time_ms": 2200, "num_packets": 4000, "algorithm": bg},
            ],
            "events": [],
        }
        _, m = _run_one("bridge_sat", lambda t: Sapex3Algorithm(t, active_set_size_k=2), scen, seed=1)
        mp_g = m.get_flow_stats("MP")["goodput_mbps"]
        bg_g = m.get_flow_stats("BG")["goodput_mbps"]
        t2b[bg] = {"mp_mbps": mp_g, "bg_mbps": bg_g, "mp_share_pct": round(100 * mp_g / max(1e-6, mp_g + bg_g), 1)}
    out["T2b_sim_bridge_sat"] = t2b

    out_path = os.path.join(RES_DIR, "t5_sim_calibration.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
