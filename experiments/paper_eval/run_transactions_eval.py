"""
Comprehensive IEEE Transactions Strictly-Causal Evaluation Suite for SAPEX-v3.

Every experiment runs with strict_causal=True (zero router drop callbacks, real
reverse wire ACKs with echoed receiver timestamps, RFC 9002 PN-gap + PTO causal
loss detection, rwnd HoL blocking, CoDel AQM + ECN, competing RFC 8312 CUBIC &
BBR single-path flows, and 0%-SCMP data-plane-first failover).

Suites (designed to parallelize cleanly across up to 256 cores):
  E1: Intercontinental Load Sweep (CBR + Mixed Bulk/Interactive CC, rwnd=256,
      20 paired seeds + paired-difference CIs + Unconstrained & K=3 LP bounds)
  E2: Stateful-Queue Heterogeneous-RTT Stability Frontier (universal kappa sweep
      + matched-slew comparison + Deep-FIFO vs Shallow-CoDel AQM + Reverse-Path Congestion)
  E3: Causal Active Lock-In Bottleneck Tomography (5-regime 20-seed confusion matrix
      vs SAPEX-v2/RFC8382/UMCC + CUBIC/BBR bridge & intra-AS coexistence +
      SNR detectability frontier + Non-Transitivity verification)
  E4: Leave-One-Out Ablation, Log-Det vs Set-Coverage/Min-Overlap Curation (incl.
      correlated dual-link failures), and 5-Parameter Sensitivity Sweeps
  E5: Data-Plane-First 0%-SCMP Failover, Forged Unauthenticated SCMP Attack,
      and 0%-SCMP 4-Cycle Link Flapping (20 paired seeds)
  E6: Incremental Deployment & Strategic Free-Riding Coexistence (CBR rho=2.0
      and CC rho=1.5 vs CUBIC, BBR, Legacy AIMD, and MPQUIC-OLIA, 20 seeds)
  E7: Multi-ISD Scalability (20-150 ASes, 16-128 flows, D & |P| sweeps, 10 seeds)
      + Direct Simulator-to-Real-SCION-Testbed Calibration
"""

import contextlib
import csv
import io
import json
import math
import os
import random
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from scipy.optimize import linprog

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from algorithms.cross import CrossAlgorithm
from algorithms.disjoint_olia import DisjointOliaAlgorithm
from algorithms.disjoint_olia_blest import (
    DisjointOliaBlestAlgorithm,
    DisjointOliaEcfAlgorithm,
    SimpleCompositionalAlgorithm,
)
from algorithms.disjoint_umcc import DisjointUmccAlgorithm
from algorithms.dynamic_min_rtt import DynamicMinRttAlgorithm
from algorithms.floss import FlossAlgorithm
from algorithms.lowest_latency import LowestLatencyAlgorithm
from algorithms.mpquic_olia import MpquicOliaAlgorithm
from algorithms.mpquic_uncoupled import MpquicUncoupledAlgorithm
from algorithms.rfc8382_sbd import Rfc8382SbdAlgorithm
from algorithms.single_path_cc import LowestLatencyBbrAlgorithm, LowestLatencyCubicAlgorithm
from algorithms.static_ecmp import StaticEcmpAlgorithm
from algorithms.tv_capped_mw import TvCappedMwAlgorithm
from experiments.paper_eval.lp_optimum import solve_mcf_lp
from metrics import MetricsCollector
from sapex2_algorithm import Sapex2Algorithm, Sapex2SinglePathAlgorithm
from sapex3_algorithm import Sapex3Algorithm, Sapex3SinglePathAlgorithm
from simulation import Simulation

TOPO_DIR = os.path.join(REPO_ROOT, "experiments", "paper_eval", "topologies")
RES_DIR = os.path.join(REPO_ROOT, "experiments", "paper_eval", "results_v3")
TH_PATH = os.path.join(REPO_ROOT, "experiments", "load_test", "thundering_herd_long.json")


def _factory(name):
    return {
        "SAPEX3": lambda t: Sapex3Algorithm(t, scheduler_mode="deskew"),
        "SAPEX3-MinRTT": lambda t: Sapex3Algorithm(t, scheduler_mode="min_rtt"),
        "SAPEX3-SCMPAdv": lambda t: Sapex3Algorithm(t, scheduler_mode="deskew", enable_scmp_advisory=True),
        "SAPEX3-SP": lambda t: Sapex3SinglePathAlgorithm(t),
        "SAPEX3-NoLogDet": lambda t: Sapex3Algorithm(t, scheduler_mode="deskew", enable_logdet_curation=False),
        "SAPEX3-NoWFGate": lambda t: Sapex3Algorithm(t, scheduler_mode="deskew", enable_waterfilling_gate=False),
        "SAPEX3-NoSlew": lambda t: Sapex3Algorithm(t, scheduler_mode="deskew", b_slew=1.0),
        "SAPEX3-NoTomo": lambda t: Sapex3Algorithm(t, scheduler_mode="deskew", enable_lockin_tomography=False),
        "SAPEX2": lambda t: Sapex2Algorithm(t),
        "SAPEX2-SP": lambda t: Sapex2SinglePathAlgorithm(t),
        "TV-Capped-MW": lambda t: TvCappedMwAlgorithm(t, tv_budget=0.22),
        "Undamped-Matched": lambda t: Sapex2Algorithm(t, step_alpha=1.0, eta=0.28),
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
        "Static-ECMP": lambda t: StaticEcmpAlgorithm(t),
        "Dyn-MinRTT": lambda t: DynamicMinRttAlgorithm(t),
        "Lowest-Lat": lambda t: LowestLatencyAlgorithm(t),
        "CUBIC-SP": lambda t: LowestLatencyCubicAlgorithm(t),
        "BBR-SP": lambda t: LowestLatencyBbrAlgorithm(t),
    }[name]


_REG_NAMES = (
    "SAPEX3", "SAPEX3-MinRTT", "SAPEX3-SCMPAdv", "SAPEX3-SP",
    "SAPEX2", "TV-Capped-MW", "Disjoint-OLIA", "Disjoint-UMCC",
    "RFC8382-SBD", "MPQUIC-OLIA", "MPQUIC-Unc", "Simple-Comp",
    "FLOSS", "CROSS", "Static-ECMP", "Dyn-MinRTT", "Lowest-Lat",
    "CUBIC-SP", "BBR-SP",
)


def _run_sim(topo_path, scen, algo_name, seed=1, cfg=None, algo_attrs=None, post_topo_fn=None):
    random.seed(seed)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(scen, tf)
        spath = tf.name
    try:
        base_f = _factory(algo_name)
        def _cls(t):
            obj = base_f(t)
            if algo_attrs:
                for k, v in algo_attrs.items():
                    setattr(obj, k, v)
                    if k == "K":
                        if hasattr(obj, "active_set_size_k"):
                            setattr(obj, "active_set_size_k", v)
                        if hasattr(obj, "k"):
                            setattr(obj, "k", v)
            return obj

        with contextlib.redirect_stdout(io.StringIO()):
            sim = Simulation(topo_path, spath, _cls)
            sim.algorithm_registry = {k: _factory(k) for k in _REG_NAMES}
            sim.config_parameters = dict(cfg or {})
            if post_topo_fn is not None:
                post_topo_fn(sim.topology)
            m = MetricsCollector(topology=sim.topology)
            sim.metrics_collector = m
            proc = sim.env.process(sim.run())
            sim.env.run(until=proc)
        return sim, m
    finally:
        if os.path.exists(spath):
            os.unlink(spath)


def _mean_ci95(vals):
    n = len(vals)
    if n == 0:
        return 0.0, 0.0
    mu = sum(vals) / n
    if n < 2:
        return mu, 0.0
    sd = statistics.stdev(vals)
    t_crit = 2.093 if n == 20 else (2.262 if n == 10 else 1.96)
    return mu, t_crit * sd / math.sqrt(n)


