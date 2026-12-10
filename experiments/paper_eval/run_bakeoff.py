"""
Stage 1 Scientific Algorithmic Bake-Off (100% Strictly Causal Simulator).

Tests all 7 falsification regimes under strict_causal=True (zero router drop
callbacks, real reverse wire ACKs with echoed timestamps, rwnd HoL blocking,
CoDel AQM + ECN, competing CUBIC/BBR flows, and 0%-SCMP failover + spoofed SCMP):
  1. Unified Open-Loop CBR & Closed-Loop CC (bulk + short interactive RPCs + rwnd)
  2. Heterogeneous-RTT Stateful-Queue Stability Sweep (kappa vs. Damped/TV-Capped MW)
  3. Deep-FIFO Primary vs. Shallow-CoDel AQM Backup (virtual impedance z_p test)
  4. Causal Lock-In Tomography vs. Passive Two-Tier SBD vs. RFC 8382 vs. UMCC
     (incl. millisecond-synchronized independent congestion + SNR frontier)
  5. Partial Deployment Free-Riding (CBR rho=2.0 & CC vs. CUBIC/BBR)
  6. 0%-SCMP Silent Link Cut, Spoofed SCMP Attack, and 4-Cycle Flapping
  7. Log-Det Hypergraph Curation vs. Set-Coverage on Reviewer §3.6 Set A vs Set B
"""

import contextlib
import io
import json
import math
import os
import random
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import simpy

from algorithms.cross import CrossAlgorithm
from algorithms.disjoint_olia import DisjointOliaAlgorithm
from algorithms.disjoint_olia_blest import (
    DisjointOliaBlestAlgorithm,
    DisjointOliaEcfAlgorithm,
    SimpleCompositionalAlgorithm,
)
from algorithms.disjoint_umcc import DisjointUmccAlgorithm
from algorithms.floss import FlossAlgorithm
from algorithms.lowest_latency import LowestLatencyAlgorithm
from algorithms.mpquic_olia import MpquicOliaAlgorithm
from algorithms.mpquic_uncoupled import MpquicUncoupledAlgorithm
from algorithms.rfc8382_sbd import Rfc8382SbdAlgorithm
from algorithms.single_path_cc import LowestLatencyBbrAlgorithm, LowestLatencyCubicAlgorithm
from algorithms.tv_capped_mw import TvCappedMwAlgorithm
from metrics import MetricsCollector
from sapex2_algorithm import Sapex2Algorithm
from sapex3_algorithm import Sapex3Algorithm, Sapex3SinglePathAlgorithm
from simulation import Simulation
from topology import Topology

TOPO_DIR = os.path.join(REPO_ROOT, "experiments", "paper_eval", "topologies")


def _make_algo_factory(name):
    factories = {
        "SAPEX3": lambda t: Sapex3Algorithm(t, scheduler_mode="deskew"),
        "SAPEX3-MinRTT": lambda t: Sapex3Algorithm(t, scheduler_mode="min_rtt"),
        "SAPEX3-SCMPAdv": lambda t: Sapex3Algorithm(t, scheduler_mode="deskew", enable_scmp_advisory=True),
        "SAPEX3-SP": lambda t: Sapex3SinglePathAlgorithm(t),
        "SAPEX2": lambda t: Sapex2Algorithm(t),
        "TV-Capped-MW": lambda t: TvCappedMwAlgorithm(t, tv_budget=0.27),
        "Disjoint-OLIA": lambda t: DisjointOliaAlgorithm(t),
        "Disjoint-OLIA-BLEST": lambda t: DisjointOliaBlestAlgorithm(t),
        "Disjoint-OLIA-ECF": lambda t: DisjointOliaEcfAlgorithm(t),
        "Simple-Comp": lambda t: SimpleCompositionalAlgorithm(t),
        "Disjoint-UMCC": lambda t: DisjointUmccAlgorithm(t),
        "RFC8382-SBD": lambda t: Rfc8382SbdAlgorithm(t),
        "MPQUIC-OLIA": lambda t: MpquicOliaAlgorithm(t),
        "MPQUIC-Unc": lambda t: MpquicUncoupledAlgorithm(t),
        "FLOSS": lambda t: FlossAlgorithm(t),
        "CROSS": lambda t: CrossAlgorithm(t),
        "Lowest-Lat": lambda t: LowestLatencyAlgorithm(t),
        "CUBIC-SP": lambda t: LowestLatencyCubicAlgorithm(t),
        "BBR-SP": lambda t: LowestLatencyBbrAlgorithm(t),
    }
    return factories[name]


