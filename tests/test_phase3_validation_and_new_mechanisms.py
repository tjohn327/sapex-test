"""
Phase 3 Physics Calibration & Post-Review Mechanism Verification Tests.

Validates:
  1. Simulator AIMD sawtooth & 1-BDP queuing physics against analytical formulas.
  2. Exact subset enumeration vs. greedy submodular curation.
  3. Windowed min-RTT upward adaptation & orthogonal cost decomposition.
  4. Two-Tier Bridge-Safe Correlated SBD + Selective OLIA Coupling (Tier-1 suppression,
     Tier-2 bridge & opaque intra-AS selective coupling, low-rate probe exoneration guard).
  5. Authentic packet-triggered reactive SCMP External Interface Down (causal reverse delay,
     sustained-outage vs. genuine down->up->down flap distinction, SCMP loss resilience).
  6. New combination baselines (Disjoint-OLIA and Disjoint-UMCC) + memory byte accounting.
"""

import itertools
import json
import os
import random
import tempfile

import pytest
import simpy

from algorithms.disjoint_olia import DisjointOliaAlgorithm
from algorithms.disjoint_umcc import DisjointUmccAlgorithm
from algorithms.lowest_latency import LowestLatencyAlgorithm
from main import ALGORITHMS
from metrics import MetricsCollector
from sapex2_algorithm import Sapex2Algorithm, _Sapex2PathMetric
from simulation import Simulation
from topology import Topology


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCIERA_TOPO = os.path.join(REPO_ROOT, "topologies", "sciera_large.json")
EVAL_TOPO_DIR = os.path.join(REPO_ROOT, "experiments", "paper_eval", "topologies")


def _run_sim(topo_path, scenario_dict, algo_cls, seed=1, config_params=None, algo_attrs=None):
    random.seed(seed)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(scenario_dict, tf)
        scen_path = tf.name
    try:
        sim = Simulation(topo_path, scen_path, algo_cls)
        sim.algorithm_registry = ALGORITHMS
        sim.config_parameters = config_params or {}
        if algo_attrs:
            for k, v in algo_attrs.items():
                setattr(sim.path_selection_algorithm, k, v)
        metrics = MetricsCollector(topology=sim.topology)
        sim.metrics_collector = metrics
        proc = sim.env.process(sim.run())
        sim.env.run(until=proc)
        return sim, metrics
    finally:
        os.unlink(scen_path)


def test_simulator_aimd_sawtooth_and_bdp_queue_physics():
    """Validate single-flow AIMD throughput and drop-tail 1-BDP queuing against closed-form physics."""
    # Single 40 Mbps link, 20 ms one-way (40 ms base RTT + 2 ms host links = 44 ms RTT).
    # Link buffer = 1 BDP of the 20 ms link = 40 Mbps * 40 ms = 200 KB (~133 pkts -> 40 ms max queue).
    topo_dict = {
        "71-10": {"core": True, "border_routers": {"br-a": {"interfaces": [{"isd_as": "71-20", "neighbor_router": "br-b", "latency_ms": 20, "bandwidth_mbps": 40}]}}, "hosts": {"h1": {"addr": "10.1.0.1"}}},
        "71-20": {"core": True, "border_routers": {"br-b": {"interfaces": [{"isd_as": "71-10", "neighbor_router": "br-a", "latency_ms": 20, "bandwidth_mbps": 40}]}}, "hosts": {"h2": {"addr": "10.2.0.1"}}},
    }
    scen = {
        "duration_ms": 14000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 2000, "idle_window_ms": 400, "check_interval_ms": 200},
        "flows": [{"name": "TCP-Calib", "source": "71-10,10.1.0.1", "destination": "71-20,10.2.0.1", "start_time_ms": 2500, "num_packets": 100000}],
        "events": [],
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(topo_dict, tf)
        tpath = tf.name
    try:
        _, metrics = _run_sim(tpath, scen, LowestLatencyAlgorithm, seed=1)
        g = metrics.get_global_stats()
        f = metrics.get_flow_stats("TCP-Calib")
        assert g["total_packets_unaccounted"] == 0
        # Analytical AIMD sawtooth over a 1-BDP drop-tail buffer achieves ~85-98% utilization
        # and max forward latency ~= base(22 ms) + 1-BDP queue(40 ms) = ~62 ms.
        assert 34.0 <= f["goodput_mbps"] <= 40.5, f"AIMD goodput out of physical range: {f['goodput_mbps']}"
        assert 54.0 <= f["latency_p99_ms"] <= 72.0, f"1-BDP queue delay mismatch: p99={f['latency_p99_ms']}"
    finally:
        os.unlink(tpath)