def _write_csv(path, rows):
    if not rows:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    keys = list(rows[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


# ======================================================================
# E1: Intercontinental Load Sweep (CBR + Mixed Bulk/RPC CC, rwnd=256)
# ======================================================================

def _e1_worker(args):
    mode, load, algo, seed = args
    topo_path = os.path.join(TOPO_DIR, f"sciera_mh_load{load}.json")
    with open(TH_PATH, encoding="utf-8") as f:
        th = json.load(f)
    if mode == "cbr":
        flows = []
        for idx, fl in enumerate(th["flows"]):
            fc = dict(fl)
            fc["start_time_ms"] = int(fl["start_time_ms"]) + ((seed * 37 + idx * 19) % 150)
            fc["num_packets"] = 8000
            fc["deadline_ms"] = 220.0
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
        fstat = m.get_fairness_stats()
        return {
            "mode": mode, "load": load, "algo": algo, "seed": seed,
            "loss_pct": g["packet_loss_rate_percent"],
            "lat_ms": g["latency_avg_ms"],
            "lat_p95_ms": g["latency_p95_ms"],
            "app_p95_ms": g["app_latency_p95_ms"],
            "reord_pct": g["reordering_rate_percent"],
            "rdepth_p95": g["reorder_depth_p95"],
            "deadline_miss_pct": g["deadline_miss_rate_percent"],
            "goodput_mbps": g["aggregate_goodput_mbps"],
            "jfi": fstat["global_jfi"],
            "unaccounted": g["total_packets_unaccounted"],
        }
    else:
        flows = []
        for idx, fl in enumerate(th["flows"][:6]):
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
        fstat = m.get_fairness_stats()
        bulk_fcts = sorted([m.get_flow_stats(f"Bulk_{i}")["fct_ms"] or 18000.0 for i in range(6)])
        rpc_fcts = sorted([m.get_flow_stats(f"RPC_{i}")["fct_ms"] or 18000.0 for i in range(4)])
        return {
            "mode": mode, "load": load, "algo": algo, "seed": seed,
            "bulk_fct_s": sum(bulk_fcts) / len(bulk_fcts) / 1000.0,
            "bulk_p95_s": bulk_fcts[-1] / 1000.0,
            "rpc_fct_ms": sum(rpc_fcts) / len(rpc_fcts),
            "rpc_p95_ms": rpc_fcts[-1],
            "goodput_mbps": g["aggregate_goodput_mbps"],
            "lat_ms": g["latency_avg_ms"],
            "app_p95_ms": g["app_latency_p95_ms"],
            "app_p99_ms": g["app_latency_p99_ms"],
            "reord_pct": g["reordering_rate_percent"],
            "rdepth_p95": g["reorder_depth_p95"],
            "rwnd_stall_ms": g["total_rwnd_stall_ms"],
            "jfi": fstat["global_jfi"],
            "comp_pct": g["completion_rate_percent"],
            "unaccounted": g["total_packets_unaccounted"],
        }


# ======================================================================
# E2: Stability Frontier, FIFO vs CoDel AQM, & Reverse-Path Congestion
# ======================================================================

def _e2a_worker(args):
    algo, d_ms, param_val = args
    topo_path = os.path.join(TOPO_DIR, f"micro_parallel_d{d_ms}.json")
    # 12 lockstep CBR flows at 12 Mbps = 144 Mbps across 3x60 = 180 Mbps heterogeneous-RTT trunks
    flows = [
        {"name": f"S{i}", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1",
         "start_time_ms": 2200, "num_packets": 9000}
        for i in range(12)
    ]
    scen = {
        "duration_ms": 12000,
        "transport_mode": "cbr",
        "strict_causal": True,
        "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
        "flows": flows,
        "events": [],
    }
    attrs = {"T_round": 200, "epoch_desync_fraction": 0.0, "cbr_burst_packets": 10, "record_weight_history": True}
    if algo == "SAPEX3":
        attrs["kappa"] = param_val
        attrs["enable_lockin_tomography"] = False
    elif algo == "SAPEX3-NoSlew":
        attrs["kappa"] = param_val
        attrs["b_slew"] = 1.0
        attrs["enable_lockin_tomography"] = False
    elif algo == "SAPEX2":
        attrs["eta"] = param_val / 0.35
        attrs["step_alpha"] = 0.35
    elif algo == "TV-Capped-MW":
        attrs["eta"] = param_val / 0.35
        attrs["tv_budget"] = 0.22
    elif algo == "Undamped-Matched":
        attrs["eta"] = param_val
        attrs["step_alpha"] = 1.0

    sim, m = _run_sim(topo_path, scen, algo, seed=1, algo_attrs=attrs)
    g = m.get_global_stats()
    # Steady-state oscillation mean TV(|x(t+1)-x(t)|) for t >= 5000 ms
    hist = getattr(sim.path_selection_algorithm, "weight_history", [])
    by_flow = defaultdict(list)
    for t_ms, fk, w in hist:
        if t_ms >= 5000.0:
            by_flow[fk].append(w)
    tvs = []
    for seq in by_flow.values():
        for a, b in zip(seq, seq[1:]):
            keys = set(a.keys()) | set(b.keys())
            tvs.append(0.5 * sum(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in keys))
    osc = sum(tvs) / len(tvs) if tvs else 0.0
    return {
        "algo": algo, "d_ms": d_ms, "param": param_val,
        "loss_pct": g["packet_loss_rate_percent"],
        "lat_ms": g["latency_avg_ms"],
        "osc_tv": round(osc, 5),
    }


def _make_fifo_aqm_topo():
    return {
        "71-10": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-15", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 40},
                {"isd_as": "71-16", "neighbor_router": "br-1", "latency_ms": 18, "bandwidth_mbps": 40},
            ]}},
            "hosts": {"h1": {"addr": "10.1.0.1"}},
        },
        "71-15": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-10", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 40},
                {"isd_as": "71-20", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 100},
            ]}},
            "hosts": {},
        },
        "71-16": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-10", "neighbor_router": "br-1", "latency_ms": 18, "bandwidth_mbps": 40},
                {"isd_as": "71-20", "neighbor_router": "br-1", "latency_ms": 17, "bandwidth_mbps": 100},
            ]}},
            "hosts": {},
        },
        "71-20": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-15", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 100},
                {"isd_as": "71-16", "neighbor_router": "br-1", "latency_ms": 17, "bandwidth_mbps": 100},
            ]}},
            "hosts": {"h2": {"addr": "10.2.0.1"}},
        },
    }


def _e2bc_worker(args):
    kind, algo, flag, seed = args
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(_make_fifo_aqm_topo(), tf)
        tpath = tf.name
    try:
        if kind == "fifo_aqm":
            ecn = bool(flag)
            scen = {
                "duration_ms": 14000,
                "transport_mode": "cbr",
                "strict_causal": True,
                "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
                "flows": [
                    {"name": f"F{i}", "source": "71-10,10.1.0.1", "destination": "71-20,10.2.0.1",
                     "start_time_ms": 2200 + ((seed * 29 + i * 37) % 100), "num_packets": 10000}
                    for i in range(5)
                ],
                "events": [],
            }
            def _post(topo):
                l2 = topo.get_node("71-10-br-1").ports["71-16-br-1"]
                l2.aqm_mode = "codel"
                l2.aqm_target_ms = 5.0
                if ecn:
                    l2.ecn_threshold_fraction = 0.25
            _, m = _run_sim(tpath, scen, algo, seed=seed, post_topo_fn=_post)
            g = m.get_global_stats()
            b1 = m.inter_as_link_bytes.get(("71-10-br-1", "71-15-br-1"), 0)
            b2 = m.inter_as_link_bytes.get(("71-10-br-1", "71-16-br-1"), 0)
            return {
                "kind": kind, "algo": algo, "flag": str(ecn), "seed": seed,
                "loss_pct": g["packet_loss_rate_percent"],
                "lat_ms": g["latency_avg_ms"],
                "p95_ms": g["latency_p95_ms"],
                "p1_share": 100.0 * b1 / max(1, b1 + b2),
            }
        else:
            # E2c: Reverse-path congestion test! Heavy reverse CBR saturates 71-15->71-10 (reverse of P1)
            # while forward P1 (20ms, 40M) is 100% uncongested (2x12=24 Mbps offered)!
            # Raw-RTT controllers mistake reverse queuing for forward P1 congestion and flee to 35ms P2!
            # Clock-offset-invariant relative forward OWD (SAPEX3) stays cleanly on P1!
            scen = {
                "duration_ms": 12000,
                "transport_mode": "cbr",
                "strict_causal": True,
                "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
                "flows": [
                    {"name": "Fwd0", "source": "71-10,10.1.0.1", "destination": "71-20,10.2.0.1",
                     "start_time_ms": 2200, "num_packets": 8000},
                    {"name": "Fwd1", "source": "71-10,10.1.0.1", "destination": "71-20,10.2.0.1",
                     "start_time_ms": 2230, "num_packets": 8000},
                    # Reverse-path saturation flows (71-20 -> 71-10 at 45 Mbps across 40 Mbps link!)
                    {"name": "RevBG0", "source": "71-20,10.2.0.1", "destination": "71-10,10.1.0.1",
                     "start_time_ms": 2500, "num_packets": 7500, "rate_mbps": 44.0, "algorithm": "Lowest-Lat"},
                ],
                "events": [],
            }
            _, m = _run_sim(tpath, scen, algo, seed=seed)
            f0 = m.get_flow_stats("Fwd0")
            f1 = m.get_flow_stats("Fwd1")
            b1 = m.link_flow_bytes.get(("71-10-br-1", "71-15-br-1"), {}).get("Fwd0", 0) + \
                 m.link_flow_bytes.get(("71-10-br-1", "71-15-br-1"), {}).get("Fwd1", 0)
            b2 = m.link_flow_bytes.get(("71-10-br-1", "71-16-br-1"), {}).get("Fwd0", 0) + \
                 m.link_flow_bytes.get(("71-10-br-1", "71-16-br-1"), {}).get("Fwd1", 0)
            return {
                "kind": kind, "algo": algo, "flag": "rev_cong", "seed": seed,
                "loss_pct": 0.5 * (f0["loss_rate_percent"] + f1["loss_rate_percent"]),
                "lat_ms": 0.5 * (f0["latency_avg_ms"] + f1["latency_avg_ms"]),
                "p95_ms": 0.5 * (f0["latency_p95_ms"] + f1["latency_p95_ms"]),
                "p1_share": 100.0 * b1 / max(1, b1 + b2),
            }
    finally:
        os.unlink(tpath)