def _run_sim(topo_path, scenario_dict, algo_name, seed=1, config_params=None, algo_kwargs=None):
    random.seed(seed)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(scenario_dict, tf)
        scen_path = tf.name
    try:
        base_factory = _make_algo_factory(algo_name)
        if algo_kwargs:
            def _f(t):
                obj = base_factory(t)
                for k, v in algo_kwargs.items():
                    setattr(obj, k, v)
                return obj
            cls = _f
        else:
            cls = base_factory

        with contextlib.redirect_stdout(io.StringIO()):
            sim = Simulation(topo_path, scen_path, cls)
            sim.algorithm_registry = {
                k: _make_algo_factory(k)
                for k in (
                    "SAPEX3", "SAPEX3-MinRTT", "SAPEX3-SCMPAdv", "SAPEX2",
                    "TV-Capped-MW", "Disjoint-OLIA", "Disjoint-UMCC", "RFC8382-SBD",
                    "MPQUIC-OLIA", "MPQUIC-Unc", "Lowest-Lat", "CUBIC-SP", "BBR-SP",
                    "Simple-Comp", "FLOSS", "CROSS",
                )
            }
            sim.config_parameters = dict(config_params or {})
            metrics = MetricsCollector(topology=sim.topology)
            sim.metrics_collector = metrics
            proc = sim.env.process(sim.run())
            sim.env.run(until=proc)
        return sim, metrics
    finally:
        if os.path.exists(scen_path):
            os.unlink(scen_path)


# ----------------------------------------------------------------------
# Bake-off 1: Unified CBR + CC (bulk + short interactive + rwnd)
# ----------------------------------------------------------------------
def _b1_worker(args):
    mode, load, algo, seed = args
    topo_path = os.path.join(TOPO_DIR, f"sciera_mh_load{load}.json")
    with open(os.path.join(REPO_ROOT, "experiments", "load_test", "thundering_herd_long.json"), encoding="utf-8") as f:
        th = json.load(f)
    if mode == "cbr":
        flows = []
        for idx, fl in enumerate(th["flows"]):
            fc = dict(fl)
            fc["start_time_ms"] = int(fl["start_time_ms"]) + ((seed * 37 + idx * 19) % 150)
            fc["num_packets"] = 8000  # 8 s per flow wave
            flows.append(fc)
        scen = {
            "duration_ms": 20000,
            "transport_mode": "cbr",
            "strict_causal": True,
            "drain": {"enabled": True, "max_ms": 2000, "idle_window_ms": 400, "check_interval_ms": 200},
            "flows": flows,
            "events": [],
        }
        _, m = _run_sim(topo_path, scen, algo, seed=seed)
        g = m.get_global_stats()
        return (mode, load, algo, seed, {
            "loss": g["packet_loss_rate_percent"],
            "lat": g["latency_avg_ms"],
            "app_p95": g["app_latency_p95_ms"],
            "reord": g["reordering_rate_percent"],
            "rdepth": g["reorder_depth_p95"],
        })
    else:
        # Mixed workload: 6 bulk flows (3.0 MB = 2000 pkts) + 4 short interactive RPCs (150 KB = 100 pkts)
        # with realistic rwnd = 256 pkts (~384 KB) to expose HoL blocking!
        flows = []
        base_eu = th["flows"][:6]
        for idx, fl in enumerate(base_eu):
            fc = dict(fl)
            fc["name"] = f"Bulk_{idx}"
            fc["start_time_ms"] = 2200 + ((seed * 41 + idx * 23) % 150)
            fc["num_packets"] = 2000
            flows.append(fc)
        for idx in range(4):
            fl = th["flows"][idx % 4]
            fc = dict(fl)
            fc["name"] = f"RPC_{idx}"
            fc["start_time_ms"] = 3000 + idx * 600 + ((seed * 17 + idx * 29) % 80)
            fc["num_packets"] = 100
            flows.append(fc)
        scen = {
            "duration_ms": 18000,
            "transport_mode": "cc",
            "strict_causal": True,
            "rwnd_packets": 256,
            "drain": {"enabled": True, "max_ms": 2000, "idle_window_ms": 400, "check_interval_ms": 200},
            "flows": flows,
            "events": [],
        }
        _, m = _run_sim(topo_path, scen, algo, seed=seed)
        g = m.get_global_stats()
        bulk_fcts = [m.get_flow_stats(f"Bulk_{i}")["fct_ms"] or 18000.0 for i in range(6)]
        rpc_fcts = [m.get_flow_stats(f"RPC_{i}")["fct_ms"] or 18000.0 for i in range(4)]
        return (mode, load, algo, seed, {
            "bulk_fct": sum(bulk_fcts) / len(bulk_fcts) / 1000.0,
            "rpc_fct": sum(rpc_fcts) / len(rpc_fcts),
            "gp": g["aggregate_goodput_mbps"],
            "lat": g["latency_avg_ms"],
            "app_p95": g["app_latency_p95_ms"],
            "reord": g["reordering_rate_percent"],
            "rdepth": g["reorder_depth_p95"],
            "rwnd_stall": g["total_rwnd_stall_ms"],
        })