def test_exact_enumeration_matches_global_optimum_and_windowed_min_rtt():
    """Verify exact curation hits the brute-force global optimum and BBR-style min-RTT adapts upward."""
    env = simpy.Environment()
    topo = Topology(env, SCIERA_TOPO)
    algo = Sapex2Algorithm(topo, active_set_size_k=3, curation_mode="exact", min_rtt_window_ms=10000.0)
    h_state = algo._host_state("h1")

    # Windowed min-RTT upward adaptation test
    m = _Sapex2PathMetric(base_rtt_ms=50.0, min_rtt_window_ms=10000.0)
    m.update(now_ms=100.0, latency_ms=45.0, is_loss=False)
    assert m.base_rtt_ms == pytest.approx(45.0)
    # Route shifts to 70 ms: during window, baseline stays 45 ms; after 10 s window, adapts upward to 70 ms
    m.update(now_ms=5000.0, latency_ms=70.0, is_loss=False)
    assert m.base_rtt_ms == pytest.approx(45.0)
    m.update(now_ms=11000.0, latency_ms=70.0, is_loss=False)
    assert m.base_rtt_ms == pytest.approx(70.0)

    # Exact subset enumeration vs greedy on 5 synthetic candidates with overlapping backup pair
    p1 = ("71-1-br-1", "71-10-br-a", "71-2-br-1")
    p2 = ("71-1-br-1", "71-11-br-b", "71-20-br-x", "71-2-br-1")
    p3 = ("71-1-br-1", "71-12-br-c", "71-20-br-x", "71-2-br-1")
    p4 = ("71-1-br-1", "71-13-br-d", "71-21-br-y", "71-2-br-1")
    p5 = ("71-1-br-1", "71-10-br-a", "71-21-br-y", "71-2-br-1")
    cands = [p1, p2, p3, p4, p5]
    for idx, p in enumerate(cands):
        pm = algo._metric(h_state, p)
        pm.base_rtt_ms = 20.0 + idx * 4.0
        pm.ewma_rtt_ms = pm.base_rtt_ms

    exact_set = algo._curate_active_set(h_state, cands, 20.0, set(), "71-1", 0.0)
    assert len(exact_set) == 3 and exact_set[0] == p1

    # Verify exact_set achieves >= score of every other 2-backup combination
    edge_map = {p: set(algo.get_inter_as_links(list(p))) for p in cands}
    ell_max = max(len(edge_map[p]) for p in cands)
    def score_b(bset):
        e1 = edge_map[p1]
        tot = 0.0
        u = set()
        for p in bset:
            rho0 = (algo._metric(h_state, p).base_rtt_ms - 20.0) / 20.0
            ov = len(edge_map[p] & e1) / len(edge_map[p])
            tot += 1.0 / (1.0 + rho0 + algo.w_ov * ov)
            u |= (edge_map[p] - e1)
        return tot + algo.lambda_div * (len(u) / ell_max)

    exact_score = score_b(exact_set[1:])
    for sub in itertools.combinations(cands[1:], 2):
        assert exact_score >= score_b(sub) - 1e-12


def test_two_tier_sbd_and_low_rate_exoneration_guard():
    """
    Verify:
      1. Low-rate quiet path (<5 samples) cannot exonerate a real Tier-1 bottleneck.
      2. Correlated losses on an unavoidable bridge (or disjoint inter-AS edges for
         an opaque intra-AS bottleneck) do NOT enter Tier-1 sbl_interfaces, and DO
         engage Tier-2 selective OLIA coupling!
    """
    env = simpy.Environment()
    topo = Topology(env, SCIERA_TOPO)
    algo = Sapex2Algorithm(topo, active_set_size_k=3)
    algo.env = env
    hs = algo._host_state("h1")

    # 1) Low-rate probe path cannot exonerate e*=(71-20-br-bn, 71-30-br-agg)
    pa = ("71-1-br-1", "71-10-br-a", "71-20-br-bn", "71-30-br-agg", "71-2-br-1")
    pb = ("71-1-br-1", "71-11-br-b", "71-20-br-bn", "71-30-br-agg", "71-2-br-1")
    pc = ("71-1-br-1", "71-12-br-c", "71-20-br-bn", "71-30-br-agg", "71-2-br-1")  # quiet low-rate probe
    pd = ("71-1-br-1", "71-13-br-d", "71-2-br-1")  # disjoint path so e* not in E_bridge
    for t_ev in (1000.0, 1600.0):
        algo._metric(hs, pa).update(t_ev, 0.0, is_loss=True)
        algo._metric(hs, pb).update(t_ev + 20.0, 0.0, is_loss=True)
        # pc sends only 1 quiet probe packet -> must NOT exonerate e*!
        mc = algo._metric(hs, pc)
        mc.samples_total = 1
        mc.samples_since_epoch = 0
        mc.update(t_ev, 50.0, is_loss=False)
        sbl = algo._run_umcc_sbd(hs, [pa, pb, pc], [pa, pb, pc, pd], now_ms=t_ev + 50.0)
    assert ("71-20-br-bn", "71-30-br-agg") in sbl

    # 2) Opaque intra-AS bottleneck: ZERO shared inter-AS edges -> Tier-2 selective coupling!
    hs2 = algo._host_state("h2")
    q1 = ("71-1-br-1", "71-10-br-a", "71-20-br-in", "71-20-br-out", "71-30-br-d1", "71-2-br-1")
    q2 = ("71-1-br-1", "71-11-br-b", "71-20-br-in", "71-20-br-out", "71-31-br-d2", "71-2-br-1")
    assert (set(algo.get_inter_as_links(list(q1))) & set(algo.get_inter_as_links(list(q2)))) == set()
    for t_ev in (2000.0, 2600.0):
        algo._metric(hs2, q1).update(t_ev, 0.0, is_loss=True)
        algo._metric(hs2, q2).update(t_ev + 15.0, 0.0, is_loss=True)
        sbl2 = algo._run_umcc_sbd(hs2, [q1, q2], [q1, q2], now_ms=t_ev + 40.0)
    assert sbl2 == set()
    assert frozenset((q1, q2)) in hs2.coupled_pairs