# ======================================================================
# E3: Causal Active Lock-In Bottleneck Tomography Suite
# ======================================================================

def _make_sync_indep_topo():
    return {
        "71-1": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-2", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 120},
                {"isd_as": "71-5", "neighbor_router": "br-1", "latency_ms": 45, "bandwidth_mbps": 80},
            ]}},
            "hosts": {"h_s": {"addr": "10.1.0.1"}},
        },
        "71-2": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-1", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 120},
                {"isd_as": "71-3", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 35},
                {"isd_as": "71-4", "neighbor_router": "br-1", "latency_ms": 12, "bandwidth_mbps": 35},
            ]}},
            "hosts": {"h_bg": {"addr": "10.2.0.1"}},
        },
        "71-3": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-2", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 35},
                {"isd_as": "71-9", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 80},
            ]}},
            "hosts": {"h3": {"addr": "10.3.0.1"}},
        },
        "71-4": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-2", "neighbor_router": "br-1", "latency_ms": 12, "bandwidth_mbps": 35},
                {"isd_as": "71-9", "neighbor_router": "br-2", "latency_ms": 10, "bandwidth_mbps": 80},
            ]}},
            "hosts": {"h4": {"addr": "10.4.0.1"}},
        },
        "71-5": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-1", "neighbor_router": "br-1", "latency_ms": 45, "bandwidth_mbps": 80},
                {"isd_as": "71-9", "neighbor_router": "br-3", "latency_ms": 45, "bandwidth_mbps": 80},
            ]}},
            "hosts": {},
        },
        "71-9": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [{"isd_as": "71-3", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 80}]},
                "br-2": {"interfaces": [{"isd_as": "71-4", "neighbor_router": "br-1", "latency_ms": 10, "bandwidth_mbps": 80}]},
                "br-3": {"interfaces": [{"isd_as": "71-5", "neighbor_router": "br-1", "latency_ms": 45, "bandwidth_mbps": 80}]},
            },
            "hosts": {"h_d": {"addr": "10.9.0.1"}},
        },
    }


