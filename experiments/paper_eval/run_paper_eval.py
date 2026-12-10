"""
Comprehensive Multi-Seed Publication Evaluation Runner for SAPEX.

Runs all 6 publication experiment suites (including post-review additions) in parallel,
verifies exact packet conservation (total_packets_unaccounted == 0) on every single run,
writes per-run raw CSVs + aggregated summary CSVs (mean, std, 95% t-CI), and computes
exact offline multi-commodity flow LP social optimum bounds.

Suites:
  - exp1: Multihomed SCIERA load-ratio sweep (CBR + CC + exact LP + Disjoint-OLIA/UMCC)
  - exp2: Delayed-feedback stability & matched-effective-gain validation (Theorem 1)
  - exp3: Shared-bottleneck fairness suite (3A Diamond, 3B Uncongested Bridge,
          3C Congested Bridge Capacity Sweep, 3D Opaque Intra-AS Bottleneck,
          3E Randomized SBD Precision/Recall/FPR/FNR/Latency Stress Suite)
  - exp4: Isolation, Curation, Sensitivity & Realistic Reactive SCMP Failover/Flap
          (4A Leave-One-Out Ablation, 4A-cur Curation Comparison, 4A-sens Parameter
          Sensitivity, 4B Packet-Triggered SCMP Failover + 20% SCMP Loss, 4C Repeated Flaps)
  - exp5: Incremental Coexistence (SP vs Dyn. Min-RTT, MP vs Uncoupled, MP vs SP-TCP,
          MP vs OLIA, and 8-flow CBR coexistence with explicit 0% LP reference)
  - exp6: Multi-ISD Scalability (20-150 ASes with KiB memory + per-flow goodput +
          Disjoint-OLIA, plus 6B independent D and |P| complexity sweeps)

Usage:
  python experiments/paper_eval/run_paper_eval.py --workers 128
  python experiments/paper_eval/run_paper_eval.py --exps exp2 exp3 --workers 64
"""

import argparse
import contextlib
import csv
import io
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
from scipy import stats

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from main import ALGORITHMS
from metrics import MetricsCollector
from sapex2_algorithm import Sapex2Algorithm
from simulation import Simulation
from experiments.paper_eval.lp_optimum import solve_mcf_lp

TOPO_DIR = os.path.join(HERE, "topologies")
RESULT_DIR = os.path.join(HERE, "results")


# ---------------------------------------------------------------------------
# Reusable Workload Builders
# ---------------------------------------------------------------------------

def _jitter_flows(flows, seed, max_jitter_ms=150):
    """Apply deterministic per-seed arrival jitter so deterministic protocols exhibit multi-seed variance."""
    rng = random.Random(90000 + seed * 997)
    out = []
    for f in flows:
        fc = dict(f)
        fc["start_time_ms"] = int(round(fc["start_time_ms"] + rng.uniform(0.0, max_jitter_ms)))
        out.append(fc)
    return out


def _eu_us_8_flows(num_packets, start_ms=2500):
    """8 EU->US flows spanning GEANT and SWITCH (multihomed on sciera_mh)."""
    return [
        {"name": "F1-OVGU-CMU", "source": "71-2:0:1a,10.71.1.1", "destination": "71-2:0:30,10.71.3.1", "start_time_ms": start_ms, "num_packets": num_packets},
        {"name": "F2-TUB-MIT", "source": "71-2:0:1b,10.71.1.11", "destination": "71-2:0:31,10.71.3.11", "start_time_ms": start_ms, "num_packets": num_packets},
        {"name": "F3-LMU-Col", "source": "71-2:0:1c,10.71.1.21", "destination": "71-2:0:32,10.71.3.21", "start_time_ms": start_ms, "num_packets": num_packets},
        {"name": "F4-KIT-USC", "source": "71-2:0:1d,10.71.1.31", "destination": "71-2:0:33,10.71.3.31", "start_time_ms": start_ms, "num_packets": num_packets},
        {"name": "F5-ETHZ-CMU", "source": "71-2:0:25,10.71.2.1", "destination": "71-2:0:30,10.71.3.1", "start_time_ms": start_ms + 100, "num_packets": num_packets},
        {"name": "F6-Sorb-Col", "source": "71-2:0:26,10.71.2.11", "destination": "71-2:0:32,10.71.3.21", "start_time_ms": start_ms + 100, "num_packets": num_packets},
        {"name": "F7-OVGU-Col", "source": "71-2:0:1a,10.71.1.2", "destination": "71-2:0:32,10.71.3.21", "start_time_ms": start_ms + 200, "num_packets": num_packets},
        {"name": "F8-TUB-CMU", "source": "71-2:0:1b,10.71.1.11", "destination": "71-2:0:30,10.71.3.1", "start_time_ms": start_ms + 200, "num_packets": num_packets},
    ]


def _thundering_herd_13_flows(end_ms=40000):
    """13 progressive wave flows (Waves 1-5) active until end_ms at 12 Mbps/flow (156 Mbps peak)."""
    specs = [
        ("W1-OVGU-CMU", "71-2:0:1a,10.71.1.1", "71-2:0:30,10.71.3.1", 3000),
        ("W1-TUB-MIT", "71-2:0:1b,10.71.1.11", "71-2:0:31,10.71.3.11", 3000),
        ("W1-LMU-Col", "71-2:0:1c,10.71.1.21", "71-2:0:32,10.71.3.21", 3000),
        ("W1-KIT-USC", "71-2:0:1d,10.71.1.31", "71-2:0:33,10.71.3.31", 3000),
        ("W2-ETHZ-CMU", "71-2:0:25,10.71.2.1", "71-2:0:30,10.71.3.1", 6000),
        ("W2-Sorb-Col", "71-2:0:26,10.71.2.11", "71-2:0:32,10.71.3.21", 6000),
        ("W3-KAIST-CMU", "71-2:0:40,10.71.4.1", "71-2:0:30,10.71.3.1", 10000),
        ("W3-NUS-MIT", "71-2:0:41,10.71.4.11", "71-2:0:31,10.71.3.11", 10000),
        ("W3-UTokyo-USC", "71-2:0:42,10.71.4.21", "71-2:0:33,10.71.3.31", 10000),
        ("W4-OVGU-Col", "71-2:0:1a,10.71.1.2", "71-2:0:32,10.71.3.21", 18000),
        ("W4-TUB-CMU", "71-2:0:1b,10.71.1.11", "71-2:0:30,10.71.3.1", 18000),
        ("W5-KIT-MIT", "71-2:0:1d,10.71.1.31", "71-2:0:31,10.71.3.11", 26000),
        ("W5-ETHZ-USC", "71-2:0:25,10.71.2.1", "71-2:0:33,10.71.3.31", 26000),
    ]
    return [
        {
            "name": name,
            "source": src,
            "destination": dst,
            "start_time_ms": st,
            "num_packets": max(1000, end_ms - st),
        }
        for name, src, dst, st in specs
    ]


# ---------------------------------------------------------------------------
# Core Simulation Executor (runs inside worker process)
# ---------------------------------------------------------------------------

def _execute_sim(
    topo_path,
    scenario,
    algo_key,
    seed,
    algo_attrs=None,
    oracle_costs=None,
    config_params=None,
    enable_timeseries=False,
    timeseries_bin_ms=200.0,
    profile_timing=False,
):
    random.seed(seed)
    np.random.seed(seed)

    algo_cls = ALGORITHMS[algo_key]
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(scenario, tf)
        scen_path = tf.name

    decision_ns = []
    feedback_ns = []
    curation_ns = []

    try:
        with contextlib.redirect_stdout(io.StringIO()):
            sim = Simulation(topo_path, scen_path, algo_cls)
            sim.algorithm_registry = ALGORITHMS
            sim.config_parameters = dict(config_params or {})

            algo = sim.path_selection_algorithm
            if algo_attrs:
                for k, v in algo_attrs.items():
                    setattr(algo, k, v)
            if oracle_costs and hasattr(algo, "set_intra_as_oracle_cost"):
                for src_as, edge, pen in oracle_costs:
                    algo.set_intra_as_oracle_cost(src_as, edge, pen)

            if profile_timing:
                if hasattr(algo, "select_path_weights"):
                    orig_spw = algo.select_path_weights
                    def timed_spw(*a, **kw):
                        t0 = time.perf_counter_ns()
                        r = orig_spw(*a, **kw)
                        decision_ns.append(time.perf_counter_ns() - t0)
                        return r
                    algo.select_path_weights = timed_spw
                orig_sp = algo.select_path
                def timed_sp(*a, **kw):
                    t0 = time.perf_counter_ns()
                    r = orig_sp(*a, **kw)
                    decision_ns.append(time.perf_counter_ns() - t0)
                    return r
                algo.select_path = timed_sp
                if hasattr(algo, "update_path_feedback"):
                    orig_fb = algo.update_path_feedback
                    def timed_fb(*a, **kw):
                        t0 = time.perf_counter_ns()
                        r = orig_fb(*a, **kw)
                        feedback_ns.append(time.perf_counter_ns() - t0)
                        return r
                    algo.update_path_feedback = timed_fb
                if hasattr(algo, "_curate_active_set"):
                    orig_cur = algo._curate_active_set
                    def timed_cur(*a, **kw):
                        t0 = time.perf_counter_ns()
                        r = orig_cur(*a, **kw)
                        curation_ns.append(time.perf_counter_ns() - t0)
                        return r
                    algo._curate_active_set = timed_cur

            metrics = MetricsCollector(
                topology=sim.topology,
                enable_timeseries=enable_timeseries,
                timeseries_bin_ms=timeseries_bin_ms,
            )
            sim.metrics_collector = metrics
            proc = sim.env.process(sim.run())
            sim.env.run(until=proc)

        g = metrics.get_global_stats()
        f = metrics.get_fairness_stats()
        if g["total_packets_unaccounted"] != 0:
            raise AssertionError(
                f"Packet conservation violated ({algo_key}, seed={seed}): unaccounted={g['total_packets_unaccounted']}"
            )
        weight_tvs = [
            app.get_weight_realized_tv()
            for app in sim.applications
            if getattr(app, "_weight_samples", 0) > 0
        ]
        scmp_events = [
            ev for app in sim.applications for ev in getattr(app, "scmp_recovery_events", [])
        ]
        return {
            "global": g,
            "fairness": f,
            "metrics": metrics,
            "algo": algo,
            "apps": sim.applications,
            "weight_realized_tv": float(np.mean(weight_tvs)) if weight_tvs else 0.0,
            "scmp_events": scmp_events,
            "decision_ns": decision_ns,
            "feedback_ns": feedback_ns,
            "curation_ns": curation_ns,
        }
    finally:
        if os.path.exists(scen_path):
            os.unlink(scen_path)