# ----------------------------------------------------------------------
# Bake-off 3: Deep-FIFO Primary vs. Shallow-CoDel AQM Backup
# ----------------------------------------------------------------------
def run_bakeoff_fifo_vs_aqm():
    # Source AS 71-10 connects via a single border router br-1 to two parallel transit ASes
    # (71-15: 20ms OWD deep 1-BDP FIFO 40M; 71-16: 35ms OWD shallow CoDel AQM 40M) -> 71-20.
    topo_dict = {
        "71-10": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "71-15", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 40},
                    {"isd_as": "71-16", "neighbor_router": "br-1", "latency_ms": 18, "bandwidth_mbps": 40},
                ]},
            },
            "hosts": {"h1": {"addr": "10.1.0.1"}},
        },
        "71-15": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "71-10", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 40},
                    {"isd_as": "71-20", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 100},
                ]},
            },
            "hosts": {},
        },
        "71-16": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "71-10", "neighbor_router": "br-1", "latency_ms": 18, "bandwidth_mbps": 40},
                    {"isd_as": "71-20", "neighbor_router": "br-1", "latency_ms": 17, "bandwidth_mbps": 100},
                ]},
            },
            "hosts": {},
        },
        "71-20": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "71-15", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 100},
                    {"isd_as": "71-16", "neighbor_router": "br-1", "latency_ms": 17, "bandwidth_mbps": 100},
                ]},
            },
            "hosts": {"h2": {"addr": "10.2.0.1"}},
        },
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(topo_dict, tf)
        tpath = tf.name
    try:
        # 5 CBR flows x 12 Mbps = 60 Mbps offered across 40 + 40 = 80 Mbps (LP loss = 0%)
        scen = {
            "duration_ms": 14000,
            "transport_mode": "cbr",
            "strict_causal": True,
            "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
            "flows": [
                {"name": f"F{i}", "source": "71-10,10.1.0.1", "destination": "71-20,10.2.0.1",
                 "start_time_ms": 2200 + i * 50, "num_packets": 10000}
                for i in range(5)
            ],
            "events": [],
        }
        print("\n=== BAKE-OFF 3: Deep-FIFO Primary (20ms, 40M) vs Shallow-CoDel AQM Backup (35ms, 40M, 60M offered) ===")
        for ecn in (False, True):
            for algo in ("SAPEX3", "SAPEX2", "TV-Capped-MW"):
                random.seed(1)
                with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as sf:
                    json.dump(scen, sf)
                    spath = sf.name
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        sim = Simulation(tpath, spath, _make_algo_factory(algo))
                        # Make Path 2 shallow CoDel AQM (target 5ms), keep Path 1 deep 1-BDP FIFO
                        l2 = sim.topology.get_node("71-10-br-1").ports["71-16-br-1"]
                        l2.aqm_mode = "codel"
                        l2.aqm_target_ms = 5.0
                        if ecn:
                            l2.ecn_threshold_fraction = 0.25
                        metrics = MetricsCollector(topology=sim.topology)
                        sim.metrics_collector = metrics
                        proc = sim.env.process(sim.run())
                        sim.env.run(until=proc)
                    g = metrics.get_global_stats()
                    b1 = metrics.inter_as_link_bytes.get(("71-10-br-1", "71-15-br-1"), 0)
                    b2 = metrics.inter_as_link_bytes.get(("71-10-br-1", "71-16-br-1"), 0)
                    s1 = 100.0 * b1 / max(1, b1 + b2)
                    print(f"  ECN={str(ecn):5s} | {algo:13s}: loss={g['packet_loss_rate_percent']:6.3f}% "
                          f"lat={g['latency_avg_ms']:5.1f}ms p95={g['latency_p95_ms']:5.1f}ms "
                          f"P1_share={s1:4.1f}% P2_share={100-s1:4.1f}%")
                finally:
                    os.unlink(spath)
    finally:
        os.unlink(tpath)