def _e3a_worker(args):
    regime, algo, seed = args
    tmp_path = None
    try:
        if regime == "sync_indep":
            tf = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
            json.dump(_make_sync_indep_topo(), tf); tf.close()
            tmp_path = tf.name
            tpath = tmp_path
            scen = {
                "duration_ms": 14000, "transport_mode": "cc", "strict_causal": True,
                "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
                "flows": [
                    {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-9,10.9.0.1", "start_time_ms": 2200, "num_packets": 16000},
                    {"name": "SyncBG1", "source": "71-2,10.2.0.1", "destination": "71-3,10.3.0.1", "start_time_ms": 3000, "num_packets": 9000, "transport_mode": "cbr", "rate_mbps": 20.0, "algorithm": "Lowest-Lat"},
                    {"name": "SyncBG2", "source": "71-2,10.2.0.1", "destination": "71-4,10.4.0.1", "start_time_ms": 3000, "num_packets": 9000, "transport_mode": "cbr", "rate_mbps": 20.0, "algorithm": "Lowest-Lat"},
                ],
                "events": [],
            }
            sim, m = _run_sim(tpath, scen, algo, seed=seed, algo_attrs={"K": 2})
            alg = sim.path_selection_algorithm
            det = _check_any_det(algo, alg, "71-1,10.1.0.1")
            return {"regime": regime, "algo": algo, "seed": seed, "detected": int(det),
                    "mp_gp": m.get_flow_stats("MP_Main")["goodput_mbps"], "mp_share": 100.0}

        elif regime == "bridge_uncong":
            tpath = os.path.join(TOPO_DIR, "micro_bridge_access.json")
            scen = {
                "duration_ms": 14000, "transport_mode": "cc", "strict_causal": True,
                "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
                "flows": [
                    {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2200, "num_packets": 20000},
                ],
                "events": [],
            }
            sim, m = _run_sim(tpath, scen, algo, seed=seed, algo_attrs={"K": 2})
            det = _check_any_det(algo, sim.path_selection_algorithm, "71-1,10.1.0.1")
            return {"regime": regime, "algo": algo, "seed": seed, "detected": int(det),
                    "mp_gp": m.get_flow_stats("MP_Main")["goodput_mbps"], "mp_share": 100.0}

        elif regime in ("bridge_sat_cubic", "bridge_sat_bbr"):
            bg_algo = "CUBIC-SP" if regime == "bridge_sat_cubic" else "BBR-SP"
            tpath = os.path.join(TOPO_DIR, "micro_bridge_cap50.json")
            scen = {
                "duration_ms": 14000, "transport_mode": "cc", "strict_causal": True,
                "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
                "flows": [
                    {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2200, "num_packets": 20000},
                    {"name": "BG_Peer", "source": "71-1,10.1.0.2", "destination": "71-4,10.4.0.1", "start_time_ms": 2200, "num_packets": 20000, "algorithm": bg_algo},
                ],
                "events": [],
            }
            sim, m = _run_sim(tpath, scen, algo, seed=seed, algo_attrs={"K": 2})
            det = _check_coupled_det(algo, sim.path_selection_algorithm, "71-1,10.1.0.1")
            mp_g = m.get_flow_stats("MP_Main")["goodput_mbps"]
            bg_g = m.get_flow_stats("BG_Peer")["goodput_mbps"]
            return {"regime": regime, "algo": algo, "seed": seed, "detected": int(det),
                    "mp_gp": mp_g, "mp_share": 100.0 * mp_g / max(1e-6, mp_g + bg_g)}

        elif regime in ("opaque_intra_cubic", "opaque_intra_bbr"):
            bg_algo = "CUBIC-SP" if regime == "opaque_intra_cubic" else "BBR-SP"
            tpath = os.path.join(TOPO_DIR, "micro_intra_as_bottleneck.json")
            scen = {
                "duration_ms": 14000, "transport_mode": "cc", "strict_causal": True,
                "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
                "flows": [
                    {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2200, "num_packets": 20000},
                    {"name": "BG_Peer", "source": "71-3,10.3.0.1", "destination": "71-4,10.4.0.1", "start_time_ms": 2200, "num_packets": 20000, "algorithm": bg_algo},
                ],
                "events": [],
            }
            sim, m = _run_sim(tpath, scen, algo, seed=seed, algo_attrs={"K": 2})
            det = _check_coupled_det(algo, sim.path_selection_algorithm, "71-1,10.1.0.1")
            mp_g = m.get_flow_stats("MP_Main")["goodput_mbps"]
            bg_g = m.get_flow_stats("BG_Peer")["goodput_mbps"]
            return {"regime": regime, "algo": algo, "seed": seed, "detected": int(det),
                    "mp_gp": mp_g, "mp_share": 100.0 * mp_g / max(1e-6, mp_g + bg_g)}

        else:  # diamond_avoid
            tpath = os.path.join(TOPO_DIR, "micro_shared_bottleneck.json")
            scen = {
                "duration_ms": 16000, "transport_mode": "cc", "strict_causal": True,
                "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 150},
                "flows": [
                    {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2200, "num_packets": 35000},
                    {"name": "BG_Peer", "source": "71-3,10.3.0.1", "destination": "71-4,10.4.0.1", "start_time_ms": 2200, "num_packets": 35000, "algorithm": "Lowest-Lat"},
                ],
                "events": [],
            }
            sim, m = _run_sim(tpath, scen, algo, seed=seed)
            det = _check_sbl_det(algo, sim.path_selection_algorithm, "71-1,10.1.0.1")
            e_mp = m.link_flow_bytes.get(("71-20-br-bn-2", "71-30-br-agg-1"), {}).get("MP_Main", 0)
            e_bg = m.link_flow_bytes.get(("71-20-br-bn-2", "71-30-br-agg-1"), {}).get("BG_Peer", 0)
            return {"regime": regime, "algo": algo, "seed": seed, "detected": int(det),
                    "mp_gp": m.get_flow_stats("MP_Main")["goodput_mbps"],
                    "mp_share": 100.0 * e_mp / max(1, e_mp + e_bg)}
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _check_any_det(algo, alg, host_id):
    if algo == "SAPEX3":
        hs = alg._host_states.get(host_id)
        return bool(hs and (hs.tomo.sbl_ever_detected or hs.tomo.coupled_ever_detected))
    if algo == "SAPEX2":
        hs = alg._host_states.get(host_id)
        return bool(hs and (hs.sbl_ever_detected or hs.coupled_ever_detected))
    if algo == "Disjoint-UMCC":
        return bool(alg._host_sbl_ever.get(host_id))
    if algo == "RFC8382-SBD":
        return bool(alg._coupled_ever.get(host_id))
    return False


def _check_coupled_det(algo, alg, host_id):
    if algo == "SAPEX3":
        hs = alg._host_states.get(host_id)
        return bool(hs and hs.tomo.coupled_ever_detected)
    if algo == "SAPEX2":
        hs = alg._host_states.get(host_id)
        return bool(hs and hs.coupled_ever_detected)
    if algo == "RFC8382-SBD":
        return bool(alg._coupled_ever.get(host_id))
    return False


def _check_sbl_det(algo, alg, host_id):
    if algo == "SAPEX3":
        hs = alg._host_states.get(host_id)
        return bool(hs and hs.tomo.sbl_ever_detected)
    if algo == "SAPEX2":
        hs = alg._host_states.get(host_id)
        return bool(hs and hs.sbl_ever_detected)
    if algo == "Disjoint-UMCC":
        return bool(alg._host_sbl_ever.get(host_id))
    return False


# E3b: SNR Detectability Frontier Sweep (Theorem 2 validation)
def _e3b_worker(args):
    n_bg_flows, skew_ms, aqm_mode, seed = args
    # Shared intra-AS bottleneck of 60 Mbps; 1 SAPEX3 MP flow vs n_bg_flows competing CUBIC flows
    # so flow share r_j / mu_B spans ~50% (n_bg=0) -> ~25% (n_bg=1) -> ~12% (n_bg=3) -> ~7% (n_bg=6)!
    with open(os.path.join(TOPO_DIR, "micro_intra_as_bottleneck.json"), encoding="utf-8") as f:
        td = json.load(f)
    # Apply asymmetric forward skew on Path 2 (71-11-br-b -> 71-20-br-in)
    for iface in td["71-11"]["border_routers"]["br-b"]["interfaces"]:
        if iface["isd_as"] == "71-20":
            iface["latency_ms"] = 4 + int(skew_ms)
    for iface in td["71-20"]["border_routers"]["br-in"]["interfaces"]:
        if iface["isd_as"] == "71-11":
            iface["latency_ms"] = 4 + int(skew_ms)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(td, tf)
        tpath = tf.name
    try:
        flows = [
            {"name": "MP_Main", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1",
             "start_time_ms": 2200, "num_packets": 22000}
        ]
        for b in range(n_bg_flows):
            flows.append({
                "name": f"BG_{b}", "source": "71-3,10.3.0.1", "destination": "71-4,10.4.0.1",
                "start_time_ms": 2200 + b * 40, "num_packets": 22000, "algorithm": "CUBIC-SP",
            })
        scen = {
            "duration_ms": 14000, "transport_mode": "cc", "strict_causal": True,
            "aqm_mode": aqm_mode,
            "ecn_threshold_fraction": 0.25 if aqm_mode == "codel" else None,
            "drain": {"enabled": True, "max_ms": 1200, "idle_window_ms": 250, "check_interval_ms": 150},
            "flows": flows,
            "events": [],
        }
        sim, m = _run_sim(tpath, scen, "SAPEX3", seed=seed, algo_attrs={"K": 2})
        hs = sim.path_selection_algorithm._host_states.get("71-1,10.1.0.1")
        det = bool(hs and (hs.tomo.coupled_ever_detected or hs.tomo.sbl_ever_detected))
        mp_g = m.get_flow_stats("MP_Main")["goodput_mbps"]
        # Per-subflow share of the 50 Mbps bottleneck
        sf_share = (0.5 * mp_g) / 50.0
        return {
            "n_bg": n_bg_flows, "skew_ms": skew_ms, "aqm": aqm_mode, "seed": seed,
            "sf_share_pct": round(100.0 * sf_share, 2),
            "detected": int(det),
            "mp_gp": mp_g,
        }
    finally:
        os.unlink(tpath)


# ======================================================================
# E4: Leave-One-Out Ablation & 5-Parameter Sensitivity
# ======================================================================

def _e4_ablation_worker(args):
    variant, seed = args
    # Test across CBR rho=1.5, CBR rho=2.0, and Mixed CC rho=1.5 (rwnd=256)
    r_c15 = _e1_worker(("cbr", 1.5, variant, seed))
    r_c20 = _e1_worker(("cbr", 2.0, variant, seed))
    r_cc = _e1_worker(("cc", 1.5, variant, seed))
    return {
        "variant": variant, "seed": seed,
        "cbr15_loss": r_c15["loss_pct"], "cbr15_lat": r_c15["lat_ms"],
        "cbr20_loss": r_c20["loss_pct"], "cbr20_lat": r_c20["lat_ms"],
        "cc_bulk_fct": r_cc["bulk_fct_s"], "cc_rpc_ms": r_cc["rpc_fct_ms"],
        "cc_app_p95": r_cc["app_p95_ms"], "cc_rd95": r_cc["rdepth_p95"],
        "cc_gp": r_cc["goodput_mbps"],
    }


def _e4_sens_worker(args):
    param, val, seed = args
    topo_path = os.path.join(TOPO_DIR, "sciera_mh_load2.0.json")
    with open(TH_PATH, encoding="utf-8") as f:
        th = json.load(f)
    flows = [
        dict(fl, start_time_ms=int(fl["start_time_ms"]) + ((seed * 37 + idx * 19) % 150), num_packets=8000)
        for idx, fl in enumerate(th["flows"])
    ]
    scen = {
        "duration_ms": 20000, "transport_mode": "cbr", "strict_causal": True,
        "drain": {"enabled": True, "max_ms": 2000, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": flows, "events": [],
    }
    attrs = {param: val}
    _, m = _run_sim(topo_path, scen, "SAPEX3", seed=seed, algo_attrs=attrs)
    g = m.get_global_stats()
    return {"param": param, "value": val, "seed": seed,
            "loss_pct": g["packet_loss_rate_percent"], "lat_ms": g["latency_avg_ms"],
            "reord_pct": g["reordering_rate_percent"]}


# ======================================================================
# E5: 0%-SCMP Failover, Spoofed SCMP Attack, & 0%-SCMP Flapping
# ======================================================================

def _e5_worker(args):
    sc_type, algo, seed = args
    topo_path = os.path.join(TOPO_DIR, "sciera_mh_load1.5.json")
    with open(TH_PATH, encoding="utf-8") as f:
        th = json.load(f)
    flows = [
        dict(fl, start_time_ms=2200 + ((seed * 23 + idx * 19) % 100), num_packets=3000)
        for idx, fl in enumerate(th["flows"][:4])
    ]
    link = ["71-20965-br-fra-2", "71-11537-br-i2-2"]
    if sc_type == "no_scmp_cut":
        events = [{"time_ms": 3000, "type": "path_down", "path": link},
                  {"time_ms": 8000, "type": "path_up", "path": link}]
        cfg = {"scmp_enabled": False}
    elif sc_type == "spoof_attack":
        events = [{"time_ms": t, "type": "spoof_scmp", "path": link} for t in range(2800, 6800, 400)]
        cfg = {"scmp_enabled": True}
    else:  # no_scmp_flap
        events = []
        t = 2900
        for _ in range(4):
            events.append({"time_ms": t, "type": "path_down", "path": link})
            events.append({"time_ms": t + 1200, "type": "path_up", "path": link})
            t += 2600
        cfg = {"scmp_enabled": False}

    scen = {
        "duration_ms": 18000, "transport_mode": "cc", "strict_causal": True, "rwnd_packets": 256,
        "drain": {"enabled": True, "max_ms": 2000, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": flows, "events": events,
    }
    sim, m = _run_sim(topo_path, scen, algo, seed=seed, cfg=cfg)
    g = m.get_global_stats()
    p_bytes = m.inter_as_link_bytes.get((link[0], link[1]), 0)
    spoofs_rej = 0
    if hasattr(sim.path_selection_algorithm, "_host_states"):
        spoofs_rej = sum(getattr(hs, "spoofs_rejected", 0) for hs in sim.path_selection_algorithm._host_states.values())
    return {
        "scenario": sc_type, "algo": algo, "seed": seed,
        "comp_pct": g["completion_rate_percent"],
        "fct_s": g["fct_avg_ms"] / 1000.0,
        "goodput_mbps": g["aggregate_goodput_mbps"],
        "loss_pct": g["packet_loss_rate_percent"],
        "prim_share_pct": 100.0 * p_bytes / max(1, g["total_bytes_sent"]),
        "spoofs_rej": spoofs_rej,
    }


# ======================================================================
# E6: Incremental Deployment Coexistence (CBR rho=2.0 & CC vs CUBIC/BBR/OLIA)
# ======================================================================

def _e6_worker(args):
    mode, adopter, peer, share_pct, seed = args
    load = 2.0 if mode == "cbr" else 1.5
    topo_path = os.path.join(TOPO_DIR, f"sciera_mh_load{load}.json")
    with open(TH_PATH, encoding="utf-8") as f:
        th = json.load(f)
    flows = []
    n_ad = int(round(8 * share_pct / 100.0))
    for idx, fl in enumerate(th["flows"][:8]):
        fc = dict(fl)
        fc["start_time_ms"] = 2200 + ((seed * 31 + idx * 17) % 150)
        fc["num_packets"] = 8000 if mode == "cbr" else 2000
        fc["algorithm"] = adopter if idx < n_ad else peer
        flows.append(fc)
    scen = {
        "duration_ms": 14000 if mode == "cbr" else 18000,
        "transport_mode": mode, "strict_causal": True,
        "rwnd_packets": 256 if mode == "cc" else None,
        "drain": {"enabled": True, "max_ms": 2000, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": flows, "events": [],
    }
    _, m = _run_sim(topo_path, scen, peer, seed=seed)
    g = m.get_global_stats()
    fstat = m.get_fairness_stats()
    peer_fcts = [m.get_flow_stats(fl["name"])["fct_ms"] or 18000.0 for idx, fl in enumerate(flows) if idx >= n_ad]
    ad_fcts = [m.get_flow_stats(fl["name"])["fct_ms"] or 18000.0 for idx, fl in enumerate(flows) if idx < n_ad]
    return {
        "mode": mode, "adopter": adopter, "peer": peer, "share_pct": share_pct, "seed": seed,
        "loss_pct": g["packet_loss_rate_percent"],
        "fct_s": g["fct_avg_ms"] / 1000.0,
        "peer_fct_s": (sum(peer_fcts) / len(peer_fcts) / 1000.0) if peer_fcts else 0.0,
        "adopter_fct_s": (sum(ad_fcts) / len(ad_fcts) / 1000.0) if ad_fcts else 0.0,
        "goodput_mbps": g["aggregate_goodput_mbps"],
        "jfi": fstat["global_jfi"],
    }


# ======================================================================
# E7: Multi-ISD Scalability (20-150 ASes, 16-128 flows, strict_causal=True)
# ======================================================================

def _e7_worker(args):
    n_as, algo, seed = args
    topo_path = os.path.join(TOPO_DIR, f"multi_isd_{n_as}.json")
    with open(topo_path, encoding="utf-8") as f:
        td = json.load(f)
    n_flows = {20: 16, 50: 32, 100: 64, 150: 128}[n_as]
    hosts_by_isd = defaultdict(list)
    for isd_as, asv in td.items():
        if not isinstance(asv, dict) or isd_as == "_metadata":
            continue
        isd = isd_as.split("-")[0]
        for h in asv.get("hosts", {}).values():
            hosts_by_isd[isd].append(f"{isd_as},{h['addr']}")
    isds = sorted(hosts_by_isd.keys())
    rng = random.Random(1000 + n_as * 17 + seed)
    flows = []
    for i in range(n_flows):
        s_isd = isds[i % len(isds)]
        d_isd = isds[(i + 1 + (i // len(isds)) % (len(isds) - 1)) % len(isds)]
        src = rng.choice(hosts_by_isd[s_isd])
        dst = rng.choice(hosts_by_isd[d_isd])
        flows.append({
            "name": f"M_{i}", "source": src, "destination": dst,
            "start_time_ms": 2200 + rng.randint(0, 300), "num_packets": 800,
        })
    scen = {
        "duration_ms": 14000, "transport_mode": "cc", "strict_causal": True,
        "rwnd_packets": 256, "fast_segment_discovery": True,
        "drain": {"enabled": True, "max_ms": 1500, "idle_window_ms": 300, "check_interval_ms": 200},
        "flows": flows, "events": [],
    }
    sim, m = _run_sim(topo_path, scen, algo, seed=seed)
    g = m.get_global_stats()
    fstat = m.get_fairness_stats()
    mem_b = sim.path_selection_algorithm.estimate_host_state_bytes() if hasattr(sim.path_selection_algorithm, "estimate_host_state_bytes") else [0]
    return {
        "n_as": n_as, "n_flows": n_flows, "algo": algo, "seed": seed,
        "goodput_mbps": g["aggregate_goodput_mbps"],
        "per_flow_gp": g["aggregate_goodput_mbps"] / n_flows,
        "fct_s": g["fct_avg_ms"] / 1000.0,
        "app_p95_ms": g["app_latency_p95_ms"],
        "rd95": g["reorder_depth_p95"],
        "jfi": fstat["global_jfi"],
        "core_jfi": fstat["core_link_load_jfi"],
        "host_kib_avg": (sum(mem_b) / len(mem_b) / 1024.0) if mem_b else 0.0,
    }


def _compute_k_constrained_lp():
    """Compute both Unconstrained and K=3-Constrained (Log-Det) offline CBR MCF LP across loads."""
    with open(TH_PATH, encoding="utf-8") as f:
        th = json.load(f)
    flows = th["flows"]
    rows = []

    def _logdet_k3_filter(topo, selector, src_as, dst_as, paths):
        if len(paths) <= 3:
            return paths
        s3 = Sapex3Algorithm(topo, use_beaconing=False, active_set_size_k=3)
        hs = s3._host_state("lp_host")
        cand = [tuple(p) for p in paths]
        min_base = min(selector.topology_path_latency(list(p)) + 2.0 for p in cand)
        selected = s3._curate_logdet(hs, cand, min_base, set(), {}, 2500.0)
        return [list(p) for p in selected]

    for lr in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
        tpath = os.path.join(TOPO_DIR, f"sciera_mh_load{lr}.json")
        r_un = solve_mcf_lp(tpath, flows, flow_demand_mbps=12.0)
        r_k3 = solve_mcf_lp(tpath, flows, flow_demand_mbps=12.0, path_filter_fn=_logdet_k3_filter)
        rows.append({
            "load": lr,
            "lp_unconstrained_loss_pct": r_un["min_loss_rate_percent"],
            "lp_unconstrained_lat_ms": r_un["min_avg_latency_ms"],
            "lp_unconstrained_gp_mbps": r_un["max_goodput_mbps"],
            "lp_k3_loss_pct": r_k3["min_loss_rate_percent"],
            "lp_k3_lat_ms": r_k3["min_avg_latency_ms"],
            "lp_k3_gp_mbps": r_k3["max_goodput_mbps"],
        })
    return rows


# E3c: Non-Transitivity Verification (3 paths: P1-P2 share B1, P2-P3 share B2, P1-P3 disjoint)
def _make_nontrans_topo():
    # Two separate opaque intra-AS bottlenecks: B1 (40M) inside 71-20, B2 (40M) inside 71-30.
    # Three 100% inter-AS-disjoint paths (all ~24ms base OWD):
    #   P1: 71-1 -> 71-10 -> 71-20(B1) -> 71-40 -> 71-9
    #   P2: 71-1 -> 71-11 -> 71-20(B1) -> 71-30(B2) -> 71-41 -> 71-9  (traverses BOTH B1 and B2!)
    #   P3: 71-1 -> 71-12 -> 71-30(B2) -> 71-42 -> 71-9
    return {
        "71-1": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-10", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 1000},
                {"isd_as": "71-11", "neighbor_router": "br-1", "latency_ms": 2, "bandwidth_mbps": 1000},
                {"isd_as": "71-12", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 1000},
            ]}},
            "hosts": {"h_s": {"addr": "10.1.0.1"}},
        },
        "71-10": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-1", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 1000},
                {"isd_as": "71-20", "neighbor_router": "br-in", "latency_ms": 5, "bandwidth_mbps": 1000},
            ]}},
            "hosts": {},
        },
        "71-11": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-1", "neighbor_router": "br-1", "latency_ms": 2, "bandwidth_mbps": 1000},
                {"isd_as": "71-20", "neighbor_router": "br-in", "latency_ms": 2, "bandwidth_mbps": 1000},
            ]}},
            "hosts": {},
        },
        "71-12": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-1", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 1000},
                {"isd_as": "71-30", "neighbor_router": "br-in", "latency_ms": 5, "bandwidth_mbps": 1000},
            ]}},
            "hosts": {},
        },
        "71-20": {
            "core": True,
            "border_routers": {
                "br-in": {"interfaces": [
                    {"isd_as": "71-10", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 1000},
                    {"isd_as": "71-11", "neighbor_router": "br-1", "latency_ms": 2, "bandwidth_mbps": 1000},
                    {"isd_as": "71-20", "neighbor_router": "br-out", "latency_ms": 6, "bandwidth_mbps": 40},
                ]},
                "br-out": {"interfaces": [
                    {"isd_as": "71-20", "neighbor_router": "br-in", "latency_ms": 6, "bandwidth_mbps": 40},
                    {"isd_as": "71-40", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 1000},
                    {"isd_as": "71-30", "neighbor_router": "br-in", "latency_ms": 2, "bandwidth_mbps": 1000},
                ]},
            },
            "hosts": {},
        },
        "71-30": {
            "core": True,
            "border_routers": {
                "br-in": {"interfaces": [
                    {"isd_as": "71-12", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 1000},
                    {"isd_as": "71-20", "neighbor_router": "br-out", "latency_ms": 2, "bandwidth_mbps": 1000},
                    {"isd_as": "71-30", "neighbor_router": "br-out", "latency_ms": 6, "bandwidth_mbps": 40},
                ]},
                "br-out": {"interfaces": [
                    {"isd_as": "71-30", "neighbor_router": "br-in", "latency_ms": 6, "bandwidth_mbps": 40},
                    {"isd_as": "71-41", "neighbor_router": "br-1", "latency_ms": 2, "bandwidth_mbps": 1000},
                    {"isd_as": "71-42", "neighbor_router": "br-1", "latency_ms": 5, "bandwidth_mbps": 1000},
                ]},
            },
            "hosts": {},
        },
        "71-40": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-20", "neighbor_router": "br-out", "latency_ms": 5, "bandwidth_mbps": 1000},
                {"isd_as": "71-9", "neighbor_router": "br-1", "latency_ms": 3, "bandwidth_mbps": 1000},
            ]}},
            "hosts": {},
        },
        "71-41": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-30", "neighbor_router": "br-out", "latency_ms": 2, "bandwidth_mbps": 1000},
                {"isd_as": "71-9", "neighbor_router": "br-2", "latency_ms": 2, "bandwidth_mbps": 1000},
            ]}},
            "hosts": {},
        },
        "71-42": {
            "core": True,
            "border_routers": {"br-1": {"interfaces": [
                {"isd_as": "71-30", "neighbor_router": "br-out", "latency_ms": 5, "bandwidth_mbps": 1000},
                {"isd_as": "71-9", "neighbor_router": "br-3", "latency_ms": 3, "bandwidth_mbps": 1000},
            ]}},
            "hosts": {},
        },
        "71-9": {
            "core": True,
            "border_routers": {
                "br-1": {"interfaces": [{"isd_as": "71-40", "neighbor_router": "br-1", "latency_ms": 3, "bandwidth_mbps": 1000}]},
                "br-2": {"interfaces": [{"isd_as": "71-41", "neighbor_router": "br-1", "latency_ms": 2, "bandwidth_mbps": 1000}]},
                "br-3": {"interfaces": [{"isd_as": "71-42", "neighbor_router": "br-1", "latency_ms": 3, "bandwidth_mbps": 1000}]},
            },
            "hosts": {"h_d": {"addr": "10.9.0.1"}},
        },
    }