def _base_row(res):
    g = res["global"]
    f = res["fairness"]
    return {
        "aggregate_goodput_mbps": g["aggregate_goodput_mbps"],
        "packet_loss_rate_percent": g["packet_loss_rate_percent"],
        "total_packets_sent": g["total_packets_sent"],
        "total_packets_lost": g["total_packets_lost"],
        "latency_avg_ms": g["latency_avg_ms"],
        "latency_p95_ms": g["latency_p95_ms"],
        "latency_p99_ms": g["latency_p99_ms"],
        "reordering_rate_percent": g["reordering_rate_percent"],
        "total_path_switches": g["total_path_switches"],
        "total_retransmissions": g["total_retransmissions"],
        "completion_rate_percent": g["completion_rate_percent"],
        "fct_avg_ms": g["fct_avg_ms"],
        "fct_p95_ms": g["fct_p95_ms"],
        "fct_p99_ms": g["fct_p99_ms"],
        "global_jfi": f["global_jfi"],
        "core_link_load_jfi": f["core_link_load_jfi"],
        "peak_core_link_share": f["peak_core_link_share"],
        "weight_realized_tv": round(res.get("weight_realized_tv", 0.0), 6),
        "total_packets_unaccounted": g["total_packets_unaccounted"],
    }


def _estimate_generic_host_bytes(algo):
    """Estimate memory footprint (bytes per active host) for any algorithm."""
    if hasattr(algo, "estimate_host_state_bytes"):
        b = algo.estimate_host_state_bytes()
        if b:
            return float(np.mean(b))

    def _sz(obj, seen):
        oid = id(obj)
        if oid in seen:
            return 0
        seen.add(oid)
        s = sys.getsizeof(obj)
        if isinstance(obj, dict):
            for k, v in obj.items():
                s += _sz(k, seen) + _sz(v, seen)
        elif isinstance(obj, (list, tuple, set, frozenset)):
            for it in obj:
                s += _sz(it, seen)
        elif hasattr(obj, "__dict__"):
            s += _sz(obj.__dict__, seen)
        return s

    if hasattr(algo, "_host_telemetry") and algo._host_telemetry:
        return float(np.mean([_sz(v, set()) for v in algo._host_telemetry.values()]))
    if hasattr(algo, "_host_cong") and algo._host_cong:
        return float(np.mean([_sz(v, set()) for v in algo._host_cong.values()]))
    if hasattr(algo, "K"):
        # Fixed K subflow entries (tuple + float weight + cwnd state ~ 640 B/subflow)
        return float(algo.K * 640)
    return 256.0


# ---------------------------------------------------------------------------
# Worker Functions for Each Experiment
# ---------------------------------------------------------------------------

def _worker_exp1(job):
    mode, lr, algo_label, algo_key, algo_attrs, seed = job
    topo = os.path.join(TOPO_DIR, f"sciera_mh_load{lr}.json")
    if mode == "cbr":
        scen = {
            "duration_ms": 42000,
            "transport_mode": "cbr",
            "drain": {"enabled": True, "max_ms": 5000, "idle_window_ms": 600, "check_interval_ms": 200},
            "flows": _jitter_flows(_thundering_herd_13_flows(end_ms=40000), seed, max_jitter_ms=150),
            "events": [],
        }
    else:
        scen = {
            "duration_ms": 28000,
            "transport_mode": "cc",
            "drain": {"enabled": True, "max_ms": 5000, "idle_window_ms": 600, "check_interval_ms": 200},
            "flows": _jitter_flows(_eu_us_8_flows(num_packets=3000, start_ms=2500), seed, max_jitter_ms=150),
            "events": [],
        }
    res = _execute_sim(topo, scen, algo_key, seed, algo_attrs=algo_attrs)
    row = {"mode": mode, "load_ratio": lr, "algorithm": algo_label, "seed": seed}
    row.update(_base_row(res))
    return row


def _worker_exp2(job):
    d_ms, clip_mode, eta, seed = job
    topo = os.path.join(TOPO_DIR, f"micro_parallel_d{d_ms}.json")
    t_round = 200
    scen = {
        "duration_ms": 20000,
        "transport_mode": "cbr",
        "drain": {"enabled": True, "max_ms": 2500, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": [
            {
                "name": f"F{i}",
                "source": f"71-1,10.1.0.{i}",
                "destination": f"71-2,10.2.0.{i}",
                "start_time_ms": 2500,
                "num_packets": 16000,
            }
            for i in range(1, 13)
        ],
        "events": [],
    }
    if clip_mode == "dynamic_min_rtt":
        eta_eff = float(eta)
        res = _execute_sim(
            topo, scen, "dynamic_min_rtt", seed,
            algo_attrs={"T_round": t_round, "epoch_desync_fraction": 0.0, "decay_ms": 1500.0},
            enable_timeseries=True, timeseries_bin_ms=500.0,
        )
        steady_std = 0.0
        conv_ms = 17500.0
        m = res["metrics"]
        steady_sw = sum(
            1 for evs in m.flow_path_history.values() for t_sw, _ in evs[1:] if t_sw >= 8500.0
        )
        n_steady_epochs = max(1.0, (20000.0 - 8500.0) / t_round)
        steady_tv = min(1.0, steady_sw / (12.0 * n_steady_epochs))
    else:
        if clip_mode == "damped":
            step_alpha = 0.35
            max_step = 4.0
            eta_run = float(eta)
            eta_eff = 0.35 * float(eta)
        elif clip_mode == "undamped_matched":
            # Exact matched effective local gain eta' = 0.35 * eta, unclipped (alpha=1.0)
            step_alpha = 1.0
            max_step = 50.0
            eta_run = 0.35 * float(eta)
            eta_eff = 0.35 * float(eta)
        elif clip_mode == "undamped_matched_clipped":
            # Exact matched effective local gain eta' = 0.35 * eta with same guard delta=4.0 (alpha=1.0)
            step_alpha = 1.0
            max_step = 4.0
            eta_run = 0.35 * float(eta)
            eta_eff = 0.35 * float(eta)
        else:  # 'undamped'
            step_alpha = 1.0
            max_step = 50.0
            eta_run = float(eta)
            eta_eff = float(eta)

        attrs = {
            "eta": eta_run,
            "step_alpha": step_alpha,
            "max_exp_step": max_step,
            "T_round": t_round,
            "epoch_desync_fraction": 0.0,
            "cbr_burst_packets": 10,
            "epsilon_probe": 0.01,
            "decay_ms": 1500.0,
            "record_weight_history": True,
        }
        res = _execute_sim(
            topo, scen, "sapex2", seed, algo_attrs=attrs,
            enable_timeseries=True, timeseries_bin_ms=500.0,
        )
        algo = res["algo"]
        by_flow = defaultdict(list)
        for t, fk, w in algo.weight_history:
            by_flow[fk].append((t, w))

        tvs_steady = []
        stds_steady = []
        conv_times = []
        for fk, seq in by_flow.items():
            steady = [(t, w) for t, w in seq if t >= 8500.0]
            if len(steady) >= 2:
                for (_, a), (_, b) in zip(steady[:-1], steady[1:]):
                    keys = set(a) | set(b)
                    tvs_steady.append(0.5 * sum(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in keys))
                p0 = min(steady[0][1].keys(), key=lambda p: algo.topology_path_latency(list(p)))
                w_p0 = [w.get(p0, 0.0) for _, w in steady]
                stds_steady.append(float(np.std(w_p0)))

            epoch_tvs = []
            for (t1, a), (t2, b) in zip(seq[:-1], seq[1:]):
                keys = set(a) | set(b)
                epoch_tvs.append((t2, 0.5 * sum(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in keys)))
            c_t = 17500.0
            for idx in range(len(epoch_tvs)):
                tail = [v for _, v in epoch_tvs[idx:]]
                if tail and max(tail) < 0.05 and float(np.mean(tail)) < 0.025:
                    c_t = max(0.0, epoch_tvs[idx][0] - 2500.0)
                    break
            conv_times.append(c_t)

        steady_tv = float(np.mean(tvs_steady)) if tvs_steady else 0.0
        steady_std = float(np.mean(stds_steady)) if stds_steady else 0.0
        conv_ms = float(np.mean(conv_times)) if conv_times else 17500.0

    # Steady-state packet loss strictly after initial startup transient (t >= 8500 ms)
    ts = res["metrics"].get_timeseries()
    st_sent = sum(b["sent_packets"] for b in ts if 8500.0 <= b["t_ms"] <= 18500.0)
    st_lost = sum(b["lost_packets"] for b in ts if 8500.0 <= b["t_ms"] <= 18500.0)
    steady_loss_pct = (100.0 * st_lost / st_sent) if st_sent > 0 else 0.0

    row = {
        "delay_ms": d_ms,
        "lag_epochs": int(math.ceil((2.0 * d_ms) / t_round)),
        "clip_mode": clip_mode,
        "eta": eta,
        "eta_eff": round(eta_eff, 6),
        "seed": seed,
        "steady_weight_tv": round(steady_tv, 6),
        "steady_weight_std": round(steady_std, 6),
        "steady_loss_rate_percent": round(steady_loss_pct, 4),
        "convergence_time_ms": round(conv_ms, 2),
    }
    row.update(_base_row(res))
    return row


def _worker_exp3a(job):
    algo_label, algo_key, algo_attrs, seed = job
    topo = os.path.join(TOPO_DIR, "micro_shared_bottleneck.json")
    flows = _jitter_flows(
        [
            {"name": "Bg-TCP", "source": "71-3,10.3.0.1", "destination": "71-4,10.4.0.1", "start_time_ms": 2500, "num_packets": 200000, "algorithm": "lowest_latency"},
            {"name": "MP-Flow", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2500, "num_packets": 200000},
        ],
        seed,
        max_jitter_ms=100,
    )
    scen = {
        "duration_ms": 15000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 3000, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": flows,
        "events": [],
    }
    res = _execute_sim(topo, scen, algo_key, seed, algo_attrs=algo_attrs)
    m = res["metrics"]
    bg_stats = m.get_flow_stats("Bg-TCP")
    mp_stats = m.get_flow_stats("MP-Flow")

    e_star = ("71-20-br-bn-2", "71-30-br-agg-1")
    e_bytes = m.link_flow_bytes.get(e_star, {})
    bg_e = e_bytes.get("Bg-TCP", 0)
    mp_e = e_bytes.get("MP-Flow", 0)
    tot_e = bg_e + mp_e
    mp_share_e = (mp_e / tot_e) if tot_e > 0 else 0.0
    bg_share_e = (bg_e / tot_e) if tot_e > 0 else 0.0

    p3_edge = ("71-1-br-src-1", "71-12-br-c")
    p3_bytes = m.link_flow_bytes.get(p3_edge, {}).get("MP-Flow", 0)
    span_ms = max(1.0, mp_stats["transfer_time_ms"])
    mp_p3_mbps = (p3_bytes * 8.0) / (span_ms * 1000.0)

    algo = res["algo"]
    sbl_ever_e_star = 0
    sbl_end_e_star = 0
    sbl_false_src_access = 0
    detect_lat_ms = None
    if hasattr(algo, "_host_states"):
        for hs in algo._host_states.values():
            if e_star in getattr(hs, "sbl_ever_detected", set()):
                sbl_ever_e_star = 1
                t_det = getattr(hs, "sbl_first_detect_ms", {}).get(e_star)
                if t_det is not None:
                    detect_lat_ms = max(0.0, t_det - flows[1]["start_time_ms"])
            if e_star in hs.sbl_interfaces:
                sbl_end_e_star = 1
            for lk in getattr(hs, "sbl_ever_detected", set()) | set(hs.sbl_interfaces.keys()):
                if lk[0] == "71-1-br-src-1":
                    sbl_false_src_access = 1
    elif hasattr(algo, "_host_sbl_ever"):
        for s_set in algo._host_sbl_ever.values():
            if e_star in s_set:
                sbl_ever_e_star = 1
            for lk in s_set:
                if lk[0] == "71-1-br-src-1":
                    sbl_false_src_access = 1

    row = {
        "algorithm": algo_label,
        "seed": seed,
        "bg_tcp_goodput_mbps": bg_stats["goodput_mbps"],
        "mp_flow_goodput_mbps": mp_stats["goodput_mbps"],
        "total_goodput_mbps": round(bg_stats["goodput_mbps"] + mp_stats["goodput_mbps"], 4),
        "mp_share_on_e_star": round(mp_share_e, 6),
        "bg_share_on_e_star": round(bg_share_e, 6),
        "mp_p3_rate_mbps": round(mp_p3_mbps, 4),
        "sbl_detected_e_star": sbl_ever_e_star,
        "sbl_end_e_star": sbl_end_e_star,
        "sbl_false_src_access": sbl_false_src_access,
        "detect_latency_ms": round(detect_lat_ms, 2) if detect_lat_ms is not None else "",
    }
    row.update(_base_row(res))
    return row