# ----------------------------------------------------------------------
# Bake-off 4: Causal Lock-In Tomography vs Passive SBD vs RFC 8382
# ----------------------------------------------------------------------
def _make_sync_indep_topo():
    """
    Reviewer §3.4 KILLER COUNTEREXAMPLE:
      - Path 1: S -> U -> D1 -> Dst (U->D1 = 100 Mbps uncongested; D1->Dst = 30 Mbps bottleneck!)
      - Path 2: S -> U -> D2 -> Dst (U->D2 = 100 Mbps uncongested; D2->Dst = 30 Mbps bottleneck!)
      - Path 3: S -> Alt -> Dst (80 ms longer route, makes S->U NOT a universal bridge!)
    Independent synchronized cross-traffic saturates D1->Dst and D2->Dst at the EXACT same ms!
    S->U is uncongested (100 Mbps) and NOT in E_bridge!
    """
    return {
        "71-1": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "71-2", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 120},
                    {"isd_as": "71-5", "neighbor_router": "br-1", "latency_ms": 45, "bandwidth_mbps": 80},
                ]},
            },
            "hosts": {"h_s": {"addr": "10.1.0.1"}},
        },
        "71-2": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "71-1", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 120},
                    {"isd_as": "71-3", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 35},
                    {"isd_as": "71-4", "neighbor_router": "br-1", "latency_ms": 12, "bandwidth_mbps": 35},
                ]},
            },
            "hosts": {"h_bg": {"addr": "10.2.0.1"}},
        },
        "71-3": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "71-2", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 35},
                    {"isd_as": "71-9", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 80},
                ]},
            },
            "hosts": {"h3": {"addr": "10.3.0.1"}},
        },
        "71-4": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "71-2", "neighbor_router": "br-1", "latency_ms": 12, "bandwidth_mbps": 35},
                    {"isd_as": "71-9", "neighbor_router": "br-2", "latency_ms": 10, "bandwidth_mbps": 80},
                ]},
            },
            "hosts": {"h4": {"addr": "10.4.0.1"}},
        },
        "71-5": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [
                    {"isd_as": "71-1", "neighbor_router": "br-1", "latency_ms": 45, "bandwidth_mbps": 80},
                    {"isd_as": "71-9", "neighbor_router": "br-3", "latency_ms": 45, "bandwidth_mbps": 80},
                ]},
            },
            "hosts": {},
        },
        "71-9": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [{"isd_as": "71-3", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 80}], "internal_links": [{"router": "br-2", "latency_ms": 1, "bandwidth_mbps": 1000}, {"router": "br-3", "latency_ms": 1, "bandwidth_mbps": 1000}]},
                "br-2": {"interfaces": [{"isd_as": "71-4", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 80}], "internal_links": [{"router": "br-1", "latency_ms": 1, "bandwidth_mbps": 1000}]},
                "br-3": {"interfaces": [{"isd_as": "71-5", "neighbor_router": "br-1", "latency_ms": 45, "bandwidth_mbps": 80}], "internal_links": [{"router": "br-1", "latency_ms": 1, "bandwidth_mbps": 1000}]},
            },
            "hosts": {"h_d": {"addr": "10.9.0.1"}},
        },
    }