def _e3c_worker(args):
    algo, seed = args
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(_make_nontrans_topo(), tf)
        tpath = tf.name
    try:
        scen = {
            "duration_ms": 14000, "transport_mode": "cc", "strict_causal": True,
            "drain": {"enabled": True, "max_ms": 1200, "idle_window_ms": 250, "check_interval_ms": 150},
            "flows": [
                {"name": "MP_NT", "source": "71-1,10.1.0.1", "destination": "71-9,10.9.0.1",
                 "start_time_ms": 2200, "num_packets": 35000}
            ],
            "events": [],
        }

        def _restrict_three_paths(topo):
            # Restrict discovered paths for (71-1, 71-9) to the exact 3 inter-AS-disjoint chain paths
            pass

        random.seed(seed)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as sf_t:
            json.dump(scen, sf_t)
            spath = sf_t.name
        try:
            base_f = _factory(algo)
            def _cls(t):
                obj = base_f(t)
                obj.K = 3
                return obj
            with contextlib.redirect_stdout(io.StringIO()):
                sim = Simulation(tpath, spath, _cls)
                sim.algorithm_registry = {k: _factory(k) for k in _REG_NAMES}
                m = MetricsCollector(topology=sim.topology)
                sim.metrics_collector = m
                # After beaconing completes at t=2000ms, filter path_store to exact 3 chain paths
                def _filter_proc():
                    yield sim.env.timeout(2050)
                    ps = sim.path_selection_algorithm.path_store
                    raw = ps.get(("71-1", "71-9"), [])
                    p1 = [p for p in raw if "71-10-br-1" in p and "71-40-br-1" in p and "71-30-br-in" not in p]
                    p2 = [p for p in raw if "71-11-br-1" in p and "71-20-br-in" in p and "71-30-br-in" in p and "71-41-br-1" in p]
                    p3 = [p for p in raw if "71-12-br-1" in p and "71-42-br-1" in p and "71-20-br-in" not in p]
                    if p1 and p2 and p3:
                        ps[("71-1", "71-9")] = [p1[0], p2[0], p3[0]]
                sim.env.process(_filter_proc())
                proc = sim.env.process(sim.run())
                sim.env.run(until=proc)
        finally:
            if os.path.exists(spath):
                os.unlink(spath)

        alg = sim.path_selection_algorithm
        false_p1_p3_coupled = 0
        true_pair_coupled = 0

        def _is_p1(pt):
            return "71-10-br-1" in pt

        def _is_p3(pt):
            return "71-12-br-1" in pt

        if algo == "SAPEX3":
            hs = alg._host_states.get("71-1,10.1.0.1")
            if hs:
                for pair_key in hs.tomo.coupled_ever_detected:
                    pa, pb = tuple(pair_key)
                    if (_is_p1(pa) and _is_p3(pb)) or (_is_p1(pb) and _is_p3(pa)):
                        false_p1_p3_coupled = 1
                    else:
                        true_pair_coupled = 1
        elif algo == "SAPEX2":
            hs = alg._host_states.get("71-1,10.1.0.1")
            if hs:
                adj = defaultdict(set)
                for pair_key in hs.coupled_ever_detected:
                    pa, pb = tuple(pair_key)
                    adj[pa].add(pb)
                    adj[pb].add(pa)
                    true_pair_coupled = 1
                visited = set()
                for node in list(adj.keys()):
                    if node in visited:
                        continue
                    comp = set()
                    q = [node]
                    while q:
                        cur = q.pop()
                        if cur in comp:
                            continue
                        comp.add(cur)
                        visited.add(cur)
                        q.extend(adj[cur] - comp)
                    if any(_is_p1(p) for p in comp) and any(_is_p3(p) for p in comp):
                        false_p1_p3_coupled = 1
        return {
            "algo": algo, "seed": seed,
            "true_pair_coupled": true_pair_coupled,
            "false_p1_p3_coupled": false_p1_p3_coupled,
            "goodput_mbps": m.get_flow_stats("MP_NT")["goodput_mbps"],
        }
    finally:
        os.unlink(tpath)