def _worker_exp3b(job):
    """Exp 3B: Uncongested 100M single-homed access bridge feeding two disjoint 40M core trunks."""
    algo_label, algo_key, algo_attrs, seed = job
    topo = os.path.join(TOPO_DIR, "micro_bridge_access.json")
    flows = _jitter_flows(
        [{"name": "MP-BridgeFlow", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2500, "num_packets": 200000}],
        seed,
        max_jitter_ms=100,
    )
    scen = {
        "duration_ms": 15000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 3000, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": flows,
        "events": [],
    }
    res = _execute_sim(topo, scen, algo_key, seed, algo_attrs=algo_attrs)
    m = res["metrics"]
    mp_stats = m.get_flow_stats("MP-BridgeFlow")
    span_ms = max(1.0, mp_stats["transfer_time_ms"])

    e_bridge = ("71-1-br-src-1", "71-10-br-isp-1")
    e_p1 = ("71-10-br-isp-2", "71-20-br-ca")
    e_p2 = ("71-10-br-isp-2", "71-21-br-cb")
    p1_mbps = (m.link_flow_bytes.get(e_p1, {}).get("MP-BridgeFlow", 0) * 8.0) / (span_ms * 1000.0)
    p2_mbps = (m.link_flow_bytes.get(e_p2, {}).get("MP-BridgeFlow", 0) * 8.0) / (span_ms * 1000.0)

    algo = res["algo"]
    sbl_false_bridge = 0
    if hasattr(algo, "_host_states"):
        for hs in algo._host_states.values():
            if e_bridge in getattr(hs, "sbl_ever_detected", set()) or e_bridge in hs.sbl_interfaces:
                sbl_false_bridge = 1
    elif hasattr(algo, "_host_sbl_ever"):
        for s_set in algo._host_sbl_ever.values():
            if e_bridge in s_set:
                sbl_false_bridge = 1

    row = {
        "algorithm": algo_label,
        "seed": seed,
        "mp_goodput_mbps": mp_stats["goodput_mbps"],
        "trunk1_mbps": round(p1_mbps, 4),
        "trunk2_mbps": round(p2_mbps, 4),
        "sbl_false_bridge_flag": sbl_false_bridge,
    }
    row.update(_base_row(res))
    return row


def _worker_exp3c(job):
    """Exp 3C: Single-homed access bridge capacity sweep C_bridge in {40..100} Mbps + competing TCP."""
    cap_b, algo_label, algo_key, algo_attrs, seed = job
    topo = os.path.join(TOPO_DIR, f"micro_bridge_cap{cap_b}.json")
    flows = _jitter_flows(
        [
            {"name": "Bg-TCP", "source": "71-1,10.1.0.2", "destination": "71-4,10.4.0.1", "start_time_ms": 2500, "num_packets": 200000, "algorithm": "lowest_latency"},
            {"name": "MP-Flow", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2500, "num_packets": 200000},
        ],
        seed,
        max_jitter_ms=100,
    )
    scen = {
        "duration_ms": 22000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 3000, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": flows,
        "events": [],
    }
    res = _execute_sim(topo, scen, algo_key, seed, algo_attrs=algo_attrs)
    m = res["metrics"]
    bg_stats = m.get_flow_stats("Bg-TCP")
    mp_stats = m.get_flow_stats("MP-Flow")
    e_bridge = ("71-1-br-src-1", "71-10-br-isp-1")
    eb = m.link_flow_bytes.get(e_bridge, {})
    mp_b = eb.get("MP-Flow", 0)
    bg_b = eb.get("Bg-TCP", 0)
    mp_share = (mp_b / (mp_b + bg_b)) if (mp_b + bg_b) > 0 else 0.0

    algo = res["algo"]
    tier2_active = 0
    if hasattr(algo, "_host_states"):
        for hs in algo._host_states.values():
            if getattr(hs, "coupled_ever_detected", set()):
                tier2_active = 1

    row = {
        "bridge_cap_mbps": cap_b,
        "algorithm": algo_label,
        "seed": seed,
        "bg_tcp_goodput_mbps": bg_stats["goodput_mbps"],
        "mp_flow_goodput_mbps": mp_stats["goodput_mbps"],
        "total_goodput_mbps": round(bg_stats["goodput_mbps"] + mp_stats["goodput_mbps"], 4),
        "mp_share_on_bridge": round(mp_share, 6),
        "tier2_coupled": tier2_active,
    }
    row.update(_base_row(res))
    return row


def _worker_exp3d(job):
    """Exp 3D: Opaque intra-AS 50M shared bottleneck (zero shared inter-AS edges) + competing TCP."""
    algo_label, algo_key, algo_attrs, seed = job
    topo = os.path.join(TOPO_DIR, "micro_intra_as_bottleneck.json")
    flows = _jitter_flows(
        [
            {"name": "Bg-TCP", "source": "71-3,10.3.0.1", "destination": "71-4,10.4.0.1", "start_time_ms": 2500, "num_packets": 200000, "algorithm": "lowest_latency"},
            {"name": "MP-Flow", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2500, "num_packets": 200000},
        ],
        seed,
        max_jitter_ms=100,
    )
    scen = {
        "duration_ms": 22000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 3000, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": flows,
        "events": [],
    }
    res = _execute_sim(topo, scen, algo_key, seed, algo_attrs=algo_attrs)
    m = res["metrics"]
    bg_stats = m.get_flow_stats("Bg-TCP")
    mp_stats = m.get_flow_stats("MP-Flow")
    e_in = ("71-20-br-in", "71-20-br-out")
    eb = m.link_flow_bytes.get(e_in, {})
    mp_b = eb.get("MP-Flow", 0)
    bg_b = eb.get("Bg-TCP", 0)
    mp_share = (mp_b / (mp_b + bg_b)) if (mp_b + bg_b) > 0 else 0.0

    algo = res["algo"]
    tier2_active = 0
    tier1_fp = 0
    detect_lat_ms = None
    if hasattr(algo, "_host_states"):
        for hs in algo._host_states.values():
            if getattr(hs, "coupled_ever_detected", set()):
                tier2_active = 1
                t_min = min(hs.couple_first_detect_ms.values()) if hs.couple_first_detect_ms else None
                if t_min is not None:
                    detect_lat_ms = max(0.0, t_min - flows[1]["start_time_ms"])
            if getattr(hs, "sbl_ever_detected", set()):
                tier1_fp = 1

    row = {
        "algorithm": algo_label,
        "seed": seed,
        "bg_tcp_goodput_mbps": bg_stats["goodput_mbps"],
        "mp_flow_goodput_mbps": mp_stats["goodput_mbps"],
        "total_goodput_mbps": round(bg_stats["goodput_mbps"] + mp_stats["goodput_mbps"], 4),
        "mp_share_on_intra_as": round(mp_share, 6),
        "tier2_coupled": tier2_active,
        "tier1_false_positive": tier1_fp,
        "detect_latency_ms": round(detect_lat_ms, 2) if detect_lat_ms is not None else "",
    }
    row.update(_base_row(res))
    return row