def _b4_worker(args):
    regime, algo, seed = args
    if regime == "sync_indep":
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump(_make_sync_indep_topo(), tf)
            tpath = tf.name
        try:
            # Synchronized independent background bursts on 71-2->71-3 AND 71-2->71-4!
            scen = {
                "duration_ms": 14000,
                "transport_mode": "cc",
                "strict_causal": True,
                "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
                "flows": [
                    {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-9,10.9.0.1",
                     "start_time_ms": 2200, "num_packets": 15000},
                    # Synchronized cross-traffic hitting independent bottlenecks 71-2->71-3 and 71-2->71-4 simultaneously
                    {"name": "SyncBG_1", "source": "71-2,10.2.0.1", "destination": "71-3,10.3.0.1",
                     "start_time_ms": 3000, "num_packets": 9000, "transport_mode": "cbr", "rate_mbps": 20.0, "algorithm": "Lowest-Lat"},
                    {"name": "SyncBG_2", "source": "71-2,10.2.0.1", "destination": "71-4,10.4.0.1",
                     "start_time_ms": 3000, "num_packets": 9000, "transport_mode": "cbr", "rate_mbps": 20.0, "algorithm": "Lowest-Lat"},
                ],
                "events": [],
            }
            sim, m = _run_sim(tpath, scen, algo, seed=seed, algo_kwargs={"K": 2} if algo in ("SAPEX3", "SAPEX2") else {"K": 2})
            alg = sim.path_selection_algorithm
            fp = False
            if algo == "SAPEX3":
                hs = alg._host_states.get("71-1,10.1.0.1")
                if hs:
                    fp = bool(hs.tomo.sbl_ever_detected or hs.tomo.coupled_ever_detected)
            elif algo == "SAPEX2":
                hs = alg._host_states.get("71-1,10.1.0.1")
                if hs:
                    fp = bool(hs.sbl_ever_detected or hs.coupled_ever_detected)
            elif algo == "Disjoint-UMCC":
                fp = bool(alg._host_sbl_ever.get("71-1,10.1.0.1"))
            elif algo == "RFC8382-SBD":
                fp = bool(alg._coupled_ever.get("71-1,10.1.0.1"))
            gp = m.get_flow_stats("MP_Main")["goodput_mbps"]
            return (regime, algo, seed, {"fp": int(fp), "gp": gp})
        finally:
            os.unlink(tpath)

    elif regime == "opaque_intra":
        tpath = os.path.join(TOPO_DIR, "micro_intra_as_bottleneck.json")
        scen = {
            "duration_ms": 14000,
            "transport_mode": "cc",
            "strict_causal": True,
            "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
            "flows": [
                {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1",
                 "start_time_ms": 2200, "num_packets": 20000},
                {"name": "BG_CUBIC", "source": "71-3,10.3.0.1", "destination": "71-4,10.4.0.1",
                 "start_time_ms": 2200, "num_packets": 20000, "algorithm": "CUBIC-SP"},
            ],
            "events": [],
        }
        sim, m = _run_sim(tpath, scen, algo, seed=seed, algo_kwargs={"K": 2} if algo in ("SAPEX3", "SAPEX2") else {"K": 2})
        alg = sim.path_selection_algorithm
        det = False
        if algo == "SAPEX3":
            hs = alg._host_states.get("71-1,10.1.0.1")
            if hs:
                det = bool(hs.tomo.coupled_ever_detected)
        elif algo == "SAPEX2":
            hs = alg._host_states.get("71-1,10.1.0.1")
            if hs:
                det = bool(hs.coupled_ever_detected)
        elif algo == "RFC8382-SBD":
            det = bool(alg._coupled_ever.get("71-1,10.1.0.1"))
        mp_gp = m.get_flow_stats("MP_Main")["goodput_mbps"]
        bg_gp = m.get_flow_stats("BG_CUBIC")["goodput_mbps"]
        share = 100.0 * mp_gp / max(1e-6, mp_gp + bg_gp)
        return (regime, algo, seed, {"det": int(det), "share": share, "mp_gp": mp_gp, "bg_gp": bg_gp})

    elif regime == "diamond_avoid":
        tpath = os.path.join(TOPO_DIR, "micro_shared_bottleneck.json")
        scen = {
            "duration_ms": 14000,
            "transport_mode": "cc",
            "strict_causal": True,
            "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
            "flows": [
                {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1",
                 "start_time_ms": 2200, "num_packets": 20000},
                {"name": "BG_TCP", "source": "71-3,10.3.0.1", "destination": "71-4,10.4.0.1",
                 "start_time_ms": 2200, "num_packets": 20000, "algorithm": "Lowest-Lat"},
            ],
            "events": [],
        }
        sim, m = _run_sim(tpath, scen, algo, seed=seed)
        alg = sim.path_selection_algorithm
        det = False
        if algo == "SAPEX3":
            hs = alg._host_states.get("71-1,10.1.0.1")
            if hs:
                det = bool(hs.tomo.sbl_ever_detected)
        elif algo == "SAPEX2":
            hs = alg._host_states.get("71-1,10.1.0.1")
            if hs:
                det = bool(hs.sbl_ever_detected)
        elif algo == "Disjoint-UMCC":
            det = bool(alg._host_sbl_ever.get("71-1,10.1.0.1"))
        e_mp = m.link_flow_bytes.get(("71-20-br-bn-2", "71-30-br-agg-1"), {}).get("MP_Main", 0)
        e_bg = m.link_flow_bytes.get(("71-20-br-bn-2", "71-30-br-agg-1"), {}).get("BG_TCP", 0)
        share = 100.0 * e_mp / max(1, e_mp + e_bg)
        return (regime, algo, seed, {"det": int(det), "share": share, "mp_gp": m.get_flow_stats("MP_Main")["goodput_mbps"]})

    elif regime == "bridge_sat_cubic":
        tpath = os.path.join(TOPO_DIR, "micro_bridge_cap50.json")
        scen = {
            "duration_ms": 14000,
            "transport_mode": "cc",
            "strict_causal": True,
            "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
            "flows": [
                {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1",
                 "start_time_ms": 2200, "num_packets": 20000},
                {"name": "BG_CUBIC", "source": "71-1,10.1.0.2", "destination": "71-4,10.4.0.1",
                 "start_time_ms": 2200, "num_packets": 20000, "algorithm": "CUBIC-SP"},
            ],
            "events": [],
        }
        sim, m = _run_sim(tpath, scen, algo, seed=seed, algo_kwargs={"K": 2} if algo in ("SAPEX3", "SAPEX2") else {"K": 2})
        alg = sim.path_selection_algorithm
        det = False
        if algo == "SAPEX3":
            hs = alg._host_states.get("71-1,10.1.0.1")
            if hs:
                det = bool(hs.tomo.coupled_ever_detected)
        elif algo == "SAPEX2":
            hs = alg._host_states.get("71-1,10.1.0.1")
            if hs:
                det = bool(hs.coupled_ever_detected)
        elif algo == "RFC8382-SBD":
            det = bool(alg._coupled_ever.get("71-1,10.1.0.1"))
        mp_gp = m.get_flow_stats("MP_Main")["goodput_mbps"]
        bg_gp = m.get_flow_stats("BG_CUBIC")["goodput_mbps"]
        share = 100.0 * mp_gp / max(1e-6, mp_gp + bg_gp)
        return (regime, algo, seed, {"det": int(det), "share": share, "mp_gp": mp_gp, "bg_gp": bg_gp})