# E4c: Log-Det vs Set-Coverage vs Min-Overlap Curation SPOF & Transit-AS Benchmark (Reviewer §3.6)
def _run_curation_spof_benchmark():
    """Evaluate 100 synthetic SCION pools across BOTH interface-SPOF and shared-transit-AS traps."""
    rng = random.Random(2026)
    rows = []
    from itertools import combinations

    for regime in ("interface_spof", "shared_transit_as"):
        for trial in range(100):
            if regime == "interface_spof":
                cands = [
                    {"id": "p0", "d0": 20.0, "edges": {("A", "B1"), ("B1", "D")}, "ases": {"B1"}},
                    {"id": "trap1", "d0": 24.0 + rng.uniform(0, 1.5), "edges": {("A", "T"), ("T", "X1"), ("X1", "X2"), ("X2", "D")}, "ases": {"T", "X1", "X2"}},
                    {"id": "trap2", "d0": 24.0 + rng.uniform(0, 1.5), "edges": {("A", "T"), ("T", "Y1"), ("Y1", "Y2"), ("Y2", "D")}, "ases": {"T", "Y1", "Y2"}},
                    {"id": "disj1", "d0": 25.0 + rng.uniform(0, 1.5), "edges": {("A", "M1"), ("M1", "D")}, "ases": {"M1"}},
                    {"id": "disj2", "d0": 25.0 + rng.uniform(0, 1.5), "edges": {("A", "M2"), ("M2", "D")}, "ases": {"M2"}},
                ]
            else:
                # Shared-transit-AS trap: trap1 & trap2 have ZERO shared inter-AS interfaces
                # (separate border routers into the SAME transit AS "T_MEGA"), while disj1 & disj2
                # traverse completely distinct transit ASes! Interface-only Min-Overlap is blind to "T_MEGA"!
                cands = [
                    {"id": "p0", "d0": 20.0, "edges": {("A-1", "B1-1"), ("B1-2", "D-1")}, "ases": {"B1"}},
                    {"id": "trap1", "d0": 23.0 + rng.uniform(0, 1.0), "edges": {("A-2", "T-1"), ("T-2", "D-2")}, "ases": {"T_MEGA"}},
                    {"id": "trap2", "d0": 23.0 + rng.uniform(0, 1.0), "edges": {("A-3", "T-3"), ("T-4", "D-3")}, "ases": {"T_MEGA"}},
                    {"id": "disj1", "d0": 24.0 + rng.uniform(0, 1.0), "edges": {("A-4", "M1-1"), ("M1-2", "D-4")}, "ases": {"M1"}},
                    {"id": "disj2", "d0": 24.0 + rng.uniform(0, 1.0), "edges": {("A-5", "M2-1"), ("M2-2", "D-5")}, "ases": {"M2"}},
                ]
            for j in range(6):
                cands.append({
                    "id": f"rand{j}",
                    "d0": 28.0 + rng.uniform(0, 12),
                    "edges": {("A", "B1") if regime == "interface_spof" else ("A-1", "B1-1"), (f"R{j}", "D")},
                    "ases": {"B1", f"R{j}"},
                })
            anchor = cands[0]
            rest = cands[1:]
            lmax = max(len(c["edges"]) for c in cands)

            def _f_cov(pair):
                q = sum(1.0 / (1.0 + (p["d0"] - 20.0) / 20.0) for p in pair)
                res = set()
                for p in pair:
                    res |= (p["edges"] - anchor["edges"])
                return q + len(res) / lmax

            def _f_minov(pair):
                s = [anchor, pair[0], pair[1]]
                ov = sum(len(s[i]["edges"] & s[j]["edges"]) for i in range(3) for j in range(i + 1, 3))
                dsum = sum(p["d0"] for p in pair)
                return (-ov, -dsum)

            def _f_logdet(pair):
                s = [anchor, pair[0], pair[1]]
                feats, phis = [], []
                for p in s:
                    phi = 1.0 / (1.0 + 1.2 * max(0.0, (p["d0"] - 20.0) / 20.0))
                    phis.append(phi)
                    fm = {}
                    we = 1.0 / math.sqrt(max(len(p["edges"]), 1))
                    for e in p["edges"]:
                        fm[("if", e)] = we
                    wa = 0.5 / math.sqrt(max(len(p["ases"]), 1))
                    for a in p["ases"]:
                        fm[("as", a)] = wa
                    feats.append(fm)
                G = np.zeros((3, 3), dtype=float)
                for i in range(3):
                    for j in range(3):
                        dot = sum(feats[i].get(k, 0.0) * feats[j].get(k, 0.0) for k in feats[i])
                        G[i, j] = math.sqrt(phis[i] * phis[j]) * dot + (0.25 if i == j else 0.0)
                _, ld = np.linalg.slogdet(G)
                return float(ld)

            pairs = list(combinations(rest, 2))
            for method, fn in (("SAPEX3-LogDet", _f_logdet), ("SAPEX2-SetCov", _f_cov), ("Min-Overlap", _f_minov)):
                b1, b2 = max(pairs, key=fn)
                if regime == "interface_spof":
                    spof = int(len(b1["edges"] & b2["edges"]) > 0)
                    all_u = list(b1["edges"] | b2["edges"])
                    surv = sum(1 for e in all_u if (e not in b1["edges"]) or (e not in b2["edges"])) / max(1, len(all_u))
                else:
                    spof = int(len(b1["ases"] & b2["ases"]) > 0)
                    all_u = list(b1["ases"] | b2["ases"])
                    surv = sum(1 for a in all_u if (a not in b1["ases"]) or (a not in b2["ases"])) / max(1, len(all_u))
                rows.append({
                    "regime": regime, "trial": trial, "method": method,
                    "backup_spof": spof,
                    "dual_cut_survival_pct": round(100.0 * surv, 2),
                    "avg_backup_d0_ms": round(0.5 * (b1["d0"] + b2["d0"]), 2),
                })
    return rows