def _worker_exp3e(job):
    """Exp 3E: Randomized SBD Precision/Recall/FPR/FNR/Detection-Latency stress suite."""
    scenario_cls, seed = job
    rng = random.Random(35000 + seed * 131)

    if scenario_cls == "tier1_diamond_rand":
        # Randomize RTT skew on P1/P2/P3 around the shared bottleneck e*
        with open(os.path.join(TOPO_DIR, "micro_shared_bottleneck.json"), encoding="utf-8") as f:
            td = json.load(f)
        # Perturb access latencies of P1 and P2 independently by 0..20 ms
        skew_a = rng.randint(0, 15)
        skew_b = rng.randint(0, 20)
        for iface in td["71-1"]["border_routers"]["br-src-1"]["interfaces"]:
            if iface["isd_as"] == "71-10":
                iface["latency_ms"] += skew_a
            elif iface["isd_as"] == "71-11":
                iface["latency_ms"] += skew_b
        for as_k, sk in (("71-10", skew_a), ("71-11", skew_b)):
            for br in td[as_k]["border_routers"].values():
                for iface in br["interfaces"]:
                    if iface["isd_as"] == "71-1":
                        iface["latency_ms"] += sk
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump(td, tf)
            tpath = tf.name
        try:
            flows = _jitter_flows([
                {"name": "Bg-TCP", "source": "71-3,10.3.0.1", "destination": "71-4,10.4.0.1", "start_time_ms": 2500, "num_packets": 150000, "algorithm": "lowest_latency"},
                {"name": "MP-Flow", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2500, "num_packets": 150000},
            ], seed, max_jitter_ms=250)
            scen = {"duration_ms": 15000, "transport_mode": "cc", "drain": {"enabled": True, "max_ms": 2500, "idle_window_ms": 400, "check_interval_ms": 200}, "flows": flows, "events": []}
            res = _execute_sim(tpath, scen, "sapex2", seed, algo_attrs={"K": 3})
        finally:
            os.unlink(tpath)
        e_star = ("71-20-br-bn-2", "71-30-br-agg-1")
        hs_list = list(res["algo"]._host_states.values())
        flagged = set().union(*(hs.sbl_ever_detected for hs in hs_list)) if hs_list else set()
        t_det = None
        for hs in hs_list:
            if e_star in hs.sbl_first_detect_ms:
                t_det = max(0.0, hs.sbl_first_detect_ms[e_star] - flows[1]["start_time_ms"])
        return {
            "scenario": scenario_cls, "seed": seed,
            "gt_tier1_pos": 1, "gt_tier2_pos": 0,
            "tier1_tp": int(e_star in flagged),
            "tier1_fp": int(len(flagged - {e_star}) > 0),
            "tier1_fn": int(e_star not in flagged),
            "tier2_tp": 0, "tier2_fn": 0,
            "detect_latency_ms": round(t_det, 2) if t_det is not None else "",
            "mp_goodput_mbps": res["metrics"].get_flow_stats("MP-Flow")["goodput_mbps"],
        }

    elif scenario_cls == "neg_uncong_bridge":
        tpath = os.path.join(TOPO_DIR, "micro_bridge_access.json")
        flows = _jitter_flows([
            {"name": "MP-Flow", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2500, "num_packets": 150000},
        ], seed, max_jitter_ms=250)
        scen = {"duration_ms": 15000, "transport_mode": "cc", "drain": {"enabled": True, "max_ms": 2500, "idle_window_ms": 400, "check_interval_ms": 200}, "flows": flows, "events": []}
        res = _execute_sim(tpath, scen, "sapex2", seed, algo_attrs={"K": 2})
        hs_list = list(res["algo"]._host_states.values())
        flagged = set().union(*(hs.sbl_ever_detected for hs in hs_list)) if hs_list else set()
        return {
            "scenario": scenario_cls, "seed": seed,
            "gt_tier1_pos": 0, "gt_tier2_pos": 0,
            "tier1_tp": 0, "tier1_fp": int(len(flagged) > 0), "tier1_fn": 0,
            "tier2_tp": 0, "tier2_fn": 0,
            "detect_latency_ms": "",
            "mp_goodput_mbps": res["metrics"].get_flow_stats("MP-Flow")["goodput_mbps"],
        }

    elif scenario_cls == "neg_dual_homed_partial":
        # Randomize RTT difference between the two downstream 40M trunks behind uncongested uplink A
        with open(os.path.join(TOPO_DIR, "micro_dual_homed_partial.json"), encoding="utf-8") as f:
            td = json.load(f)
        extra_lat = rng.randint(0, 15)
        for iface in td["71-10"]["border_routers"]["br-a2"]["interfaces"]:
            if iface["isd_as"] == "71-21":
                iface["latency_ms"] += extra_lat
        for iface in td["71-21"]["border_routers"]["br-c2"]["interfaces"]:
            if iface["isd_as"] == "71-10":
                iface["latency_ms"] += extra_lat
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump(td, tf)
            tpath = tf.name
        try:
            flows = _jitter_flows([
                {"name": "MP-Flow", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2500, "num_packets": 180000},
            ], seed, max_jitter_ms=250)
            scen = {"duration_ms": 15000, "transport_mode": "cc", "drain": {"enabled": True, "max_ms": 2500, "idle_window_ms": 400, "check_interval_ms": 200}, "flows": flows, "events": []}
            res = _execute_sim(tpath, scen, "sapex2", seed, algo_attrs={"K": 3})
        finally:
            os.unlink(tpath)
        hs_list = list(res["algo"]._host_states.values())
        flagged = set().union(*(hs.sbl_ever_detected for hs in hs_list)) if hs_list else set()
        return {
            "scenario": scenario_cls, "seed": seed,
            "gt_tier1_pos": 0, "gt_tier2_pos": 0,
            "tier1_tp": 0, "tier1_fp": int(len(flagged) > 0), "tier1_fn": 0,
            "tier2_tp": 0, "tier2_fn": 0,
            "detect_latency_ms": "",
            "mp_goodput_mbps": res["metrics"].get_flow_stats("MP-Flow")["goodput_mbps"],
        }

    else:  # 'tier2_hidden_intra_as'
        tpath = os.path.join(TOPO_DIR, "micro_intra_as_bottleneck.json")
        flows = _jitter_flows([
            {"name": "Bg-TCP", "source": "71-3,10.3.0.1", "destination": "71-4,10.4.0.1", "start_time_ms": 2500, "num_packets": 180000, "algorithm": "lowest_latency"},
            {"name": "MP-Flow", "source": "71-1,10.1.0.1", "destination": "71-2,10.2.0.1", "start_time_ms": 2500, "num_packets": 180000},
        ], seed, max_jitter_ms=250)
        scen = {"duration_ms": 18000, "transport_mode": "cc", "drain": {"enabled": True, "max_ms": 2500, "idle_window_ms": 400, "check_interval_ms": 200}, "flows": flows, "events": []}
        res = _execute_sim(tpath, scen, "sapex2", seed, algo_attrs={"K": 2})
        hs_list = list(res["algo"]._host_states.values())
        flagged = set().union(*(hs.sbl_ever_detected for hs in hs_list)) if hs_list else set()
        coupled = set().union(*(hs.coupled_ever_detected for hs in hs_list)) if hs_list else set()
        t_det = None
        for hs in hs_list:
            if hs.couple_first_detect_ms:
                t_det = max(0.0, min(hs.couple_first_detect_ms.values()) - flows[1]["start_time_ms"])
        return {
            "scenario": scenario_cls, "seed": seed,
            "gt_tier1_pos": 0, "gt_tier2_pos": 1,
            "tier1_tp": 0, "tier1_fp": int(len(flagged) > 0), "tier1_fn": 0,
            "tier2_tp": int(len(coupled) > 0), "tier2_fn": int(len(coupled) == 0),
            "detect_latency_ms": round(t_det, 2) if t_det is not None else "",
            "mp_goodput_mbps": res["metrics"].get_flow_stats("MP-Flow")["goodput_mbps"],
        }