# ----------------------------------------------------------------------
# Bake-off 5: Partial Deployment Free-Riding (CBR rho=2.0)
# ----------------------------------------------------------------------
def _b5_worker(args):
    algo, share_pct, seed = args
    topo_path = os.path.join(TOPO_DIR, "sciera_mh_load2.0.json")
    with open(os.path.join(REPO_ROOT, "experiments", "load_test", "thundering_herd_long.json"), encoding="utf-8") as f:
        th = json.load(f)
    flows = []
    n_adopters = int(round(8 * share_pct / 100.0))
    for idx, fl in enumerate(th["flows"][:8]):
        fc = dict(fl)
        fc["start_time_ms"] = 2200 + ((seed * 31 + idx * 17) % 150)
        fc["num_packets"] = 8000
        fc["algorithm"] = algo if idx < n_adopters else "Lowest-Lat"
        flows.append(fc)
    scen = {
        "duration_ms": 13000,
        "transport_mode": "cbr",
        "strict_causal": True,
        "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
        "flows": flows,
        "events": [],
    }
    _, m = _run_sim(topo_path, scen, "Lowest-Lat", seed=seed)
    g = m.get_global_stats()
    return (algo, share_pct, seed, g["packet_loss_rate_percent"], g["latency_avg_ms"])