def test_reactive_scmp_causal_delivery_flap_distinction_and_loss_resilience():
    """
    Verify authentic packet-triggered SCMP:
      1. Sustained single outage does NOT escalate flap count upon TTL re-probe.
      2. Genuine down -> ACK recovery -> down flap escalates exponential hold-down.
      3. 20% SCMP packet loss still achieves 100% CC completion with zero unaccounted packets.
    """
    env = simpy.Environment()
    topo = Topology(env, SCIERA_TOPO)
    algo = Sapex2Algorithm(topo, cooldown_ms=5000.0)
    algo.env = env
    hid = "71-2:0:1a,10.71.1.1"
    a, b = "71-20965-br-fra-2", "71-11537-br-i2-2"
    p_cut = ("71-2:0:1a-br-ovgu-1", "71-20965-br-fra-1", a, b, "71-11537-br-i2-1", "71-2:0:30-br-cmu-1")

    # 1st SCMP -> 5 s TTL, count=1
    algo.on_scmp_interface_down(hid, a, b, now_ms=1000.0)
    cd = algo._host_state(hid).interface_cooldown[frozenset((a, b))]
    assert cd[0] == pytest.approx(6000.0) and cd[1] == 1 and cd[3] is False

    # Re-probe hits still-down link at t=6100 ms (no ACK yet) -> sustained outage, count STAYS 1
    algo.on_scmp_interface_down(hid, a, b, now_ms=6100.0)
    cd = algo._host_state(hid).interface_cooldown[frozenset((a, b))]
    assert cd[0] == pytest.approx(11100.0) and cd[1] == 1

    # Link physically recovers and carries valid ACK at t=11500 ms -> had_success=True
    env._now = 11500.0
    algo.update_path_feedback(list(p_cut), 95.0, is_loss=False, host=hid)
    cd = algo._host_state(hid).interface_cooldown[frozenset((a, b))]
    assert cd[3] is True

    # Link flaps down again at t=13000 ms (within 60 s) -> count=2, exponential hold-down 10 s!
    algo.on_scmp_interface_down(hid, a, b, now_ms=13000.0)
    cd = algo._host_state(hid).interface_cooldown[frozenset((a, b))]
    assert cd[1] == 2 and cd[0] == pytest.approx(23000.0)

    # Full packet-level simulation with 20% SCMP drop probability + Disjoint-OLIA & Disjoint-UMCC sanity
    topo_mh = os.path.join(EVAL_TOPO_DIR, "sciera_mh_load1.5.json")
    scen = {
        "duration_ms": 18000,
        "transport_mode": "cc",
        "drain": {"enabled": True, "max_ms": 4000, "idle_window_ms": 500, "check_interval_ms": 200},
        "flows": [{"name": "F1", "source": "71-2:0:1a,10.71.1.1", "destination": "71-2:0:30,10.71.3.1", "start_time_ms": 2500, "num_packets": 1500}],
        "events": [{"type": "path_down", "time_ms": 4000, "path": [a, b]}],
    }
    for cls in (Sapex2Algorithm, DisjointOliaAlgorithm, DisjointUmccAlgorithm):
        sim, mc = _run_sim(topo_mh, scen, cls, seed=1, config_params={"scmp_drop_prob": 0.20})
        g = mc.get_global_stats()
        assert g["total_packets_unaccounted"] == 0
        assert g["completion_rate_percent"] == 100.0
        if cls is Sapex2Algorithm:
            mem = sim.path_selection_algorithm.estimate_host_state_bytes()
            assert mem and mem[0] > 0
            assert len(sim.applications[0].scmp_recovery_events) >= 1
            # Causal reverse delay from br-fra-2 back to OVGU (~5-20 ms), NOT fixed 50 ms broadcast!
            recv_t, emit_t, _ = sim.applications[0].scmp_recovery_events[0]
            assert 1.0 <= (recv_t - emit_t) <= 30.0