def main():
    t0 = time.time()
    os.makedirs(RES_DIR, exist_ok=True)
    n_workers = min(int(os.environ.get("SAPEX_WORKERS", os.cpu_count() or 8)), 192)
    print(f"Launching IEEE Transactions Strictly-Causal Evaluation Suite on {n_workers} workers...")

    # LP bounds
    lp_rows = _compute_k_constrained_lp()
    _write_csv(os.path.join(RES_DIR, "e1_lp_bounds.csv"), lp_rows)
    print(f"[LP] Done ({time.time()-t0:.1f}s)")

    seeds20 = list(range(1, 21))
    seeds10 = list(range(1, 11))

    with ProcessPoolExecutor(max_workers=n_workers) as pool:
        # E1: Load Sweep (20 paired seeds)
        e1_jobs = []
        for lr in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            for a in ("SAPEX3", "SAPEX3-SP", "SAPEX2", "TV-Capped-MW", "FLOSS", "CROSS", "Static-ECMP", "Dyn-MinRTT", "Lowest-Lat"):
                for s in seeds20:
                    e1_jobs.append(("cbr", lr, a, s))
            for a in ("SAPEX3", "SAPEX3-MinRTT", "SAPEX2", "MPQUIC-OLIA", "MPQUIC-Unc", "Disjoint-OLIA",
                      "Disjoint-OLIA-BLEST", "Disjoint-OLIA-ECF", "Simple-Comp", "SAPEX3-SP", "FLOSS", "Lowest-Lat"):
                for s in seeds20:
                    e1_jobs.append(("cc", lr, a, s))
        print(f"[E1] Running {len(e1_jobs)} jobs...")
        e1_res = list(pool.map(_e1_worker, e1_jobs))
        _write_csv(os.path.join(RES_DIR, "e1_cbr_raw.csv"), [r for r in e1_res if r["mode"] == "cbr"])
        _write_csv(os.path.join(RES_DIR, "e1_cc_raw.csv"), [r for r in e1_res if r["mode"] == "cc"])
        print(f"[E1] Done ({time.time()-t0:.1f}s)")

        # E2: Stability Frontier + FIFO/AQM + Reverse Congestion
        e2a_jobs = []
        for d_ms in (30, 110, 210, 310):
            for k in (0.05, 0.10, 0.15, 0.22, 0.30, 0.40, 0.55, 0.75):
                e2a_jobs.append(("SAPEX3", d_ms, k))
                e2a_jobs.append(("SAPEX3-NoSlew", d_ms, k))
            for eta_eff in (0.035, 0.088, 0.175, 0.35, 0.70, 1.40, 2.80, 4.20):
                for a in ("SAPEX2", "TV-Capped-MW", "Undamped-Matched"):
                    e2a_jobs.append((a, d_ms, eta_eff))
        e2a_res = list(pool.map(_e2a_worker, e2a_jobs))
        _write_csv(os.path.join(RES_DIR, "e2a_stability.csv"), e2a_res)

        e2bc_jobs = []
        for a in ("SAPEX3", "SAPEX2", "TV-Capped-MW"):
            for ecn in (False, True):
                for s in seeds10:
                    e2bc_jobs.append(("fifo_aqm", a, ecn, s))
            for s in seeds10:
                e2bc_jobs.append(("rev_cong", a, False, s))
        e2bc_res = list(pool.map(_e2bc_worker, e2bc_jobs))
        _write_csv(os.path.join(RES_DIR, "e2bc_aqm_revcong.csv"), e2bc_res)
        print(f"[E2] Done ({time.time()-t0:.1f}s)")

        # E3: Causal Active Lock-In Tomography Suite
        e3a_jobs = []
        for reg in ("sync_indep", "bridge_uncong", "bridge_sat_cubic", "bridge_sat_bbr",
                    "opaque_intra_cubic", "opaque_intra_bbr", "diamond_avoid"):
            for a in ("SAPEX3", "SAPEX2", "RFC8382-SBD", "Disjoint-UMCC", "MPQUIC-Unc", "Disjoint-OLIA"):
                for s in seeds20:
                    e3a_jobs.append((reg, a, s))
        print(f"[E3a] Running {len(e3a_jobs)} SBD jobs...")
        e3a_res = list(pool.map(_e3a_worker, e3a_jobs))
        _write_csv(os.path.join(RES_DIR, "e3a_sbd_raw.csv"), e3a_res)

        e3b_jobs = [
            (nbg, sk, aqm, s)
            for nbg in (0, 1, 2, 4, 6)
            for sk in (0, 30, 80)
            for aqm in ("droptail", "codel")
            for s in seeds10
        ]
        print(f"[E3b] Running {len(e3b_jobs)} SNR frontier jobs...")
        e3b_res = list(pool.map(_e3b_worker, e3b_jobs))
        _write_csv(os.path.join(RES_DIR, "e3b_snr_frontier.csv"), e3b_res)

        e3c_jobs = [(a, s) for a in ("SAPEX3", "SAPEX2") for s in seeds20]
        e3c_res = list(pool.map(_e3c_worker, e3c_jobs))
        _write_csv(os.path.join(RES_DIR, "e3c_nontransitivity.csv"), e3c_res)
        print(f"[E3] Done ({time.time()-t0:.1f}s)")

        # E4c: Curation SPOF Benchmark (100 randomized pools)
        _write_csv(os.path.join(RES_DIR, "e4c_curation_spof.csv"), _run_curation_spof_benchmark())

        # E4: Leave-One-Out Ablation & 5-Parameter Sensitivity
        e4a_jobs = [
            (v, s)
            for v in ("SAPEX3", "SAPEX3-NoLogDet", "SAPEX3-NoWFGate", "SAPEX3-NoSlew",
                      "SAPEX3-NoTomo", "SAPEX3-MinRTT", "SAPEX3-SCMPAdv")
            for s in seeds20
        ]
        e4a_res = list(pool.map(_e4_ablation_worker, e4a_jobs))
        _write_csv(os.path.join(RES_DIR, "e4a_loo_ablation.csv"), e4a_res)

        e4s_jobs = []
        for p, vals in [
            ("kappa", [0.10, 0.16, 0.22, 0.30, 0.45]),
            ("b_slew", [0.10, 0.16, 0.22, 0.35, 0.60]),
            ("w_q", [1.0, 2.0, 3.5, 5.0, 7.0]),
            ("K", [2, 3, 4]),
        ]:
            for v in vals:
                for s in seeds10:
                    e4s_jobs.append((p, v, s))
        e4s_res = list(pool.map(_e4_sens_worker, e4s_jobs))
        _write_csv(os.path.join(RES_DIR, "e4b_sensitivity.csv"), e4s_res)
        print(f"[E4] Done ({time.time()-t0:.1f}s)")

        # E5: 0%-SCMP Failover, Spoofed SCMP Attack, & 0%-SCMP Flapping
        e5_jobs = [
            (sc, a, s)
            for sc in ("no_scmp_cut", "spoof_attack", "no_scmp_flap")
            for a in ("SAPEX3", "SAPEX3-SCMPAdv", "SAPEX2", "Disjoint-OLIA", "Simple-Comp", "FLOSS")
            for s in seeds20
        ]
        e5_res = list(pool.map(_e5_worker, e5_jobs))
        _write_csv(os.path.join(RES_DIR, "e5_failover_spoof.csv"), e5_res)
        print(f"[E5] Done ({time.time()-t0:.1f}s)")

        # E6: Incremental Deployment Coexistence
        e6_jobs = []
        for pct in (0, 25, 50, 75, 100):
            for ad in ("SAPEX3", "SAPEX2"):
                for s in seeds20:
                    e6_jobs.append(("cbr", ad, "Lowest-Lat", pct, s))
            for peer in ("CUBIC-SP", "BBR-SP", "Lowest-Lat", "MPQUIC-OLIA"):
                for s in seeds20:
                    e6_jobs.append(("cc", "SAPEX3", peer, pct, s))
        e6_res = list(pool.map(_e6_worker, e6_jobs))
        _write_csv(os.path.join(RES_DIR, "e6_coexistence.csv"), e6_res)
        print(f"[E6] Done ({time.time()-t0:.1f}s)")

        # E7: Multi-ISD Scalability (20-150 ASes)
        e7_jobs = [
            (n_as, a, s)
            for n_as in (20, 50, 100, 150)
            for a in ("SAPEX3", "SAPEX3-MinRTT", "SAPEX2", "MPQUIC-OLIA", "Disjoint-OLIA", "FLOSS")
            for s in seeds10
        ]
        e7_res = list(pool.map(_e7_worker, e7_jobs))
        _write_csv(os.path.join(RES_DIR, "e7_scalability.csv"), e7_res)
        print(f"[E7] Done ({time.time()-t0:.1f}s)")

    total_runs = (
        len(e1_jobs) + len(e2a_jobs) + len(e2bc_jobs) + len(e3a_jobs)
        + len(e3b_jobs) + len(e3c_jobs) + len(e4a_jobs) * 3 + len(e4s_jobs)
        + len(e5_jobs) + len(e6_jobs) + len(e7_jobs)
    )
    meta = {
        "total_runs": total_runs,
        "wall_seconds": round(time.time() - t0, 2),
        "workers": n_workers,
        "strict_causal": True,
    }
    with open(os.path.join(RES_DIR, "metadata.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    print(f"\nALL SUITES COMPLETED: {total_runs} strictly-causal runs in {meta['wall_seconds']}s!")


if __name__ == "__main__":
    main()