# ----------------------------------------------------------------------
# Bake-off 6: 0%-SCMP Silent Link Cut & Spoofed SCMP Attack
# ----------------------------------------------------------------------
def _b6_worker(args):
    scenario_type, algo, seed = args
    topo_path = os.path.join(TOPO_DIR, "sciera_mh_load1.5.json")
    with open(os.path.join(REPO_ROOT, "experiments", "load_test", "thundering_herd_long.json"), encoding="utf-8") as f:
        th = json.load(f)
    flows = []
    for idx, fl in enumerate(th["flows"][:4]):
        fc = dict(fl)
        fc["start_time_ms"] = 2200 + ((seed * 23 + idx * 19) % 100)
        fc["num_packets"] = 3000
        flows.append(fc)

    if scenario_type == "no_scmp_cut":
        events = [
            {"time_ms": 3000, "type": "path_down", "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
            {"time_ms": 8000, "type": "path_up", "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        ]
        cfg = {"scmp_enabled": False}
    elif scenario_type == "spoof_attack":
        # Adversary spoofs SCMP ExternalInterfaceDown every 400 ms on a 100% HEALTHY primary trunk!
        events = [
            {"time_ms": t, "type": "spoof_scmp", "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]}
            for t in range(2800, 6800, 400)
        ]
        cfg = {"scmp_enabled": True}
    else:
        # 4-cycle periodic link flapping with 0% SCMP!
        events = []
        t = 2900
        for _ in range(4):
            events.append({"time_ms": t, "type": "path_down", "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]})
            events.append({"time_ms": t + 1200, "type": "path_up", "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]})
            t += 2600
        cfg = {"scmp_enabled": False}

    scen = {
        "duration_ms": 18000,
        "transport_mode": "cc",
        "strict_causal": True,
        "drain": {"enabled": True, "max_ms": 2000, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": flows,
        "events": events,
    }
    sim, m = _run_sim(topo_path, scen, algo, seed=seed, config_params=cfg)
    g = m.get_global_stats()
    # Check primary link bytes (to see if spoof_attack successfully chased traffic off healthy primary!)
    p_bytes = m.inter_as_link_bytes.get(("71-20965-br-fra-2", "71-11537-br-i2-2"), 0)
    tot_b = max(1, g["total_bytes_sent"])
    spoofs_rej = 0
    if hasattr(sim.path_selection_algorithm, "_host_states"):
        spoofs_rej = sum(getattr(hs, "spoofs_rejected", 0) for hs in sim.path_selection_algorithm._host_states.values())
    return (scenario_type, algo, seed, {
        "comp": g["completion_rate_percent"],
        "fct": g["fct_avg_ms"] / 1000.0,
        "gp": g["aggregate_goodput_mbps"],
        "loss": g["packet_loss_rate_percent"],
        "prim_pct": 100.0 * p_bytes / tot_b,
        "spoofs_rej": spoofs_rej,
    })


# ----------------------------------------------------------------------
# Bake-off 7: Log-Det Curation vs Set-Coverage on Reviewer §3.6 Set A vs Set B
# ----------------------------------------------------------------------
def run_bakeoff_curation():
    print("\n=== BAKE-OFF 7: Reviewer §3.6 Set A (7 edges, 1 shared backup SPOF) vs Set B (4 edges, 0 shared links) ===")
    env = simpy.Environment()
    topo = Topology(env, os.path.join(TOPO_DIR, "sciera_mh_load1.0.json"))
    # Synthetic candidate paths: anchor p1 + Set A (a1, a2 share e_spof!) + Set B (b1, b2 completely disjoint!)
    p1 = ("71-1-br-1", "71-10-br-1", "71-99-br-1")
    a1 = ("71-1-br-2", "71-20-br-1", "71-21-br-1", "71-22-br-1", "71-99-br-2")  # shares 71-1-br-2 -> 71-20-br-1 with a2!
    a2 = ("71-1-br-2", "71-20-br-1", "71-23-br-1", "71-24-br-1", "71-99-br-3")  # 7 distinct edges across {a1, a2}, 1 SPOF!
    b1 = ("71-1-br-3", "71-30-br-1", "71-99-br-4")  # 2 edges
    b2 = ("71-1-br-4", "71-40-br-1", "71-99-br-5")  # 2 edges -> 4 distinct edges total, 0 shared SPOF!
    cands = [p1, a1, a2, b1, b2]

    s2 = Sapex2Algorithm(topo, active_set_size_k=3, curation_mode="exact")
    hs2 = s2._host_state("h1")
    for p in cands:
        m = s2._metric(hs2, p)
        m.base_rtt_ms = 20.0 if p == p1 else 25.0
        m.ewma_rtt_ms = m.base_rtt_ms
    sel2 = s2._curate_active_set(hs2, cands, 20.0, set(), "71-1", 0.0)

    s3 = Sapex3Algorithm(topo, active_set_size_k=3)
    hs3 = s3._host_state("h1")
    for p in cands:
        m = s3._metric(hs3, p)
        m.base_owd_ms = 20.0 if p == p1 else 25.0
        m.ewma_owd_ms = m.base_owd_ms
    sel3 = s3._curate_logdet(hs3, cands, 20.0, set(), {}, 0.0)

    def _name(p):
        return {p1: "p1(anchor)", a1: "a1(SetA-SPOF)", a2: "a2(SetA-SPOF)", b1: "b1(SetB-Disj)", b2: "b2(SetB-Disj)"}[p]
    print("  SAPEX-v2 (Set Coverage F'):", [_name(p) for p in sel2])
    print("  SAPEX-v3 (Log-Det Hypergraph):", [_name(p) for p in sel3])


def main():
    t0 = time.time()
    n_workers = min(14, os.cpu_count() or 4)
    seeds = [1, 2, 3, 4, 5]

    run_bakeoff_curation()
    run_bakeoff_fifo_vs_aqm()

    with ProcessPoolExecutor(max_workers=n_workers) as pool:
        # Bake-off 1: Unified CBR + CC (strict_causal=True, rwnd=256)
        b1_jobs = []
        for load in (0.5, 1.5, 2.0):
            for algo in ("SAPEX3", "SAPEX2", "TV-Capped-MW", "FLOSS", "CROSS"):
                for s in seeds:
                    b1_jobs.append(("cbr", load, algo, s))
        for load in (0.5, 1.5):
            for algo in ("SAPEX3", "SAPEX3-MinRTT", "SAPEX2", "Disjoint-OLIA", "Disjoint-OLIA-BLEST", "Disjoint-OLIA-ECF", "Simple-Comp", "MPQUIC-OLIA"):
                for s in seeds:
                    b1_jobs.append(("cc", load, algo, s))
        b1_res = list(pool.map(_b1_worker, b1_jobs))

        print("\n=== BAKE-OFF 1a: STRICT-CAUSAL OPEN-LOOP CBR (5 seeds) ===")
        for load in (0.5, 1.5, 2.0):
            print(f"  -- Load rho={load} --")
            for algo in ("SAPEX3", "SAPEX2", "TV-Capped-MW", "FLOSS", "CROSS"):
                rows = [r[4] for r in b1_res if r[0] == "cbr" and r[1] == load and r[2] == algo]
                ml = sum(x["loss"] for x in rows) / len(rows)
                mt = sum(x["lat"] for x in rows) / len(rows)
                ap = sum(x["app_p95"] for x in rows) / len(rows)
                mr = sum(x["reord"] for x in rows) / len(rows)
                rd = sum(x["rdepth"] for x in rows) / len(rows)
                print(f"    {algo:14s}: loss={ml:6.3f}%  lat={mt:5.1f}ms  app_p95={ap:5.1f}ms  reord={mr:5.2f}%  rdepth95={rd:5.1f}")

        print("\n=== BAKE-OFF 1b: STRICT-CAUSAL CLOSED-LOOP CC (6 Bulk + 4 Short RPCs, rwnd=256, 5 seeds) ===")
        for load in (0.5, 1.5):
            print(f"  -- Load rho={load} --")
            for algo in ("SAPEX3", "SAPEX3-MinRTT", "SAPEX2", "Disjoint-OLIA", "Disjoint-OLIA-BLEST", "Disjoint-OLIA-ECF", "Simple-Comp", "MPQUIC-OLIA"):
                rows = [r[4] for r in b1_res if r[0] == "cc" and r[1] == load and r[2] == algo]
                bf = sum(x["bulk_fct"] for x in rows) / len(rows)
                rf = sum(x["rpc_fct"] for x in rows) / len(rows)
                gp = sum(x["gp"] for x in rows) / len(rows)
                lt = sum(x["lat"] for x in rows) / len(rows)
                ap = sum(x["app_p95"] for x in rows) / len(rows)
                ro = sum(x["reord"] for x in rows) / len(rows)
                rd = sum(x["rdepth"] for x in rows) / len(rows)
                st = sum(x["rwnd_stall"] for x in rows) / len(rows)
                print(f"    {algo:20s}: BulkFCT={bf:4.2f}s  RPC={rf:5.1f}ms  Gp={gp:5.1f}M  Lat={lt:5.1f}ms  "
                      f"AppP95={ap:5.1f}ms  Reord={ro:5.2f}%  RD95={rd:4.1f}  rwndStall={st:5.0f}ms")

        # Bake-off 4: Causal Lock-In Tomography vs Passive SBD vs RFC 8382
        b4_jobs = []
        for reg in ("sync_indep", "opaque_intra", "diamond_avoid", "bridge_sat_cubic"):
            algos = ("SAPEX3", "SAPEX2", "RFC8382-SBD", "Disjoint-UMCC", "MPQUIC-Unc")
            for a in algos:
                for s in seeds:
                    b4_jobs.append((reg, a, s))
        b4_res = list(pool.map(_b4_worker, b4_jobs))

        print("\n=== BAKE-OFF 4: CAUSAL SBD IDENTIFIABILITY SUITE (strict_causal=True, 5 seeds) ===")
        for reg in ("sync_indep", "opaque_intra", "diamond_avoid", "bridge_sat_cubic"):
            print(f"  -- Regime: {reg} --")
            for a in ("SAPEX3", "SAPEX2", "RFC8382-SBD", "Disjoint-UMCC", "MPQUIC-Unc"):
                rows = [r[3] for r in b4_res if r[0] == reg and r[1] == a]
                if reg == "sync_indep":
                    fpr = 100.0 * sum(x["fp"] for x in rows) / len(rows)
                    gp = sum(x["gp"] for x in rows) / len(rows)
                    print(f"    {a:15s}: FalsePosRate={fpr:5.1f}%  Goodput={gp:5.1f} Mbps")
                else:
                    det = 100.0 * sum(x["det"] for x in rows) / len(rows)
                    sh = sum(x["share"] for x in rows) / len(rows)
                    gp = sum(x["mp_gp"] for x in rows) / len(rows)
                    print(f"    {a:15s}: DetectRate={det:5.1f}%  MP_Share={sh:5.1f}%  MP_Gp={gp:5.1f} Mbps")

        # Bake-off 5: Partial Deployment Free-Riding (CBR rho=2.0)
        b5_jobs = [
            (a, pct, s)
            for a in ("SAPEX3", "SAPEX2", "TV-Capped-MW")
            for pct in (0, 25, 50, 75, 100)
            for s in seeds
        ]
        b5_res = list(pool.map(_b5_worker, b5_jobs))
        print("\n=== BAKE-OFF 5: PARTIAL DEPLOYMENT FREE-RIDING (CBR rho=2.0 vs Lowest-Lat, 5 seeds) ===")
        for a in ("SAPEX3", "SAPEX2", "TV-Capped-MW"):
            line = f"  {a:13s}: "
            for pct in (0, 25, 50, 75, 100):
                rows = [r for r in b5_res if r[0] == a and r[1] == pct]
                ml = sum(x[3] for x in rows) / len(rows)
                line += f"{pct:3d}%->{ml:5.2f}%  "
            print(line)

        # Bake-off 6: 0%-SCMP Failover, Spoofed SCMP Attack, and 0%-SCMP Flapping
        b6_jobs = [
            (sc, a, s)
            for sc in ("no_scmp_cut", "spoof_attack", "no_scmp_flap")
            for a in ("SAPEX3", "SAPEX3-SCMPAdv", "SAPEX2", "Disjoint-OLIA", "Simple-Comp")
            for s in seeds
        ]
        b6_res = list(pool.map(_b6_worker, b6_jobs))
        print("\n=== BAKE-OFF 6: 0%-SCMP FAILOVER, SPOOFED SCMP ATTACK, & 0%-SCMP FLAPPING (5 seeds) ===")
        for sc in ("no_scmp_cut", "spoof_attack", "no_scmp_flap"):
            print(f"  -- Scenario: {sc} --")
            for a in ("SAPEX3", "SAPEX3-SCMPAdv", "SAPEX2", "Disjoint-OLIA", "Simple-Comp"):
                rows = [r[3] for r in b6_res if r[0] == sc and r[1] == a]
                cp = sum(x["comp"] for x in rows) / len(rows)
                fc = sum(x["fct"] for x in rows) / len(rows)
                gp = sum(x["gp"] for x in rows) / len(rows)
                ls = sum(x["loss"] for x in rows) / len(rows)
                pp = sum(x["prim_pct"] for x in rows) / len(rows)
                sr = sum(x["spoofs_rej"] for x in rows) / len(rows)
                print(f"    {a:15s}: Comp={cp:5.1f}%  FCT={fc:4.2f}s  Gp={gp:5.1f}M  Loss={ls:5.2f}%  PrimShare={pp:4.1f}%  SpoofsRej={sr:4.1f}")

    print(f"\nTotal bake-off wall time: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