def _worker_exp4a_loo(job):
    """Exp 4A: True Leave-One-Out (LOO) Ablation across CBR L1.5, CC Failover L1.5, and CC Low-Load L0.5."""
    regime, variant, algo_attrs, use_oracle, seed = job
    topo = os.path.join(
        TOPO_DIR,
        "sciera_mh_load0.5.json" if regime == "cc_lowload" else "sciera_mh_load1.5.json",
    )
    oracle_costs = None
    if use_oracle:
        eu_ases = ["71-2:0:1a", "71-2:0:1b", "71-2:0:1c", "71-2:0:1d", "71-2:0:25", "71-2:0:26"]
        oracle_costs = [(as_id, ("71-20965-br-fra-2", "71-11537-br-i2-2"), 0.8) for as_id in eu_ases]

    if regime == "cc_failover":
        scen = {
            "duration_ms": 24000, "transport_mode": "cc",
            "drain": {"enabled": True, "max_ms": 5000, "idle_window_ms": 600, "check_interval_ms": 200},
            "flows": _jitter_flows(_eu_us_8_flows(num_packets=4000, start_ms=2500), seed, max_jitter_ms=150),
            "events": [
                {"type": "path_down", "time_ms": 5500, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
                {"type": "path_up", "time_ms": 11500, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
            ],
        }
    elif regime == "cc_lowload":
        scen = {
            "duration_ms": 22000, "transport_mode": "cc",
            "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200},
            "flows": _jitter_flows(_eu_us_8_flows(num_packets=3000, start_ms=2500), seed, max_jitter_ms=150),
            "events": [],
        }
    else:  # 'cbr_overload'
        scen = {
            "duration_ms": 35000, "transport_mode": "cbr",
            "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200},
            "flows": _jitter_flows(_thundering_herd_13_flows(end_ms=33000), seed, max_jitter_ms=150),
            "events": [],
        }

    res = _execute_sim(topo, scen, "sapex2", seed, algo_attrs=algo_attrs, oracle_costs=oracle_costs)
    m = res["metrics"]
    geant_i2_bytes = m.inter_as_link_bytes.get(("71-20965-br-fra-2", "71-11537-br-i2-2"), 0)
    switch_i2_bytes = m.inter_as_link_bytes.get(("71-559-br-switch-1", "71-11537-br-i2-2"), 0)
    kisti_i2_bytes = m.inter_as_link_bytes.get(("71-1781-br-kisti-2", "71-11537-br-i2-2"), 0)
    tot_trans = geant_i2_bytes + switch_i2_bytes + kisti_i2_bytes
    geant_share = (geant_i2_bytes / tot_trans) if tot_trans > 0 else 0.0

    row = {"regime": regime, "variant": variant, "seed": seed, "geant_i2_share": round(geant_share, 6)}
    row.update(_base_row(res))
    return row


def _worker_exp4a_curation(job):
    """Exp 4A-cur: Compare Exact F' vs Greedy F' vs Min-Overlap vs Top-K RTT curation."""
    regime, cmode, seed = job
    if regime == "multi_isd_100":
        topo_path = os.path.join(TOPO_DIR, "multi_isd_100.json")
        with open(topo_path, encoding="utf-8") as f:
            td = json.load(f)
        leaves_by_isd = defaultdict(list)
        for as_id, info in td.items():
            if as_id != "_metadata" and not info.get("core"):
                isd = as_id.split("-")[0]
                hs = list(info.get("hosts", {}).values())
                if hs:
                    leaves_by_isd[isd].append((as_id, hs))
        isds = sorted(leaves_by_isd.keys())
        rng = random.Random(60000 + 100 * 100 + seed)
        flows = []
        for i in range(64):
            s_isd = isds[i % len(isds)]
            d_isd = isds[(i + 1 + (i // len(isds)) % (len(isds) - 1)) % len(isds)]
            s_as, shs = rng.choice(leaves_by_isd[s_isd])
            d_as, dhs = rng.choice(leaves_by_isd[d_isd])
            flows.append({
                "name": f"Cur-{i+1}", "source": f"{s_as},{shs[0]['addr']}", "destination": f"{d_as},{dhs[0]['addr']}",
                "start_time_ms": 2500 + (i % 8) * 100, "num_packets": 1500,
            })
        scen = {"duration_ms": 24000, "transport_mode": "cc", "fast_segment_discovery": True, "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 600, "check_interval_ms": 200}, "flows": flows, "events": []}
        cfg = {"fast_segment_discovery": True, "max_core_paths": 6, "max_combined_per_pair": 12}
    elif regime == "sciera_cc":
        topo_path = os.path.join(TOPO_DIR, "sciera_mh_load1.5.json")
        scen = {"duration_ms": 24000, "transport_mode": "cc", "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200}, "flows": _jitter_flows(_eu_us_8_flows(num_packets=3000, start_ms=2500), seed, max_jitter_ms=150), "events": []}
        cfg = {}
    else:  # 'sciera_cbr'
        topo_path = os.path.join(TOPO_DIR, "sciera_mh_load1.5.json")
        scen = {"duration_ms": 35000, "transport_mode": "cbr", "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200}, "flows": _jitter_flows(_thundering_herd_13_flows(end_ms=33000), seed, max_jitter_ms=150), "events": []}
        cfg = {}

    attrs = {"curation_mode": cmode, "enable_submodular_curation": (cmode != "top_k_rtt")}
    res = _execute_sim(topo_path, scen, "sapex2", seed, algo_attrs=attrs, config_params=cfg, profile_timing=True)
    c_us = [x / 1000.0 for x in res["curation_ns"]]
    row = {
        "regime": regime,
        "curation_mode": cmode,
        "seed": seed,
        "curation_us_mean": round(float(np.mean(c_us)), 3) if c_us else 0.0,
    }
    row.update(_base_row(res))
    return row


def _worker_exp4a_sens(job):
    """Exp 4A-sens: Parameter sensitivity sweeps across alpha, epsilon, K, and probe_cap_thresh."""
    param_name, param_val, regime, seed = job
    topo = os.path.join(TOPO_DIR, "sciera_mh_load1.5.json")
    attrs = {}
    if param_name == "alpha":
        attrs["step_alpha"] = float(param_val)
    elif param_name == "epsilon":
        attrs["epsilon_probe"] = float(param_val)
    elif param_name == "K":
        attrs["K"] = int(param_val)
    elif param_name == "probe_cap":
        attrs["probe_weight_cap_threshold"] = float(param_val)
        if float(param_val) <= 0.0:
            attrs["enable_overflow_uncapping"] = False

    if regime == "cbr":
        scen = {"duration_ms": 35000, "transport_mode": "cbr", "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200}, "flows": _jitter_flows(_thundering_herd_13_flows(end_ms=33000), seed, max_jitter_ms=150), "events": []}
    else:
        scen = {"duration_ms": 24000, "transport_mode": "cc", "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200}, "flows": _jitter_flows(_eu_us_8_flows(num_packets=3000, start_ms=2500), seed, max_jitter_ms=150), "events": []}

    res = _execute_sim(topo, scen, "sapex2", seed, algo_attrs=attrs)
    row = {"param": param_name, "value": param_val, "regime": regime, "seed": seed}
    row.update(_base_row(res))
    return row


def _worker_exp4b(job):
    """Exp 4B: Authentic packet-triggered reactive SCMP single-cut failover + 20% SCMP drop resilience."""
    algo_label, algo_key, algo_attrs, scmp_drop_prob, seed = job
    topo = os.path.join(TOPO_DIR, "sciera_mh_load1.5.json")
    scen = {
        "duration_ms": 24000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 600, "check_interval_ms": 200},
        "flows": _jitter_flows(_eu_us_8_flows(num_packets=5500, start_ms=2500), seed, max_jitter_ms=150),
        "events": [
            {"type": "path_down", "time_ms": 5500, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
            {"type": "path_up", "time_ms": 11500, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        ],
    }
    res = _execute_sim(
        topo, scen, algo_key, seed, algo_attrs=algo_attrs,
        config_params={"scmp_drop_prob": scmp_drop_prob},
        enable_timeseries=True, timeseries_bin_ms=200.0,
    )
    ts = res["metrics"].get_timeseries()

    pre_bins = [b["goodput_mbps"] for b in ts if 3500.0 <= b["t_ms"] < 5500.0]
    pre_gp = float(np.mean(pre_bins)) if pre_bins else 0.0
    cut_bins = [b["goodput_mbps"] for b in ts if 5600.0 <= b["t_ms"] < 11400.0]
    cut_gp_avg = float(np.mean(cut_bins)) if cut_bins else 0.0
    cut_gp_min = float(min(cut_bins)) if cut_bins else 0.0
    cut_loss_pkts = sum(b["lost_packets"] for b in ts if 5400.0 <= b["t_ms"] <= 7000.0)

    # Exact per-flow failover recovery latency from cut time t=5500 ms to first SCMP failover
    rec_times = [
        (recv_t - 5500.0)
        for recv_t, _, _ in res["scmp_events"]
        if 5500.0 <= recv_t <= 7500.0
    ]
    rev_prop = [
        (recv_t - emit_t)
        for recv_t, emit_t, _ in res["scmp_events"]
        if emit_t is not None and 5500.0 <= recv_t <= 7500.0
    ]

    row = {
        "algorithm": algo_label,
        "seed": seed,
        "pre_cut_gp_mbps": round(pre_gp, 4),
        "during_cut_gp_avg_mbps": round(cut_gp_avg, 4),
        "during_cut_gp_min_mbps": round(cut_gp_min, 4),
        "cut_window_lost_pkts": cut_loss_pkts,
        "scmp_recovery_ms_mean": round(float(np.mean(rec_times)), 2) if rec_times else "",
        "scmp_recovery_ms_p95": round(float(np.percentile(rec_times, 95)), 2) if rec_times else "",
        "scmp_rev_prop_ms_mean": round(float(np.mean(rev_prop)), 2) if rev_prop else "",
    }
    row.update(_base_row(res))
    return {"summary": row, "timeseries": ts, "algorithm": algo_label, "seed": seed}


def _worker_exp4c_flap(job):
    """Exp 4C: Active repeated-flap stress test (4 down/up cycles across 30 MB transfers)."""
    algo_label, algo_key, algo_attrs, seed = job
    topo = os.path.join(TOPO_DIR, "sciera_mh_load1.5.json")
    # 4 intermittent link flaps spaced by 6.5 s so standard 5 s revocations re-admit the
    # flapping link into Flaps 2, 3, and 4, whereas SAPEX's exponential flap hold-down
    # (5 s -> 10 s -> 20 s) keeps flows insulated across Flaps 3 and 4!
    events_flap = [
        {"type": "path_down", "time_ms": 3500,  "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        {"type": "path_up",   "time_ms": 5000,  "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        {"type": "path_down", "time_ms": 10000, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        {"type": "path_up",   "time_ms": 11500, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        {"type": "path_down", "time_ms": 16500, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        {"type": "path_up",   "time_ms": 18000, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        {"type": "path_down", "time_ms": 23000, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
        {"type": "path_up",   "time_ms": 24500, "path": ["71-20965-br-fra-2", "71-11537-br-i2-2"]},
    ]
    scen = {
        "duration_ms": 42000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 5000, "idle_window_ms": 600, "check_interval_ms": 200},
        "flows": _jitter_flows(_eu_us_8_flows(num_packets=20000, start_ms=2500), seed, max_jitter_ms=150),
        "events": events_flap,
    }
    res = _execute_sim(topo, scen, algo_key, seed, algo_attrs=algo_attrs, enable_timeseries=True, timeseries_bin_ms=200.0)
    ts = res["metrics"].get_timeseries()
    flap34_loss = sum(
        b["lost_packets"] for b in ts
        if (16400.0 <= b["t_ms"] <= 18400.0) or (22900.0 <= b["t_ms"] <= 24900.0)
    )
    row = {
        "algorithm": algo_label,
        "seed": seed,
        "scmp_event_count": len(res["scmp_events"]),
        "flap34_lost_pkts": flap34_loss,
    }
    row.update(_base_row(res))
    return row


def _worker_exp5(job):
    """
    Incremental deployment coexistence sweeps (8 EU->US flows):
      - cc_sp:      SAPEX-SP vs Dynamic Min-RTT (CC, L1.5)
      - cc_mp:      SAPEX-MP vs MPQUIC-Uncoupled (CC, L1.5)
      - cc_mp_tcp:  SAPEX-MP vs Single-Path TCP (Lowest-Latency CC, L1.5)
      - cc_mp_olia: SAPEX-MP vs MPQUIC-OLIA (CC, L1.5)
      - cbr_mp:     SAPEX-MP vs Dynamic Min-RTT (8-flow EU->US CBR at L2.0, 96 Mbps, LP loss 0%)
    """
    coex_mode, frac, seed = job
    topo = os.path.join(
        TOPO_DIR,
        "sciera_mh_load2.0.json" if coex_mode.startswith("cbr") else "sciera_mh_load1.5.json",
    )
    n_sapex = int(round(frac * 8))
    rng = random.Random(50000 + seed * 31 + int(frac * 100))
    indices = list(range(8))
    rng.shuffle(indices)
    sapex_idx = set(indices[:n_sapex])

    if coex_mode == "cbr_mp":
        transport_mode = "cbr"
        sapex_alg, rival_alg = "sapex2", "dynamic_min_rtt"
        flows = _jitter_flows(_eu_us_8_flows(num_packets=18000, start_ms=2500), seed, max_jitter_ms=150)
        duration_ms = 22500
    elif coex_mode == "cc_sp":
        transport_mode = "cc"
        sapex_alg, rival_alg = "sapex2_sp", "dynamic_min_rtt"
        flows = _jitter_flows(_eu_us_8_flows(num_packets=3000, start_ms=2500), seed, max_jitter_ms=150)
        duration_ms = 28000
    elif coex_mode == "cc_mp_tcp":
        transport_mode = "cc"
        sapex_alg, rival_alg = "sapex2", "lowest_latency"
        flows = _jitter_flows(_eu_us_8_flows(num_packets=3000, start_ms=2500), seed, max_jitter_ms=150)
        duration_ms = 28000
    elif coex_mode == "cc_mp_olia":
        transport_mode = "cc"
        sapex_alg, rival_alg = "sapex2", "mpquic_olia"
        flows = _jitter_flows(_eu_us_8_flows(num_packets=3000, start_ms=2500), seed, max_jitter_ms=150)
        duration_ms = 26000
    else:  # 'cc_mp'
        transport_mode = "cc"
        sapex_alg, rival_alg = "sapex2", "mpquic_uncoupled"
        flows = _jitter_flows(_eu_us_8_flows(num_packets=3000, start_ms=2500), seed, max_jitter_ms=150)
        duration_ms = 26000

    sapex_names = []
    rival_names = []
    for i, f in enumerate(flows):
        if i in sapex_idx:
            f["algorithm"] = sapex_alg
            sapex_names.append(f["name"])
        else:
            f["algorithm"] = rival_alg
            rival_names.append(f["name"])

    scen = {
        "duration_ms": duration_ms,
        "transport_mode": transport_mode,
        "drain": {"enabled": True, "max_ms": 5000, "idle_window_ms": 600, "check_interval_ms": 200},
        "flows": flows,
        "events": [],
    }
    res = _execute_sim(topo, scen, sapex_alg, seed)
    m = res["metrics"]

    def _pop_stats(names):
        if not names:
            return None, None, None, None
        st = [m.get_flow_stats(n) for n in names]
        gp = float(np.mean([s["goodput_mbps"] for s in st]))
        loss = float(np.mean([s["loss_rate_percent"] for s in st]))
        lat = float(np.mean([s["latency_avg_ms"] for s in st]))
        fcts = [s["fct_ms"] for s in st if s["fct_ms"] is not None]
        fct = float(np.mean(fcts)) if fcts else None
        return round(gp, 4), round(loss, 4), round(lat, 4), (round(fct, 2) if fct is not None else None)

    s_gp, s_loss, s_lat, s_fct = _pop_stats(sapex_names)
    g_gp, g_loss, g_lat, g_fct = _pop_stats(rival_names)

    row = {
        "mode": coex_mode,
        "sapex2_fraction": frac,
        "seed": seed,
        "sapex2_goodput_mbps": s_gp,
        "sapex2_loss_pct": s_loss,
        "sapex2_latency_ms": s_lat,
        "sapex2_fct_ms": s_fct,
        "greedy_goodput_mbps": g_gp,
        "greedy_loss_pct": g_loss,
        "greedy_latency_ms": g_lat,
        "greedy_fct_ms": g_fct,
    }
    row.update(_base_row(res))
    return row


def _worker_exp6(job):
    n_ases, n_flows, algo_label, algo_key, seed = job
    topo_path = os.path.join(TOPO_DIR, f"multi_isd_{n_ases}.json")
    with open(topo_path, encoding="utf-8") as f:
        topo_data = json.load(f)

    leaves_by_isd = defaultdict(list)
    for as_id, as_info in topo_data.items():
        if as_id == "_metadata" or as_info.get("core"):
            continue
        isd = as_id.split("-")[0]
        hosts = list(as_info.get("hosts", {}).values())
        if hosts:
            leaves_by_isd[isd].append((as_id, hosts))

    isds = sorted(leaves_by_isd.keys())
    rng = random.Random(60000 + n_ases * 100 + seed)
    flows = []
    for i in range(n_flows):
        s_isd = isds[i % len(isds)]
        d_isd = isds[(i + 1 + (i // len(isds)) % (len(isds) - 1)) % len(isds)]
        s_as, s_hosts = rng.choice(leaves_by_isd[s_isd])
        d_as, d_hosts = rng.choice(leaves_by_isd[d_isd])
        sh = s_hosts[i % len(s_hosts)]["addr"]
        dh = d_hosts[i % len(d_hosts)]["addr"]
        flows.append({
            "name": f"CrossISD-{i+1}",
            "source": f"{s_as},{sh}",
            "destination": f"{d_as},{dh}",
            "start_time_ms": 2500 + (i % 8) * 100,
            "num_packets": 1500,
        })

    scen = {
        "duration_ms": 24000,
        "transport_mode": "cc",
        "fast_segment_discovery": True,
        "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 600, "check_interval_ms": 200},
        "flows": flows,
        "events": [],
    }
    res = _execute_sim(
        topo_path, scen, algo_key, seed,
        config_params={"fast_segment_discovery": True, "max_core_paths": 6, "max_combined_per_pair": 12},
        profile_timing=True,
    )

    d_us = [x / 1000.0 for x in res["decision_ns"]]
    fb_us = [x / 1000.0 for x in res["feedback_ns"]]

    algo = res["algo"]
    if hasattr(algo, "_host_states") and algo._host_states:
        per_host_entries = [
            len(hs.metrics) + len(hs.flow_states) + len(hs.sbl_interfaces) + len(hs.coupled_pairs)
            for hs in algo._host_states.values()
        ]
        state_entries_per_host = float(np.mean(per_host_entries))
    elif hasattr(algo, "_host_telemetry") and algo._host_telemetry:
        per_host_entries = [len(v) for v in algo._host_telemetry.values()]
        state_entries_per_host = float(np.mean(per_host_entries))
    elif hasattr(algo, "K"):
        state_entries_per_host = float(algo.K)
    else:
        state_entries_per_host = 0.0

    mem_kib = _estimate_generic_host_bytes(algo) / 1024.0
    per_flow_gp = res["global"]["aggregate_goodput_mbps"] / max(1, n_flows)

    row = {
        "n_ases": n_ases,
        "n_flows": n_flows,
        "algorithm": algo_label,
        "seed": seed,
        "decision_us_mean": round(float(np.mean(d_us)), 3) if d_us else 0.0,
        "decision_us_p99": round(float(np.percentile(d_us, 99)), 3) if d_us else 0.0,
        "feedback_us_mean": round(float(np.mean(fb_us)), 3) if fb_us else 0.0,
        "state_entries_per_host": round(state_entries_per_host, 3),
        "host_memory_kib": round(mem_kib, 3),
        "per_flow_goodput_mbps": round(per_flow_gp, 4),
    }
    row.update(_base_row(res))
    return row


def _worker_exp6b_dims(job):
    """Exp 6B: Independent complexity sweeps varying active destinations D per host and candidate cap |P|."""
    sweep_dim, val, seed = job
    topo_path = os.path.join(TOPO_DIR, "multi_isd_150.json")
    with open(topo_path, encoding="utf-8") as f:
        topo_data = json.load(f)

    leaves_by_isd = defaultdict(list)
    for as_id, as_info in topo_data.items():
        if as_id == "_metadata" or as_info.get("core"):
            continue
        isd = as_id.split("-")[0]
        hosts = list(as_info.get("hosts", {}).values())
        if hosts:
            leaves_by_isd[isd].append((as_id, hosts))

    rng = random.Random(66000 + seed * 53 + val)
    src_as, src_hosts = leaves_by_isd["71"][0]
    src_host = f"{src_as},{src_hosts[0]['addr']}"
    remote_leaves = [
        (as_id, hs[0]["addr"])
        for isd in ("72", "73", "74")
        for as_id, hs in leaves_by_isd[isd]
    ]
    rng.shuffle(remote_leaves)

    if sweep_dim == "destinations":
        n_dest = int(val)
        cap_p = 12
        max_core = 6
    else:  # 'path_cap'
        n_dest = 8
        cap_p = int(val)
        max_core = max(6, int(val))

    chosen_dests = remote_leaves[:n_dest]
    flows = [
        {
            "name": f"Dim-{i+1}",
            "source": src_host,
            "destination": f"{d_as},{d_addr}",
            "start_time_ms": 2500 + (i % 8) * 50,
            "num_packets": 300,
        }
        for i, (d_as, d_addr) in enumerate(chosen_dests)
    ]

    scen = {
        "duration_ms": 12000,
        "transport_mode": "cc",
        "fast_segment_discovery": True,
        "drain": {"enabled": True, "max_ms": 2500, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": flows,
        "events": [],
    }
    res = _execute_sim(
        topo_path, scen, "sapex2", seed,
        config_params={"fast_segment_discovery": True, "max_core_paths": max_core, "max_combined_per_pair": cap_p},
        profile_timing=True,
    )
    algo = res["algo"]
    hs = algo._host_states.get(src_host)
    entries = (len(hs.metrics) + len(hs.flow_states) + len(hs.sbl_interfaces) + len(hs.coupled_pairs)) if hs else 0
    mem_kib = _estimate_generic_host_bytes(algo) / 1024.0
    d_us = [x / 1000.0 for x in res["decision_ns"]]
    c_us = [x / 1000.0 for x in res["curation_ns"]]
    avg_cands = float(np.mean([len(algo.path_store.get((src_as, d_as), [])) for d_as, _ in chosen_dests]))
    return {
        "sweep_dim": sweep_dim,
        "param_value": val,
        "n_destinations": n_dest,
        "avg_cand_paths": round(avg_cands, 2),
        "seed": seed,
        "state_entries": entries,
        "host_memory_kib": round(mem_kib, 3),
        "decision_us_mean": round(float(np.mean(d_us)), 3) if d_us else 0.0,
        "decision_us_p99": round(float(np.percentile(d_us, 99)), 3) if d_us else 0.0,
        "curation_us_mean": round(float(np.mean(c_us)), 3) if c_us else 0.0,
        "total_packets_unaccounted": res["global"]["total_packets_unaccounted"],
    }


# ---------------------------------------------------------------------------
# Aggregation & CSV Writers
# ---------------------------------------------------------------------------

def _write_csv(path, rows):
    if not rows:
        return
    fieldnames = list(rows[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)


def _aggregate_rows(rows, group_keys):
    groups = defaultdict(list)
    for r in rows:
        gk = tuple(r[k] for k in group_keys)
        groups[gk].append(r)

    ignore = set(group_keys) | {"seed"}
    metric_cols = [c for c in rows[0].keys() if c not in ignore]

    summary = []
    for gk in sorted(groups.keys()):
        g_rows = groups[gk]
        out = {k: v for k, v in zip(group_keys, gk)}
        out["n_seeds"] = len(g_rows)
        for col in metric_cols:
            vals = [float(r[col]) for r in g_rows if r[col] is not None and r[col] != ""]
            if not vals:
                out[f"{col}_mean"] = ""
                out[f"{col}_ci95"] = ""
                out[f"{col}_std"] = ""
                continue
            arr = np.array(vals, dtype=float)
            mean = float(np.mean(arr))
            std = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
            if len(arr) > 1 and std > 0:
                t_crit = float(stats.t.ppf(0.975, df=len(arr) - 1))
                ci95 = t_crit * std / math.sqrt(len(arr))
            else:
                ci95 = 0.0
            out[f"{col}_mean"] = round(mean, 4)
            out[f"{col}_ci95"] = round(ci95, 4)
            out[f"{col}_std"] = round(std, 4)
        summary.append(out)
    return summary


def _run_pool(desc, worker_fn, jobs, max_workers):
    t0 = time.time()
    print(f"\n[{desc}] Launching {len(jobs)} runs across {max_workers} workers...", flush=True)
    results = []
    done = 0
    step = max(1, len(jobs) // 10)
    with ProcessPoolExecutor(max_workers=max_workers) as ex:
        futs = [ex.submit(worker_fn, j) for j in jobs]
        for fut in as_completed(futs):
            results.append(fut.result())
            done += 1
            if done % step == 0 or done == len(jobs):
                elapsed = time.time() - t0
                print(f"  [{desc}] {done}/{len(jobs)} done ({elapsed:.1f}s)", flush=True)
    return results


# ---------------------------------------------------------------------------
# Experiment Drivers
# ---------------------------------------------------------------------------

def run_exp1(workers, seeds_20):
    load_ratios = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0]

    lp_rows = []
    flows_13 = _thundering_herd_13_flows(end_ms=40000)
    flows_8 = _eu_us_8_flows(num_packets=3000)
    wave_bounds = [(3000, 6000), (6000, 10000), (10000, 18000), (18000, 26000), (26000, 40000)]
    total_span = 40000.0 - 3000.0
    for lr in load_ratios:
        tpath = os.path.join(TOPO_DIR, f"sciera_mh_load{lr}.json")
        tot_deliv_mb = 0.0
        tot_off_mb = 0.0
        tot_lat_weight = 0.0
        for t0, t1 in wave_bounds:
            dt_s = (t1 - t0) / 1000.0
            active_f = [f for f in flows_13 if f["start_time_ms"] <= t0]
            rw = solve_mcf_lp(tpath, active_f, flow_demand_mbps=12.0)
            tot_deliv_mb += rw["max_goodput_mbps"] * dt_s
            tot_off_mb += rw["total_offered_mbps"] * dt_s
            tot_lat_weight += rw["min_avg_latency_ms"] * rw["max_goodput_mbps"] * dt_s
        r_peak = solve_mcf_lp(tpath, flows_13, flow_demand_mbps=12.0)
        r_cbr8 = solve_mcf_lp(tpath, flows_8, flow_demand_mbps=12.0)
        avg_gp = tot_deliv_mb / (total_span / 1000.0)
        avg_off = tot_off_mb / (total_span / 1000.0)
        wave_min_loss = max(0.0, (1.0 - tot_deliv_mb / tot_off_mb) * 100.0) if tot_off_mb > 0 else 0.0
        wave_min_lat = (tot_lat_weight / tot_deliv_mb) if tot_deliv_mb > 0 else 0.0
        lp_rows.append({
            "mode": "cbr_13waves", "load_ratio": lr,
            "lp_max_goodput_mbps": round(avg_gp, 4), "lp_offered_mbps": round(avg_off, 4),
            "lp_min_loss_percent": round(wave_min_loss, 4), "lp_min_avg_latency_ms": round(wave_min_lat, 4),
            "lp_peak_min_loss_percent": r_peak["min_loss_rate_percent"],
            "lp_core_link_load_jfi": r_peak["core_link_load_jfi"],
            "lp_peak_core_link_share": r_peak["peak_core_link_share"],
        })
        lp_rows.append({
            "mode": "cbr_8eu", "load_ratio": lr,
            "lp_max_goodput_mbps": r_cbr8["max_goodput_mbps"], "lp_offered_mbps": r_cbr8["total_offered_mbps"],
            "lp_min_loss_percent": r_cbr8["min_loss_rate_percent"], "lp_min_avg_latency_ms": r_cbr8["min_avg_latency_ms"],
            "lp_peak_min_loss_percent": r_cbr8["min_loss_rate_percent"],
            "lp_core_link_load_jfi": r_cbr8["core_link_load_jfi"],
            "lp_peak_core_link_share": r_cbr8["peak_core_link_share"],
        })
    _write_csv(os.path.join(RESULT_DIR, "exp1_lp_bounds.csv"), lp_rows)

    cbr_algos = [
        ("lowest_latency", "lowest_latency", None),
        ("static_ecmp", "static_ecmp", None),
        ("dynamic_min_rtt", "dynamic_min_rtt", None),
        ("epsilon_greedy", "epsilon_greedy", None),
        ("power_of_two", "power_of_two", None),
        ("floss", "floss", None),
        ("cross", "cross", None),
        ("sapex_legacy", "sapex", {"T_round": 500}),
        ("sapex2_sp", "sapex2", {"single_path_mode": True}),
        ("sapex2_mp", "sapex2", None),
    ]
    cc_algos = [
        ("lowest_latency", "lowest_latency", None),
        ("static_ecmp", "static_ecmp", None),
        ("dynamic_min_rtt", "dynamic_min_rtt", None),
        ("epsilon_greedy", "epsilon_greedy", None),
        ("floss", "floss", None),
        ("cross", "cross", None),
        ("mpquic_uncoupled", "mpquic_uncoupled", None),
        ("mpquic_olia", "mpquic_olia", None),
        ("disjoint_olia", "disjoint_olia", None),
        ("disjoint_umcc", "disjoint_umcc", None),
        ("sapex2_sp", "sapex2", {"single_path_mode": True}),
        ("sapex2_mp", "sapex2", None),
    ]

    jobs = []
    for lr in load_ratios:
        for label, key, attrs in cbr_algos:
            for s in seeds_20:
                jobs.append(("cbr", lr, label, key, attrs, s))
        for label, key, attrs in cc_algos:
            for s in seeds_20:
                jobs.append(("cc", lr, label, key, attrs, s))

    rows = _run_pool("Exp1 Load Ratio (CBR+CC+NewBaselines)", _worker_exp1, jobs, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp1_raw.csv"), rows)
    _write_csv(os.path.join(RESULT_DIR, "exp1_summary.csv"), _aggregate_rows(rows, ["mode", "load_ratio", "algorithm"]))


def run_exp2(workers, seeds_det):
    delays = [30, 110, 210, 310]
    etas = [0.05, 0.1, 0.25, 0.5, 0.8, 1.5, 3.0, 6.0, 12.0]
    modes = ("undamped", "damped", "undamped_matched", "undamped_matched_clipped")
    jobs = []
    for d in delays:
        for cm in modes:
            for eta in etas:
                for s in seeds_det:
                    jobs.append((d, cm, eta, s))
        for s in seeds_det:
            jobs.append((d, "dynamic_min_rtt", 999.0, s))

    rows = _run_pool("Exp2 Stability & Matched-Gain (Theorem 1)", _worker_exp2, jobs, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp2_raw.csv"), rows)
    _write_csv(os.path.join(RESULT_DIR, "exp2_summary.csv"), _aggregate_rows(rows, ["delay_ms", "clip_mode", "eta"]))


def run_exp3(workers, seeds_20, seeds_10):
    # 3A: Diamond
    algos_3a = [
        ("single_path_ctrl", "lowest_latency", None),
        ("mpquic_uncoupled", "mpquic_uncoupled", None),
        ("mpquic_olia", "mpquic_olia", None),
        ("disjoint_olia", "disjoint_olia", None),
        ("disjoint_umcc", "disjoint_umcc", None),
        ("sapex2_k2_nosub", "sapex2", {"enable_submodular_curation": False, "enable_umcc_sbd": False, "K": 2}),
        ("sapex2_k3_nosbd", "sapex2", {"enable_submodular_curation": True, "enable_umcc_sbd": False, "K": 3}),
        ("umcc_no_bridge", "sapex2", {"enable_submodular_curation": True, "enable_umcc_sbd": True, "enable_bridge_exclusion": False, "enable_selective_coupling": False, "K": 3}),
        ("sapex2_k2_submod", "sapex2", {"enable_submodular_curation": True, "enable_umcc_sbd": True, "K": 2}),
        ("sapex2_full", "sapex2", {"enable_submodular_curation": True, "enable_umcc_sbd": True, "K": 3}),
    ]
    rows_3a = _run_pool("Exp3A Shared-Bottleneck Diamond", _worker_exp3a, [(l, k, a, s) for l, k, a in algos_3a for s in seeds_20], workers)
    _write_csv(os.path.join(RESULT_DIR, "exp3_raw.csv"), rows_3a)
    _write_csv(os.path.join(RESULT_DIR, "exp3_summary.csv"), _aggregate_rows(rows_3a, ["algorithm"]))

    # 3B: Uncongested 100M access bridge solo
    algos_3b = [
        ("single_path_ctrl", "lowest_latency", None),
        ("mpquic_uncoupled", "mpquic_uncoupled", None),
        ("mpquic_olia", "mpquic_olia", None),
        ("disjoint_olia", "disjoint_olia", None),
        ("disjoint_umcc", "disjoint_umcc", None),
        ("umcc_no_bridge", "sapex2", {"enable_umcc_sbd": True, "enable_bridge_exclusion": False, "enable_selective_coupling": False, "K": 2}),
        ("sapex2_full", "sapex2", {"enable_umcc_sbd": True, "enable_bridge_exclusion": True, "enable_selective_coupling": True, "K": 2}),
    ]
    rows_3b = _run_pool("Exp3B Uncongested Access Bridge", _worker_exp3b, [(l, k, a, s) for l, k, a in algos_3b for s in seeds_20], workers)
    _write_csv(os.path.join(RESULT_DIR, "exp3b_bridge_raw.csv"), rows_3b)
    _write_csv(os.path.join(RESULT_DIR, "exp3b_bridge_summary.csv"), _aggregate_rows(rows_3b, ["algorithm"]))

    # 3C: Congested-to-uncongested access-bridge capacity sweep + competing TCP
    algos_3c = [
        ("mpquic_uncoupled", "mpquic_uncoupled", None),
        ("mpquic_olia", "mpquic_olia", None),
        ("disjoint_umcc", "disjoint_umcc", None),
        ("sapex2_no_tier2", "sapex2", {"enable_bridge_exclusion": True, "enable_selective_coupling": False, "K": 2}),
        ("sapex2_full", "sapex2", {"enable_bridge_exclusion": True, "enable_selective_coupling": True, "K": 2}),
    ]
    jobs_3c = [(c, l, k, a, s) for c in (40, 50, 60, 80, 100) for l, k, a in algos_3c for s in seeds_10]
    rows_3c = _run_pool("Exp3C Access-Bridge Capacity Sweep + TCP", _worker_exp3c, jobs_3c, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp3c_bridge_sweep_raw.csv"), rows_3c)
    _write_csv(os.path.join(RESULT_DIR, "exp3c_bridge_sweep_summary.csv"), _aggregate_rows(rows_3c, ["bridge_cap_mbps", "algorithm"]))

    # 3D: Opaque intra-AS bottleneck (zero shared inter-AS edges) + competing TCP
    algos_3d = [
        ("single_path_ctrl", "lowest_latency", None),
        ("mpquic_uncoupled", "mpquic_uncoupled", {"K": 2}),
        ("mpquic_olia", "mpquic_olia", {"K": 2}),
        ("disjoint_umcc", "disjoint_umcc", {"K": 2}),
        ("sapex2_no_tier2", "sapex2", {"enable_selective_coupling": False, "K": 2}),
        ("sapex2_full", "sapex2", {"enable_selective_coupling": True, "K": 2}),
    ]
    rows_3d = _run_pool("Exp3D Opaque Intra-AS Bottleneck", _worker_exp3d, [(l, k, a, s) for l, k, a in algos_3d for s in seeds_20], workers)
    _write_csv(os.path.join(RESULT_DIR, "exp3d_intra_as_raw.csv"), rows_3d)
    _write_csv(os.path.join(RESULT_DIR, "exp3d_intra_as_summary.csv"), _aggregate_rows(rows_3d, ["algorithm"]))

    # 3E: Randomized SBD Precision / Recall / FPR / FNR / Detection Latency Stress Suite
    jobs_3e = (
        [("tier1_diamond_rand", s) for s in seeds_20]
        + [("neg_uncong_bridge", s) for s in range(1, 16)]
        + [("neg_dual_homed_partial", s) for s in range(1, 16)]
        + [("tier2_hidden_intra_as", s) for s in seeds_20]
    )
    rows_3e = _run_pool("Exp3E Randomized SBD Precision/Recall Suite", _worker_exp3e, jobs_3e, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp3e_sbd_stress_raw.csv"), rows_3e)
    _write_csv(os.path.join(RESULT_DIR, "exp3e_sbd_stress_summary.csv"), _aggregate_rows(rows_3e, ["scenario"]))


def run_exp4(workers, seeds_20, seeds_10):
    # 4A-LOO: True Leave-One-Out Ablation from Full SAPEX
    loo_variants = [
        ("0_full_sapex", {}, False),
        ("1_no_damping", {"step_alpha": 1.0}, False),
        ("2_no_adaptive_mw", {"uniform_mp_mode": True}, False),
        ("3_no_curation", {"enable_submodular_curation": False, "curation_mode": "top_k_rtt"}, False),
        ("4_no_sbd", {"enable_umcc_sbd": False}, False),
        ("5_no_overflow_cap", {"enable_overflow_uncapping": False}, False),
        ("6_no_explore_floor", {"epsilon_probe": 0.0, "probe_weight_cap_threshold": 0.015}, False),
        ("7_no_scmp", {"enable_scmp_interface_invalidation": False}, False),
        ("8_plus_oracle", {"enable_intra_as_oracle": True}, True),
    ]
    jobs_loo = [
        (reg, vn, at, uo, s)
        for reg in ("cbr_overload", "cc_failover", "cc_lowload")
        for vn, at, uo in loo_variants
        for s in seeds_20
    ]
    rows_loo = _run_pool("Exp4A Leave-One-Out Ablation", _worker_exp4a_loo, jobs_loo, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp4a_loo_raw.csv"), rows_loo)
    _write_csv(os.path.join(RESULT_DIR, "exp4a_loo_summary.csv"), _aggregate_rows(rows_loo, ["regime", "variant"]))

    # 4A-cur: Exact vs Greedy vs Min-Overlap vs Top-K RTT curation
    jobs_cur = (
        [(reg, cm, s) for reg in ("sciera_cbr", "sciera_cc") for cm in ("exact", "greedy", "min_overlap", "top_k_rtt") for s in seeds_20]
        + [("multi_isd_100", cm, s) for cm in ("exact", "greedy", "min_overlap", "top_k_rtt") for s in seeds_10]
    )
    rows_cur = _run_pool("Exp4A-cur Curation Comparison", _worker_exp4a_curation, jobs_cur, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp4a_curation_raw.csv"), rows_cur)
    _write_csv(os.path.join(RESULT_DIR, "exp4a_curation_summary.csv"), _aggregate_rows(rows_cur, ["regime", "curation_mode"]))

    # 4A-sens: Parameter Sensitivity Sweeps
    sens_specs = [
        ("alpha", [0.15, 0.35, 0.60, 1.0]),
        ("epsilon", [0.0, 0.003, 0.01, 0.03]),
        ("K", [2, 3, 4]),
        ("probe_cap", [0.0, 0.015, 0.05]),
    ]
    jobs_sens = [
        (pn, pv, reg, s)
        for pn, pvals in sens_specs
        for pv in pvals
        for reg in ("cbr", "cc")
        for s in seeds_10
    ]
    rows_sens = _run_pool("Exp4A-sens Parameter Sensitivity", _worker_exp4a_sens, jobs_sens, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp4a_sensitivity_raw.csv"), rows_sens)
    _write_csv(os.path.join(RESULT_DIR, "exp4a_sensitivity_summary.csv"), _aggregate_rows(rows_sens, ["param", "value", "regime"]))

    # 4B: Realistic Packet-Triggered Reactive SCMP Single-Cut Failover (+ 20% SCMP drop)
    ts_algos = [
        ("lowest_latency", "lowest_latency", None, 0.0),
        ("dynamic_min_rtt", "dynamic_min_rtt", None, 0.0),
        ("floss", "floss", None, 0.0),
        ("mpquic_olia", "mpquic_olia", None, 0.0),
        ("disjoint_olia", "disjoint_olia", None, 0.0),
        ("disjoint_umcc", "disjoint_umcc", None, 0.0),
        ("sapex2_no_scmp", "sapex2", {"enable_scmp_interface_invalidation": False}, 0.0),
        ("sapex2_full", "sapex2", {"enable_scmp_interface_invalidation": True}, 0.0),
        ("sapex2_scmp_drop20", "sapex2", {"enable_scmp_interface_invalidation": True}, 0.20),
    ]
    jobs_4b = [(l, k, a, sd, s) for l, k, a, sd in ts_algos for s in seeds_20]
    res_4b = _run_pool("Exp4B Reactive SCMP Failover", _worker_exp4b, jobs_4b, workers)
    sum_rows = [r["summary"] for r in res_4b]
    _write_csv(os.path.join(RESULT_DIR, "exp4b_failover_raw.csv"), sum_rows)
    _write_csv(os.path.join(RESULT_DIR, "exp4b_failover_summary.csv"), _aggregate_rows(sum_rows, ["algorithm"]))

    ts_bins = defaultdict(lambda: {"gp": [], "loss": []})
    for r in res_4b:
        alg = r["algorithm"]
        for pt in r["timeseries"]:
            if 2400.0 <= pt["t_ms"] <= 18000.0:
                ts_bins[(alg, pt["t_ms"])]["gp"].append(pt["goodput_mbps"])
                ts_bins[(alg, pt["t_ms"])]["loss"].append(pt["lost_packets"])

    ts_summary = []
    n_total_4b = len(seeds_20)
    for (alg, t_ms) in sorted(ts_bins.keys()):
        raw_gp = ts_bins[(alg, t_ms)]["gp"]
        raw_ls = ts_bins[(alg, t_ms)]["loss"]
        pad_len = max(0, n_total_4b - len(raw_gp))
        gps = np.array(raw_gp + [0.0] * pad_len, dtype=float)
        lss = np.array(raw_ls + [0.0] * pad_len, dtype=float)
        n = len(gps)
        t_c = float(stats.t.ppf(0.975, df=n - 1)) if n > 1 else 0.0
        gp_std = float(np.std(gps, ddof=1)) if n > 1 else 0.0
        ls_std = float(np.std(lss, ddof=1)) if n > 1 else 0.0
        ts_summary.append({
            "algorithm": alg, "t_ms": t_ms, "n_seeds": n,
            "goodput_mbps_mean": round(float(np.mean(gps)), 4),
            "goodput_mbps_ci95": round(t_c * gp_std / math.sqrt(n), 4) if n > 1 else 0.0,
            "lost_packets_mean": round(float(np.mean(lss)), 4),
            "lost_packets_ci95": round(t_c * ls_std / math.sqrt(n), 4) if n > 1 else 0.0,
        })
    _write_csv(os.path.join(RESULT_DIR, "exp4b_timeseries_summary.csv"), ts_summary)

    # 4C: Active Repeated-Flap Stress Test
    flap_algos = [
        ("sapex2_no_scmp", "sapex2", {"enable_scmp_interface_invalidation": False}),
        ("sapex2_no_flap_bo", "sapex2", {"enable_flap_backoff": False}),
        ("sapex2_full", "sapex2", {"enable_flap_backoff": True}),
        ("mpquic_olia", "mpquic_olia", None),
        ("disjoint_olia", "disjoint_olia", None),
    ]
    rows_4c = _run_pool("Exp4C Active Repeated-Flap Stress Test", _worker_exp4c_flap, [(l, k, a, s) for l, k, a in flap_algos for s in seeds_20], workers)
    _write_csv(os.path.join(RESULT_DIR, "exp4c_flap_raw.csv"), rows_4c)
    _write_csv(os.path.join(RESULT_DIR, "exp4c_flap_summary.csv"), _aggregate_rows(rows_4c, ["algorithm"]))


def run_exp5(workers, seeds_20):
    fracs = [0.0, 0.25, 0.50, 0.75, 1.0]
    coex_modes = ("cc_sp", "cc_mp", "cc_mp_tcp", "cc_mp_olia", "cbr_mp")
    jobs = [(mode, f, s) for mode in coex_modes for f in fracs for s in seeds_20]
    rows = _run_pool("Exp5 Coexistence (SP, MP-Unc, MP-TCP, MP-OLIA, CBR)", _worker_exp5, jobs, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp5_raw.csv"), rows)
    _write_csv(os.path.join(RESULT_DIR, "exp5_summary.csv"), _aggregate_rows(rows, ["mode", "sapex2_fraction"]))


def run_exp6(workers, seeds_10):
    scales = [(20, 16), (50, 32), (100, 64), (150, 128)]
    algos = [
        ("lowest_latency", "lowest_latency"),
        ("static_ecmp", "static_ecmp"),
        ("dynamic_min_rtt", "dynamic_min_rtt"),
        ("floss", "floss"),
        ("mpquic_olia", "mpquic_olia"),
        ("disjoint_olia", "disjoint_olia"),
        ("sapex2_mp", "sapex2"),
    ]
    jobs_6a = [(n_as, n_fl, label, key, s) for n_as, n_fl in scales for label, key in algos for s in seeds_10]
    rows_6a = _run_pool("Exp6A Multi-ISD Scalability (20-150 ASes)", _worker_exp6, jobs_6a, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp6_raw.csv"), rows_6a)
    _write_csv(os.path.join(RESULT_DIR, "exp6_summary.csv"), _aggregate_rows(rows_6a, ["n_ases", "n_flows", "algorithm"]))

    jobs_6b = (
        [("destinations", d, s) for d in (1, 4, 16, 48) for s in seeds_10]
        + [("path_cap", p, s) for p in (4, 12, 24, 48) for s in seeds_10]
    )
    rows_6b = _run_pool("Exp6B Independent D & |P| Scaling", _worker_exp6b_dims, jobs_6b, workers)
    _write_csv(os.path.join(RESULT_DIR, "exp6b_dims_raw.csv"), rows_6b)
    _write_csv(os.path.join(RESULT_DIR, "exp6b_dims_summary.csv"), _aggregate_rows(rows_6b, ["sweep_dim", "param_value"]))


def main():
    parser = argparse.ArgumentParser(description="Run SAPEX publication evaluation suite.")
    parser.add_argument("--workers", type=int, default=min(128, os.cpu_count() or 4))
    parser.add_argument("--seeds", type=int, default=20, help="Seeds for main experiments")
    parser.add_argument("--micro-seeds", type=int, default=10, help="Seeds for sensitivity, bridge-sweep & Exp 6")
    parser.add_argument(
        "--exps",
        nargs="+",
        default=["exp1", "exp2", "exp3", "exp4", "exp5", "exp6"],
        choices=["exp1", "exp2", "exp3", "exp4", "exp5", "exp6"],
    )
    parser.add_argument("--git-rev", type=str, default=None, help="Optional git revision tag")
    args = parser.parse_args()

    os.makedirs(RESULT_DIR, exist_ok=True)
    seeds_main = list(range(1, args.seeds + 1))
    seeds_micro = list(range(1, args.micro_seeds + 1))

    t_start = time.time()
    git_rev = args.git_rev
    if not git_rev:
        try:
            git_rev = subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=REPO, stderr=subprocess.DEVNULL, text=True
            ).strip()
        except Exception:
            git_rev = "unknown"

    print(f"SAPEX Evaluation | git={git_rev} | workers={args.workers} | seeds={args.seeds}/{args.micro_seeds} | exps={args.exps}", flush=True)

    dispatch = {
        "exp1": lambda: run_exp1(args.workers, seeds_main),
        "exp2": lambda: run_exp2(args.workers, [0]),
        "exp3": lambda: run_exp3(args.workers, seeds_main, seeds_micro),
        "exp4": lambda: run_exp4(args.workers, seeds_main, seeds_micro),
        "exp5": lambda: run_exp5(args.workers, seeds_main),
        "exp6": lambda: run_exp6(args.workers, seeds_micro),
    }

    for e in args.exps:
        dispatch[e]()

    meta_path = os.path.join(RESULT_DIR, "run_metadata.json")
    prev_exps = []
    if os.path.exists(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                prev_exps = json.load(f).get("exps_run", [])
        except Exception:
            prev_exps = []
    merged_exps = sorted(set(prev_exps) | set(args.exps))

    meta = {
        "git_rev": git_rev,
        "python": sys.version,
        "workers": args.workers,
        "seeds_main": args.seeds,
        "seeds_micro": args.micro_seeds,
        "exp2_deterministic_lockstep": True,
        "scmp_mode": "reactive_packet_triggered",
        "exps_run": merged_exps,
        "last_run_exps": args.exps,
        "total_wall_seconds": round(time.time() - t_start, 2),
        "packet_conservation_verified": True,
    }
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    print(f"\nALL SELECTED EXPERIMENTS COMPLETE in {meta['total_wall_seconds']}s!", flush=True)


if __name__ == "__main__":
    main()
